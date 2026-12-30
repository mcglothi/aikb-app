"""Search by meaning, on this computer only, as an addition to word ranking.

A small language model turns text into vectors, and a query finds the sections whose vectors point
the same way. This module never decides what an assistant may see. The caller passes only sections
that the current grant allows and that passed screening, and nothing else is scored, embedded or
stored. Vectors are looked up by a keyed hash of the exact text, so an edited, deleted, revoked or
newly blocked section stops matching at once, before its old vector is even deleted.

The cache holds hashes and vectors, never text, titles or paths. It lives beside the staging folder,
outside the synced workspace, and can be deleted at any time. A vector is still derived from private
text: someone who copies the cache could estimate topics or test guesses against it.

Without an installed model, or if anything here fails, search uses word ranking alone.
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import hmac
import http.client
import importlib.util
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable

os.environ["ORT_DISABLE_TELEMETRY"] = "1"  # read when onnxruntime is imported, which happens later

from aikb_app import app_settings, filelock, legacy_markdown, platform_dirs, ranking
from aikb_app.m1 import screening

CACHE_VERSION = 1
THREADS = 4              # texts embedded at the same time
CHUNK_TOKENS = 128
INLINE_CHUNKS = 24       # embedded during a search; anything more is left to the background
SYNC_SECONDS = 300       # how often a process that is being searched looks for outdated vectors
WORD_WEIGHT = 3.0        # a perfect word match counts like this many spreads of similarity
MEANING_RESULTS = 20     # at most this many sections are added on meaning alone
NEWER_GAP = 1.5          # a newer related memory moves ahead of an older one within this many spreads
WEAK_WORD_FLOOR = 0.15   # drop weak stray-word hits whose meaning similarity is also below spec.floor
IDLE_SECONDS = 600       # shared embedding worker exits after this many idle seconds
SHARED_TIMEOUT = 30.0    # per-request timeout to the local shared embedding worker


@dataclass(frozen=True)
class Spec:
    """One pinned model. Settings come from the model's own configuration files."""
    repo: str
    revision: str
    files: dict[str, tuple[str, str]]  # local name -> (path in the repository, SHA-256)
    pooling: str
    max_tokens: int
    # Similarities differ in range from model to model. Measured on the comparison kit's development half.
    spread: float   # typical spread of similarity between one query and all sections
    floor: float    # below this, a section is not a result on meaning alone
    related: float  # two memories at least this alike may be about the same thing
    query_prefix: str = ""
    text_prefix: str = ""


_MINILM = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2", "e8f8c211226b894fcb81acc59f3b34ba3efd5f42"
_E5 = "intfloat/multilingual-e5-small", "614241f622f53c4eeff9890bdc4f31cfecc418b3"
_GRANITE = "ibm-granite/granite-embedding-97m-multilingual-r2", "d0638e6c9b1f30388df3fd3187951b547c422883"
_MINILM_TOKENIZER = ("tokenizer.json", "2c3387be76557bd40970cec13153b3bbf80407865484b209e655e5e4729076b8")
_E5_TOKENIZER = ("onnx/tokenizer.json", "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39")
_BGE_TOKENIZER = ("tokenizer.json", "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66")
_GRANITE_TOKENIZER = ("tokenizer.json", "4f2842d568e2724370aec203652a42ac783c7937f8347a1a2cc7506d71f1582f")
_BGE_QUERY = "Represent this sentence for searching relevant passages: "
# Every candidate that was measured. A release would keep one.
MODELS = {
    "minilm-qint8": Spec(*_MINILM, {"model.onnx": ("onnx/model_qint8_arm64.onnx", "783fea82d71a58179b830a4dbd2d58447e640609e98eedf9ffa12622d375a672"), "tokenizer.json": _MINILM_TOKENIZER}, "mean", 128, 0.106, 0.27, 0.335),
    "minilm-quint8": Spec(*_MINILM, {"model.onnx": ("onnx/model_quint8_avx2.onnx", "98a01d88b7de996cdea58c32ca71208c09968d143798814b2ea09d3439dc334f"), "tokenizer.json": _MINILM_TOKENIZER}, "mean", 128, 0.106, 0.27, 0.335),
    "minilm-fp32": Spec(*_MINILM, {"model.onnx": ("onnx/model.onnx", "10f7a088420252b26caf819236ca2c9d2987afd0fc06fec7553b542a5655a05a"), "tokenizer.json": _MINILM_TOKENIZER}, "mean", 128, 0.106, 0.27, 0.335),
    "e5-qint8": Spec(*_E5, {"model.onnx": ("onnx/model_qint8_avx512_vnni.onnx", "dd476dd0c2514e9b9be83aeb3853fac0763e0bdf4a71645407587d77c48a2d88"), "tokenizer.json": _E5_TOKENIZER}, "mean", 512, 0.022, 0.795, 0.843, "query: ", "passage: "),
    "e5-fp32": Spec(*_E5, {"model.onnx": ("onnx/model.onnx", "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665"), "tokenizer.json": _E5_TOKENIZER}, "mean", 512, 0.022, 0.795, 0.843, "query: ", "passage: "),
    "bge-int8": Spec("Xenova/bge-small-en-v1.5", "ea104dacec62c0de699686887e3f920caeb4f3e3", {"model.onnx": ("onnx/model_int8.onnx", "bf64d05457cb391fa88d045faf5927a15ea36d96228ddf23ea970087afdc1197"), "tokenizer.json": _BGE_TOKENIZER}, "cls", 512, 0.059, 0.50, 0.60, _BGE_QUERY),
    "bge-fp32": Spec("BAAI/bge-small-en-v1.5", "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a", {"model.onnx": ("onnx/model.onnx", "828e1496d7fabb79cfa4dcd84fa38625c0d3d21da474a00f08db0f559940cf35"), "tokenizer.json": _BGE_TOKENIZER}, "cls", 512, 0.059, 0.50, 0.60, _BGE_QUERY),
    "granite-quint8": Spec(*_GRANITE, {"model.onnx": ("onnx/model_quint8_avx2.onnx", "a6022dd8220ea6f6595562a1328ee216f4a94faa55362f2f4747c80f1e78772e"), "tokenizer.json": _GRANITE_TOKENIZER}, "cls", 32768, 0.034, 0.775, 0.785),
    "granite-fp32": Spec(*_GRANITE, {"model.onnx": ("onnx/model.onnx", "68e592b160673d30250824c1116bc6ab33f70efb22b97c9e1d7ce1e69c1c9d70"), "tokenizer.json": _GRANITE_TOKENIZER}, "cls", 32768, 0.034, 0.775, 0.785),
}
DEFAULT_MODEL = "e5-qint8"


def model_name() -> str:
    return os.environ.get("AIKB_SEARCH_MODEL", DEFAULT_MODEL)


def model_dir(name: str) -> Path:
    return Path(os.environ.get("AIKB_SEARCH_MODELS") or platform_dirs.base_dir() / "models") / name


class Embedder:
    """Text to unit vectors. One text at a time: 8-bit models scale numbers over the whole batch, so
    in a batch the vector of a visible note would depend on whatever hidden note sat beside it."""

    _WORDS = re.compile(r"\S{1,40}\s*|\s+")

    def __init__(self, name: str, folder: Path) -> None:
        spec = self.spec = MODELS[name]
        for file, (_, expected) in spec.files.items():
            with (folder / file).open("rb") as handle:
                if hashlib.file_digest(handle, "sha256").hexdigest() != expected:
                    raise ValueError(f"{file} is not the pinned model file")
        import numpy
        import onnxruntime
        from tokenizers import Tokenizer
        self.np = numpy
        onnxruntime.disable_telemetry_events()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 1  # several texts side by side are twice as fast as one text on several threads
        options.inter_op_num_threads = 1
        options.enable_cpu_mem_arena = False
        options.log_severity_level = 3
        self.session = onnxruntime.InferenceSession(str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"])
        self.inputs = {i.name for i in self.session.get_inputs()}
        tok = Tokenizer.from_file(str(folder / "tokenizer.json"))
        if hasattr(tok, "compile"):
            self._compiled_tokenizer = True
            self.tokenizer = tok.compile()
        else:
            self._compiled_tokenizer = False
            tok.no_padding()
            tok.no_truncation()
            self.tokenizer = tok

    def _ids(self, text: str) -> list[int]:
        if self._compiled_tokenizer:
            return list(self.tokenizer.encode(text, padding=None, truncation=None, encode_special_tokens=True).ids)
        return list(self.tokenizer.encode(text).ids)

    def chunks(self, context: str, body: str) -> list[tuple[int, str]]:
        """Pieces of `body` that fit the model, each with its offset and led by the title and heading."""
        limit = min(CHUNK_TOKENS, self.spec.max_tokens)
        context = context[:200]
        room = max(limit // 2, limit - len(self._ids(self.spec.text_prefix + context)) - 1)
        words = self._WORDS.findall(body)
        if words:
            if self._compiled_tokenizer:
                encoded = self.tokenizer.encode_batch(words, add_special_tokens=False, padding=None, truncation=None, encode_special_tokens=True)
            else:
                encoded = self.tokenizer.encode_batch(words, add_special_tokens=False)
            counts = [max(1, len(e.ids)) for e in encoded]
        else:
            counts = []
        pieces, start, offset, used, line_end = [], 0, 0, 0, None
        for word, count in zip(words, counts):
            if used + count > room and offset > start:
                # Prefer to end at a line break, unless that would leave a very short piece.
                cut = line_end if line_end and line_end - start > (offset - start) // 2 else offset
                pieces.append((start, body[start:cut]))
                used = used * (offset - cut) // max(1, offset - start)
                start, line_end = cut, None
            offset += len(word)
            used += count
            if "\n" in word:
                line_end = offset
        pieces.append((start, body[start:]))
        return [(at, f"{context}\n{piece.strip()}") for at, piece in pieces if piece.strip()] or [(0, context)]

    def vector(self, text: str, prefix: str) -> Any:
        np = self.np
        ids = self._ids(prefix + text)
        limit = min(self.spec.max_tokens, 512)
        if len(ids) > limit:
            ids = ids[:limit - 1] + ids[-1:]
        tokens = np.array([ids], dtype=np.int64)
        feed = {"input_ids": tokens, "attention_mask": np.ones_like(tokens)}
        if "token_type_ids" in self.inputs:
            feed["token_type_ids"] = np.zeros_like(tokens)
        hidden = self.session.run(["last_hidden_state"], feed)[0][0]
        pooled = hidden[0] if self.spec.pooling == "cls" else hidden.mean(axis=0)
        return (pooled / (np.linalg.norm(pooled) or 1.0)).astype(np.float32)

    def query(self, text: str) -> Any:
        return self.vector(text, self.spec.query_prefix)


_embedder: tuple[Any, Any] = (None, None)
_local_embedder: tuple[Any, Any] = (None, None)
_embedder_lock = threading.Lock()
_shared_servers: dict[str, "_SharedServer"] = {}
_shared_servers_lock = threading.Lock()


def _shared_enabled() -> bool:
    return os.environ.get("AIKB_SEARCH_SHARED", "1") != "0"


def _idle_seconds() -> float:
    try:
        return max(1.0, float(os.environ.get("AIKB_SEARCH_IDLE_SECONDS", str(IDLE_SECONDS))))
    except ValueError:
        return float(IDLE_SECONDS)


def _endpoint_path(folder: Path, identity: str) -> Path:
    tag = hashlib.sha256(identity.encode("utf-8")).hexdigest()[:16]
    return folder.parent / f".embedder-2-{tag}.json"  # versions before rc.7 speak another way, so they keep their own


def _write_endpoint(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".embedder-", suffix=".tmp", dir=path.parent)
    try:
        os.chmod(tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _read_endpoint(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("port"), int) and isinstance(data.get("token"), str):
            return data
    except (OSError, ValueError):
        pass
    return None


def _proof(token: str, port: int, nonce: str) -> str:
    return hmac.new(token.encode("utf-8"), f"aikb-search:{port}:{nonce}".encode("utf-8", "replace"), hashlib.sha256).hexdigest()


def _shared_request(port: int, token: str, method: str, path: str, body: bytes | None = None, timeout: float = SHARED_TIMEOUT) -> tuple[int, bytes]:
    """Ask the server, once it has proven on this same connection that it knows the token.

    After a server stops, another account on this computer could take its port. It must get neither the token nor any text."""
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        nonce = secrets.token_hex(32)
        conn.request("GET", "/hello", headers={"X-AIKB-Nonce": nonce})
        conn.auto_open = 0  # a new connection could reach someone else, so a lost one is an error
        hello = conn.getresponse()
        proof = hello.read(1024)
        if hello.status != 200 or not hmac.compare_digest(proof, _proof(token, port, nonce).encode("ascii")):
            raise ConnectionError("this is not AIKB's search server")
        headers = {"X-AIKB-Token": token}
        if body is not None:
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(body))
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read()
    finally:
        conn.close()


class _OwnPort(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False  # on Windows it would let another program listen on the same port

    def server_bind(self) -> None:
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


class _SharedServer:
    """Stateless loopback server sharing one loaded model across local AIKB processes.

    Never sees workspace paths, grants or caches, never writes text to disk, and embeds one text
    at a time so 8-bit quantization never mixes hidden and visible notes.
    """

    def __init__(self, model: Any, identity: str, endpoint_file: Path, idle_seconds: float | None = None) -> None:
        self.model = model
        self.identity = identity
        self.endpoint_file = endpoint_file
        self.idle_seconds = _idle_seconds() if idle_seconds is None else max(0.1, float(idle_seconds))
        self.token = secrets.token_hex(32)
        self.last_used = time.monotonic()
        self._stop = threading.Event()
        self._done = threading.Event()
        self._stop_lock = threading.Lock()
        server_ref = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            timeout = 30  # for a caller that says hello and nothing more

            def log_message(self, *args: Any) -> None:
                pass

            def _reply(self, status: int, data: bytes, content_type: str = "application/json", last: bool = True) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(data)))
                if last:
                    self.send_header("Connection", "close")
                self.end_headers()
                self.wfile.write(data)

            def _authorized(self) -> bool:
                provided = self.headers.get("X-AIKB-Token", "")
                if not hmac.compare_digest(provided.encode("utf-8", "replace"), server_ref.token.encode("ascii")):
                    self._reply(403, b'{"error":"forbidden"}')
                    return False
                server_ref.last_used = time.monotonic()
                return True

            def do_GET(self) -> None:
                if self.path == "/hello":  # says who we are, and nothing else
                    nonce = self.headers.get("X-AIKB-Nonce", "")
                    if len(nonce) != 64:
                        self._reply(400, b'{"error":"bad_nonce"}')
                    else:
                        self._reply(200, _proof(server_ref.token, server_ref.port, nonce).encode("ascii"), "text/plain", last=False)
                    return
                if not self._authorized():
                    return
                if self.path == "/health":
                    body = json.dumps({"ok": True, "identity": server_ref.identity, "pid": os.getpid()}).encode("utf-8")
                    self._reply(200, body)
                    return
                self._reply(404, b'{"error":"not_found"}')

            def do_POST(self) -> None:
                if not self._authorized():
                    return
                length = int(self.headers.get("Content-Length") or "0")
                if length < 0 or length > 8 * 1024 * 1024:
                    self._reply(413, b'{"error":"too_large"}')
                    return
                raw = self.rfile.read(length) if length else b"{}"
                try:
                    req = json.loads(raw.decode("utf-8")) if raw else {}
                except Exception:
                    self._reply(400, b'{"error":"bad_json"}')
                    return
                if self.path == "/chunks":
                    pieces = server_ref.model.chunks(req["context"], req["body"])
                    self._reply(200, json.dumps(pieces).encode("utf-8"))
                    return
                if self.path == "/embed":
                    vec = server_ref.model.vector(req["text"], req.get("prefix", ""))
                    data = server_ref.model.np.asarray(vec, dtype=server_ref.model.np.float32).tobytes()
                    self._reply(200, data, "application/octet-stream")
                    return
                if self.path == "/shutdown":
                    self._reply(200, b'{"ok":true}')
                    threading.Thread(target=server_ref.stop, daemon=True).start()
                    return
                self._reply(404, b'{"error":"not_found"}')

        self.httpd = _OwnPort(("127.0.0.1", 0), _Handler)
        self.port = self.httpd.server_address[1]
        _write_endpoint(self.endpoint_file, {
            "pid": os.getpid(),
            "port": self.port,
            "token": self.token,
            "identity": self.identity,
        })
        self._thread = threading.Thread(target=self.httpd.serve_forever, name="aikb-embedder-http", daemon=True)
        self._thread.start()
        self._watchdog = threading.Thread(target=self._watch_idle, name="aikb-embedder-idle", daemon=True)
        self._watchdog.start()
        atexit.register(self.stop)

    def _watch_idle(self) -> None:
        interval = min(5.0, max(0.05, self.idle_seconds / 4.0))
        while not self._stop.wait(interval):
            if time.monotonic() - self.last_used >= self.idle_seconds:
                self.stop()
                return

    def stop(self) -> None:
        with self._stop_lock:
            if self._stop.is_set():
                return
            self._stop.set()
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception:
            pass
        existing = _read_endpoint(self.endpoint_file)
        if existing and existing.get("port") == self.port and existing.get("token") == self.token:
            try:
                self.endpoint_file.unlink(missing_ok=True)
            except OSError:
                pass
        self._done.set()


class RemoteEmbedder:
    """Client for `_SharedServer` with the same interface as `Embedder` and zero model RAM."""

    def __init__(self, name: str, folder: Path, identity: str, endpoint: dict[str, Any], reconnect: Any = None) -> None:
        import numpy
        self.name = name
        self.folder = folder
        self.identity = identity
        self.spec = MODELS[name]
        self.np = numpy
        self._port = int(endpoint["port"])
        self._token = str(endpoint["token"])
        self._reconnect = reconnect
        self._lock = threading.Lock()

    def _call(self, path: str, payload: dict[str, Any]) -> bytes:
        body = json.dumps(payload).encode("utf-8")
        for attempt in range(2):
            try:
                status, data = _shared_request(self._port, self._token, "POST", path, body)
                if status == 200:
                    return data
                raise RuntimeError(f"shared embedder returned HTTP {status}")
            except Exception:
                if attempt or self._reconnect is None:
                    raise
                with self._lock:
                    fresh = self._reconnect()
                    if fresh is None:
                        raise
                    self._port = int(fresh["port"])
                    self._token = str(fresh["token"])
        raise RuntimeError("shared embedder unavailable")

    def chunks(self, context: str, body: str) -> list[tuple[int, str]]:
        raw = self._call("/chunks", {"context": context, "body": body})
        return [(int(at), str(text)) for at, text in json.loads(raw.decode("utf-8"))]

    def vector(self, text: str, prefix: str) -> Any:
        raw = self._call("/embed", {"text": text, "prefix": prefix})
        return self.np.frombuffer(raw, dtype=self.np.float32).copy()

    def query(self, text: str) -> Any:
        return self.vector(text, self.spec.query_prefix)


def _probe_endpoint(endpoint: dict[str, Any] | None, identity: str) -> bool:
    if not endpoint or endpoint.get("identity") != identity:
        return False
    try:
        status, data = _shared_request(int(endpoint["port"]), str(endpoint["token"]), "GET", "/health", timeout=1.5)
        if status != 200:
            return False
        info = json.loads(data.decode("utf-8"))
        return bool(info.get("ok")) and info.get("identity") == identity
    except Exception:
        return False


def _spawn_shared_worker(name: str, folder: Path, identity: str) -> dict[str, Any] | None:
    """Start one detached local embedding worker if none is running, serialised by a lockfile."""
    endpoint_file = _endpoint_path(folder, identity)
    lock_file = endpoint_file.with_suffix(".lock")
    lock_file.parent.mkdir(parents=True, exist_ok=True)
    acquired = False
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        existing = _read_endpoint(endpoint_file)
        if _probe_endpoint(existing, identity):
            return existing
        try:
            fd = os.open(str(lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            acquired = True
            break
        except FileExistsError:
            try:
                if time.time() - lock_file.stat().st_mtime > 30.0:
                    lock_file.unlink(missing_ok=True)
                    continue
            except OSError:
                pass
            time.sleep(0.1)
    if not acquired:
        existing = _read_endpoint(endpoint_file)
        return existing if _probe_endpoint(existing, identity) else None
    try:
        existing = _read_endpoint(endpoint_file)
        if _probe_endpoint(existing, identity):
            return existing
        env = dict(os.environ)
        env["AIKB_SEARCH_MODEL"] = name
        env["AIKB_SEARCH_MODELS"] = str(folder.parent)
        if getattr(sys, "frozen", False):
            env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            cmd = [sys.executable, "--semantic-worker"]
        else:
            env["PYTHONPATH"] = os.pathsep.join(filter(None, (str(Path(__file__).resolve().parents[1]), env.get("PYTHONPATH"))))
            cmd = [sys.executable, "-P", "-m", "aikb_app.semantic", "--serve"]  # -P: no modules from the current folder
        cmd += ["--model", name, "--models-dir", str(folder.parent)]
        detach = {"creationflags": subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            env=env,
            **detach,
        )
        wait_until = time.monotonic() + 25.0
        while time.monotonic() < wait_until:
            if proc.poll() is not None:
                return None
            existing = _read_endpoint(endpoint_file)
            if _probe_endpoint(existing, identity):
                return existing
            time.sleep(0.1)
        return None
    finally:
        try:
            lock_file.unlink(missing_ok=True)
        except OSError:
            pass


def start_shared_server(name: str | None = None, folder: Path | None = None, *, model: Any = None, idle_seconds: float | None = None) -> _SharedServer:
    """Host one shared model in this process (e.g. Desktop app or worker) for local assistants."""
    chosen = name or model_name()
    target = folder or model_dir(chosen)
    identity = f"{CACHE_VERSION}:{chosen}:{MODELS[chosen].files['model.onnx'][1]}:{CHUNK_TOKENS}"
    endpoint_file = _endpoint_path(target, identity)
    with _shared_servers_lock:
        loaded = model if model is not None else Embedder(chosen, target)
        server = _SharedServer(loaded, identity, endpoint_file, idle_seconds=idle_seconds)
        _shared_servers[identity] = server
        return server


def stop_shared_server(identity: str | None = None) -> None:
    with _shared_servers_lock:
        keys = [identity] if identity is not None else list(_shared_servers)
        for key in keys:
            srv = _shared_servers.pop(key, None)
            if srv is not None:
                srv.stop()


def _connect_shared(name: str, folder: Path) -> RemoteEmbedder | None:
    identity = f"{CACHE_VERSION}:{name}:{MODELS[name].files['model.onnx'][1]}:{CHUNK_TOKENS}"
    endpoint_file = _endpoint_path(folder, identity)
    endpoint = _read_endpoint(endpoint_file)
    if not _probe_endpoint(endpoint, identity):
        endpoint = _spawn_shared_worker(name, folder, identity)
    if not endpoint:
        return None
    return RemoteEmbedder(name, folder, identity, endpoint, reconnect=lambda: _spawn_shared_worker(name, folder, identity))


def installed() -> bool:
    name = model_name()
    return name in MODELS and all((model_dir(name) / file).is_file() for file in MODELS[name].files)


def _open_model_url(url: str) -> Any:
    return urllib.request.urlopen(url, timeout=60)


def install(open_url: Any = _open_model_url) -> Path:
    """Download the pinned model once. Nothing is kept unless every file has the expected hash.

    Call only when the user asks for it: this is the one thing here that uses the network, and it
    tells the host that this computer uses the model. Nothing from the workspace is sent.
    """
    name = model_name()
    spec, target = MODELS[name], model_dir(name)
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=f"{name}-", dir=target.parent) as temporary:
        staged = Path(temporary) / name
        staged.mkdir()
        for file, (source, expected) in spec.files.items():
            digest = hashlib.sha256()
            with open_url(f"https://huggingface.co/{spec.repo}/resolve/{spec.revision}/{source}") as response, (staged / file).open("wb") as out:
                while block := response.read(1 << 20):
                    digest.update(block)
                    out.write(block)
            if digest.hexdigest() != expected:
                raise ValueError(f"The downloaded {file} is not the expected file, so it was deleted.")
        if target.exists():
            # Each staged file is verified before replacing anything. The model loader
            # independently verifies every file, including after a process interruption.
            for file in spec.files:
                os.replace(staged / file, target / file)
        else:
            os.replace(staged, target)
    return target


def download_status() -> dict[str, str]:
    """Cheap, local-only status for the desktop; never implicitly fetch a model."""
    if model_name() not in MODELS:
        return {"status": "unavailable", "message": "The selected search model is unsupported."}
    if any(importlib.util.find_spec(module) is None for module in ("numpy", "onnxruntime", "tokenizers")):
        return {"status": "unavailable", "message": "This AIKB build lacks the local search runtime. Keyword search is available."}
    if installed():
        return {"status": "installed", "message": "Local model files are present. AIKB checks them before using search by meaning."}
    return {"status": "missing", "message": "Download the local model to search by meaning."}


def download_model() -> dict[str, str]:
    """Desktop action: serialize explicit downloads across app processes."""
    status = download_status()
    if status["status"] == "unavailable":
        return status
    directory = model_dir(model_name()).parent
    try:
        directory.mkdir(parents=True, exist_ok=True)
        lock = directory / ("." + model_name() + ".download.lock")
        with lock.open("a+b") as handle:
            try:
                filelock.lock_nb(handle.fileno())
            except filelock.LockHeld:
                return {"status": "busy", "message": "Another AIKB window is downloading this model. Try again shortly."}
            try:
                for left in directory.glob(f"{model_name()}-*"):  # AIKB was closed during a download
                    if left.is_dir() and left.name not in MODELS:
                        shutil.rmtree(left, ignore_errors=True)
                install()
            finally:
                filelock.unlock(handle.fileno())
        global _embedder, _local_embedder
        with _embedder_lock:
            _embedder = _local_embedder = (None, None)
        if embedder() is None:
            return {"status": "error", "message": "The download was verified, but the local model could not load. Keyword search still works."}
        return {"status": "installed", "message": "The local model is ready. Search by meaning works offline."}
    except Exception:
        return {"status": "error", "message": "The model download did not finish. Check your connection and free space, then try again. Keyword search still works."}


def _identity() -> str:
    """What a stored vector depends on besides the text. Any change starts an empty cache."""
    return f"{CACHE_VERSION}:{model_name()}:{MODELS[model_name()].files['model.onnx'][1]}:{CHUNK_TOKENS}"


def embedder(*, local_only: bool = False) -> Embedder | RemoteEmbedder | None:
    """The installed model, shared locally when possible or loaded once per process, or None."""
    global _embedder, _local_embedder
    name = model_name()
    if not installed():
        return None
    key = (name, model_dir(name), not local_only and _shared_enabled())
    with _embedder_lock:
        cached = _local_embedder if local_only else _embedder
        if cached[0] != key:
            try:
                loaded: Any = None
                if key[2]:
                    try:
                        loaded = _connect_shared(name, model_dir(name))
                    except Exception:
                        loaded = None
                if loaded is None:
                    loaded = Embedder(name, model_dir(name))
                cached = (key, loaded)
            except Exception:  # wrong hash, missing or unusable runtime: words only
                cached = (key, None)
            if local_only:
                _local_embedder = cached
            else:
                _embedder = cached
        return cached[1]


class Cache:
    """Vectors by keyed hash of the text they came from. Deleted rows are overwritten with zeros."""

    def __init__(self, path: Path, identity: str) -> None:
        import numpy
        self.path, self.identity, self.np = path, identity.encode(), numpy
        self.lock = threading.RLock()
        self.rows: dict[bytes, tuple[Any, Any]] = {}
        path.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(2):
            try:
                self.db = sqlite3.connect(path, timeout=10, check_same_thread=False, isolation_level=None)
                os.chmod(path, 0o600)
                self._open()
                break
            except sqlite3.DatabaseError as exc:
                self.db.close()
                if attempt or isinstance(exc, sqlite3.OperationalError):
                    raise
                path.unlink(missing_ok=True)  # damaged: it can always be rebuilt
        self.version = -1

    def _open(self) -> None:
        self.db.execute("PRAGMA secure_delete=ON")
        self.db.execute("BEGIN IMMEDIATE")
        self.db.execute("CREATE TABLE IF NOT EXISTS about (name TEXT PRIMARY KEY, value BLOB)")
        self.db.execute("CREATE TABLE IF NOT EXISTS vectors (key BLOB PRIMARY KEY, data BLOB) WITHOUT ROWID")
        about = dict(self.db.execute("SELECT name, value FROM about"))
        if about.get("model") != self.identity:
            self.db.execute("DELETE FROM vectors")
            about = {"model": self.identity, "salt": secrets.token_bytes(32)}
            self.db.executemany("REPLACE INTO about VALUES (?, ?)", about.items())
        self.db.execute("COMMIT")
        self.salt = about["salt"]

    def key(self, context: str, body: str) -> bytes:
        return hashlib.blake2b(f"{context}\0{body}".encode("utf-8", "surrogatepass"), key=self.salt, digest_size=16).digest()

    def refresh(self) -> None:
        """Pick up what other AIKB processes wrote or deleted."""
        with self.lock:
            version = self.db.execute("PRAGMA data_version").fetchone()[0]
            if version != self.version:
                known = self.rows
                self.rows = {}
                for key, data in self.db.execute("SELECT key, data FROM vectors"):
                    self.rows[key] = known[key] if key in known else self._unpack(data)
                self.version = version

    def _unpack(self, data: bytes) -> tuple[Any, Any]:
        np = self.np
        count = struct.unpack_from("<H", data)[0]
        offsets = np.frombuffer(data, "<u4", count, 2)
        return offsets, np.frombuffer(data, np.int8, offset=2 + 4 * count).reshape(count, -1)

    def put(self, sections: list[tuple[bytes, list[tuple[int, Any]]]]) -> None:
        np = self.np
        rows = []
        for key, pieces in sections:
            pieces = pieces[:65535]
            vectors = np.stack([np.clip(np.rint(v * 127 / max(1e-9, float(np.abs(v).max()))), -127, 127) for _, v in pieces]).astype(np.int8)
            rows.append((key, struct.pack("<H", len(pieces)) + np.array([o for o, _ in pieces], "<u4").tobytes() + vectors.tobytes()))
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.executemany("REPLACE INTO vectors VALUES (?, ?)", rows)
            self.db.execute("COMMIT")
            self.rows.update((key, self._unpack(data)) for key, data in rows)

    def keep_only(self, live: set[bytes]) -> int:
        with self.lock:
            self.refresh()
            gone = [(key,) for key in self.rows if key not in live]
            if gone:
                self.db.execute("BEGIN IMMEDIATE")
                self.db.executemany("DELETE FROM vectors WHERE key = ?", gone)
                self.db.execute("COMMIT")
                for (key,) in gone:
                    self.rows.pop(key, None)
            return len(gone)


def _describe(document: ranking.Document) -> str:
    """Title and heading, embedded with every piece. Folder names are left out."""
    if isinstance(document.payload, dict):
        return document.payload["predicate"]
    return f"{re.sub(r'[-_]+', ' ', Path(document.title).stem)} · {document.heading}"


def _safe(document: ranking.Document, blocked: Any) -> bool:
    """Notes were screened on the way here. Approved memories were screened when they were saved,
    perhaps by older rules, so check them again before anything derived from them is stored."""
    if not isinstance(document.payload, dict):
        return True
    topic = document.payload["predicate"]
    return not any(map(blocked, (document.body, topic, *app_settings.together(document.body, topic)) if topic else (document.body,)))


def _granted_documents(service: Any) -> Iterable[ranking.Document]:
    """Every safe section that at least one assistant may read now."""
    meta, blocked = service._read_meta(), legacy_markdown._screener()
    if meta.get("format_version") == 3:
        from aikb_app import memory_store
        known = memory_store.search_scopes(service)
        scopes = set().union(*(memory_store.permitted_scopes(g, known)
                               for g in memory_store.read_grants(service).values()))
        for claim in memory_store.recall(service.workspace_dir, scopes)["memories"]:
            document = legacy_markdown.memory_document(claim)
            if _safe(document, blocked):
                yield document
        yield from legacy_markdown._documents(service.workspace_dir, meta,
                                              domains={s.partition("/")[0] for s in scopes},
                                              domain=None, project=None, projects=None, scopes=scopes)
        return
    claims = service.replay_history()["active_claims"].values()
    for grant in service._load_grants().get("assistants", {}).values():
        if grant.get("mode") not in ("read-only", "read-write") or grant.get("paused"):
            continue
        domains, projects = set(grant.get("domains") or []), grant.get("projects")
        for claim in claims:
            if claim["domain"] in domains and (projects is None or claim["project"] in projects):
                document = legacy_markdown.memory_document(claim)
                if _safe(document, blocked):
                    yield document
        yield from legacy_markdown._documents(service.workspace_dir, meta, domains=domains, domain=None, project=None, projects=projects)


_caches: dict[Path, tuple[str, Cache]] = {}
_caches_lock = threading.Lock()


def _cache_path(service: Any) -> Path:
    name = hashlib.sha256(f"{service.workspace_id}\0{service.workspace_dir}".encode("utf-8", "surrogatepass")).hexdigest()[:24]
    return service.staging_dir / "search" / f"{name}.sqlite"


def _cache(path: Path) -> Cache:
    with _caches_lock:
        identity, cache = _caches.get(path, (None, None))
        if cache is None or identity != _identity() or not path.exists():
            if cache is not None:
                with cache.lock:
                    cache.db.close()
            cache = Cache(path, _identity())
            _caches[path] = (_identity(), cache)
        return cache


def forget_unreadable(service: Any) -> None:
    """Delete vectors of everything no assistant may read any more, or all of them without a model."""
    path = _cache_path(service)
    if not path.exists():
        return
    try:
        if installed():
            cache = _cache(path)
            cache.keep_only({cache.key(_describe(d), d.body) for d in _granted_documents(service)})
            return
    except Exception:
        pass  # cannot tell what is outdated, so drop the whole cache
    with _caches_lock:
        _, cache = _caches.pop(path, (None, None))
        if cache is not None:
            with cache.lock:
                cache.db.close()
        try:  # empty it first: Windows cannot remove a file that another AIKB process has open
            db = sqlite3.connect(path, timeout=10, isolation_level=None)
            try:
                db.execute("PRAGMA secure_delete=ON")
                db.execute("DELETE FROM vectors")
            finally:
                db.close()
        except sqlite3.Error:
            pass
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


class _Background:
    """One thread per process and cache. It stops within one text when the process exits."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.stop = threading.Event()
        self.threads: dict[Path, threading.Thread] = {}
        self.finished: dict[Path, float] = {}
        atexit.register(self.close)

    def start(self, service: Any, documents: list[ranking.Document], *, missing: bool) -> None:
        path = _cache_path(service)
        with self.lock:
            running = self.threads.get(path)
            if self.stop.is_set() or (running and running.is_alive()):
                return
            if not missing and time.monotonic() - self.finished.get(path, -SYNC_SECONDS) < SYNC_SECONDS:
                return
            thread = self.threads[path] = threading.Thread(target=self._run, args=(service, path, documents), name="aikb-search-index", daemon=True)
            thread.start()

    def _run(self, service: Any, path: Path, documents: list[ranking.Document]) -> None:
        try:
            _embed_missing(_cache(path), embedder(), documents, self.stop)
            if not self.stop.is_set():
                forget_unreadable(service)  # last, so nothing written above outlives a revoked grant
            self.finished[path] = time.monotonic()
        except Exception:
            pass  # words only until the next search tries again

    def wait(self, service: Any, timeout: float | None = None) -> None:
        thread = self.threads.get(_cache_path(service))
        if thread:
            thread.join(timeout)

    def close(self) -> None:
        self.stop.set()
        for thread in list(self.threads.values()):
            thread.join(5)


background = _Background()


class Stopped(Exception):
    pass


def _embed_missing(cache: Cache, model: Embedder, documents: list[ranking.Document], stop: threading.Event | None = None) -> None:
    """Embed and store what the cache lacks, a few sections at a time so that progress is kept."""
    def embed(piece: tuple[int, str]) -> tuple[int, Any]:
        if (stop is not None and stop.is_set()) or not threading.main_thread().is_alive():
            raise Stopped
        return piece[0], model.vector(piece[1], model.spec.text_prefix)

    todo = {}
    for document in documents:
        context = _describe(document)
        key = cache.key(context, document.body)
        if key not in cache.rows:
            todo[key] = (context, document.body)
    if not todo:
        return
    with ThreadPoolExecutor(min(THREADS, os.cpu_count() or 1)) as pool:
        batch: list[tuple[bytes, list[tuple[int, str]]]] = []
        for n, (key, section) in enumerate(todo.items(), 1):
            batch.append((key, model.chunks(*section)))
            if n == len(todo) or sum(len(pieces) for _, pieces in batch) >= 256:
                vectors = pool.map(embed, [piece for _, pieces in batch for piece in pieces])
                cache.put([(key, [next(vectors) for _ in pieces]) for key, pieces in batch])
                batch = []


def query_help() -> str:
    """How assistants are told to search, which depends on whether a model is installed."""
    if installed():
        return ("A question or keywords, matched by word and by meaning. The closest notes are returned even if none answers "
                "the question, so check that they do. Empty lists authorized memories.")
    return "A question or keywords, matched by word and not by meaning. If nothing fits, retry with synonyms. Empty lists authorized memories."


def warm() -> None:
    """Load the model ahead of the first search, without holding anything up."""
    if installed():
        threading.Thread(target=embedder, name="aikb-search-model", daemon=True).start()


class Meaning:
    """Word ranking improved by meaning, for one search by one assistant."""

    def __init__(self, service: Any, state: dict[str, Any]) -> None:
        self.service, self.state = service, state

    def rank(self, query: str, documents: Iterable[ranking.Document]) -> list[ranking.Document]:
        if not installed() or not ranking.query_terms(query):
            return ranking.rank(query, documents)
        documents = list(documents)
        try:
            ranked = self._rank(query, documents)
        except Exception:
            ranked = None
            for document in documents:
                document.similarity = document.focus = None
        return ranking.rank(query, documents) if ranked is None else ranked

    def _rank(self, query: str, documents: list[ranking.Document]) -> list[ranking.Document] | None:
        """None means words only: no model, nothing to rank, or an index that is not complete.

        Which of these applies depends only on sections this assistant may read.
        """
        if not documents and _cache_path(self.service).exists():
            background.start(self.service, [], missing=False)  # the last section went; so must its vector
        model = embedder() if documents else None
        if model is None:
            return None
        cache = _cache(_cache_path(self.service))
        cache.refresh()
        blocked = legacy_markdown._screener()
        safe = [d for d in documents if _safe(d, blocked)]
        keys = [cache.key(_describe(d), d.body) for d in safe]
        missing = [d for d, key in zip(safe, keys) if key not in cache.rows]
        if sum(1 + len(d.body) // (CHUNK_TOKENS * 2) for d in missing) > INLINE_CHUNKS:
            background.start(self.service, safe, missing=True)
            return None
        _embed_missing(cache, model, missing)
        rows = [cache.rows[key] for key in keys]
        background.start(self.service, safe, missing=False)
        return self._combine(query, documents, safe, rows, model) if safe else None

    def _combine(self, query: str, documents: list[ranking.Document], safe: list[ranking.Document], rows: list[Any], model: Embedder) -> list[ranking.Document]:
        np, spec = model.np, model.spec
        vectors = np.concatenate([row[1] for row in rows]).astype(np.float32)
        vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
        similarity = vectors @ model.query(query)
        starts = np.cumsum([0] + [len(row[1]) for row in rows[:-1]])
        best = np.maximum.reduceat(similarity, starts)
        score: dict[int, float] = {}
        first: dict[int, Any] = {}
        for i, document in enumerate(safe):
            document.similarity = float(best[i])
            score[id(document)] = document.similarity / spec.spread
            first[id(document)] = vectors[starts[i]]
        results = []
        for document, strength in ranking.rank_with_strength(query, documents):
            if strength < WEAK_WORD_FLOOR and (document.similarity is not None and document.similarity < spec.floor):
                continue
            score[id(document)] = score.get(id(document), spec.floor / spec.spread) + WORD_WEIGHT * strength
            results.append(document)
        by_words = {id(document) for document in results}
        for i in np.argsort(-best, kind="stable")[:MEANING_RESULTS]:
            document = safe[i]
            if document.similarity >= spec.floor and id(document) not in by_words:
                piece = starts[i] + int(np.argmax(similarity[starts[i]:starts[i] + len(rows[i][1])]))
                document.focus = int(rows[i][0][piece - starts[i]])
                results.append(document)
        results.sort(key=lambda d: (-score[id(d)], d.title, d.heading))
        return self._newer_first(results, score, first, spec)

    def _newer_first(self, results: list[ranking.Document], score: dict[int, float], first: dict[int, Any], spec: Spec) -> list[ranking.Document]:
        """Among closely related memories that match about equally well, show the one saved last first."""
        if self.state is None:  # the current format, where each memory carries its own date
            def saved(memory: dict[str, Any]) -> str:
                return memory.get("saved", "")
        else:
            recorded = {r["id"]: r["recorded_at"] for r in self.state["receipts"]}
            latest = self.state["latest_receipt_by_slot"]

            def saved(memory: dict[str, Any]) -> str:
                return recorded.get(latest.get(memory["slot_key"]), "")
        when = {id(d): saved(d.payload) for d in results[:12] if isinstance(d.payload, dict) and id(d) in first}
        for a in range(min(12, len(results))):
            for b in range(a + 1, min(12, len(results))):
                old, new = results[a], results[b]
                if (when.get(id(new), "") > when.get(id(old), "~") and score[id(old)] - score[id(new)] < NEWER_GAP
                        and float(first[id(old)] @ first[id(new)]) >= spec.related):
                    results.insert(a, results.pop(b))
        return results


def _cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Local shared embedding worker for AIKB search by meaning.")
    parser.add_argument("--serve", action="store_true", help="Serve one model on 127.0.0.1 until idle.")
    parser.add_argument("--model", default=None)
    parser.add_argument("--models-dir", default=None)
    parser.add_argument("--idle-seconds", type=float, default=None)
    args = parser.parse_args(argv)
    if not args.serve:
        parser.print_help()
        return 2
    if args.model:
        os.environ["AIKB_SEARCH_MODEL"] = args.model
    if args.models_dir:
        os.environ["AIKB_SEARCH_MODELS"] = args.models_dir
    server = start_shared_server(idle_seconds=args.idle_seconds)
    try:
        # The watchdog sets _stop before closing the listener and removing the endpoint.
        # Keep the process alive until that cleanup completes.
        while not server._done.wait(1.0):
            pass
    except KeyboardInterrupt:
        pass
    finally:
        server.stop()
        server._done.wait()
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli())
