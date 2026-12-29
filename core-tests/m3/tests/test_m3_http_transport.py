"""Real HTTP Smart-Transport tests for M3 using local git-http-backend.

Tests genuine HTTP wire transport (subpath `/forgejo/team/aikb-kb.git`, Basic Auth 401
enforcement, ephemeral GIT_ASKPASS credentials, Forgejo REST visibility API probe,
two-computer push/pull/conflict preservation, public-flip block, and fail-closed unknown).
"""

from __future__ import annotations

import base64
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
M1_ROOT = ROOT.parent / "m1"
for p in (ROOT, M1_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from src.service import AikbM1Service  # noqa: E402
from m3_sync.sync_and_restore import (  # noqa: E402
    _git,
    make_forgejo_visibility_resolver,
    sync_workspace_with_remote,
)


def _find_git_http_backend() -> Path | None:
    exec_path = subprocess.run(
        ["git", "--exec-path"], capture_output=True, text=True, check=True
    ).stdout.strip()
    cand = Path(exec_path) / "git-http-backend"
    return cand if cand.is_file() and os.access(cand, os.X_OK) else None


def _write_askpass(dir_path: Path, username: str, token_env_var: str) -> Path:
    script = dir_path / "git-askpass.sh"
    script.write_text(
        "#!/usr/bin/env bash\n"
        'prompt="$1"\n'
        'case "$prompt" in\n'
        f'  *Username*) printf "%s\\n" "{username}" ;;\n'
        f'  *) printf "%s\\n" "${{{token_env_var}}}" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    script.chmod(stat.S_IRWXU)
    return script


class _ForgejoHttpServer:
    def __init__(self, git_root: Path, backend: Path, token: str) -> None:
        self.git_root = git_root
        self.backend = backend
        self.token = token
        self.state: dict[str, Any] = {"private": True, "auth_required": True}
        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), self._make_handler())
        self.port = self._httpd.server_address[1]
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)

    def _authorized(self, headers: Any) -> bool:
        auth = headers.get("Authorization", "")
        if auth == f"token {self.token}":
            return True
        if auth.startswith("Basic "):
            try:
                decoded = base64.b64decode(auth[6:]).decode("utf-8")
                return ":" in decoded and decoded.split(":", 1)[1] == self.token
            except Exception:
                return False
        return False

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        srv = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

            def _handle(self) -> None:
                parsed = urlsplit(self.path)
                if srv.state["auth_required"] and not srv._authorized(self.headers):
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="Forgejo"')
                    self.end_headers()
                    return

                # Mock Forgejo REST visibility endpoint under subpath /forgejo
                if parsed.path == "/forgejo/api/v1/repos/team/aikb-kb":
                    payload = json.dumps(
                        {"full_name": "team/aikb-kb", "private": bool(srv.state["private"])}
                    ).encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return

                if not parsed.path.startswith("/forgejo/"):
                    self.send_response(404)
                    self.end_headers()
                    return

                rel_git_path = parsed.path[len("/forgejo") :]
                content_len = int(self.headers.get("Content-Length", "0") or "0")
                body = self.rfile.read(content_len) if content_len > 0 else b""

                env = {
                    **os.environ,
                    "GIT_PROJECT_ROOT": str(srv.git_root),
                    "GIT_HTTP_EXPORT_ALL": "1",
                    "PATH_INFO": rel_git_path,
                    "QUERY_STRING": parsed.query,
                    "REQUEST_METHOD": self.command,
                    "REMOTE_USER": "svc_test",
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                    "CONTENT_LENGTH": str(len(body)),
                }
                cp = subprocess.run(
                    [str(srv.backend)],
                    input=body,
                    capture_output=True,
                    env=env,
                    check=False,
                )
                raw = cp.stdout
                sep = b"\r\n\r\n"
                idx = raw.find(sep)
                if idx == -1:
                    sep = b"\n\n"
                    idx = raw.find(sep)
                if idx == -1:
                    self.send_response(500)
                    self.end_headers()
                    return
                hdr_block = raw[:idx].decode("iso-8859-1")
                resp_body = raw[idx + len(sep) :]
                status = 200
                headers_out: list[tuple[str, str]] = []
                for line in hdr_block.splitlines():
                    if ":" not in line:
                        continue
                    k, v = line.split(":", 1)
                    if k.strip().lower() == "status":
                        status = int(v.strip().split()[0])
                    else:
                        headers_out.append((k.strip(), v.strip()))
                self.send_response(status)
                for k, v in headers_out:
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(resp_body)))
                self.end_headers()
                self.wfile.write(resp_body)

            def do_GET(self) -> None:  # noqa: N802
                self._handle()

            def do_POST(self) -> None:  # noqa: N802
                self._handle()

        return Handler

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(timeout=5)


class TestM3RealHttpSmartTransport(unittest.TestCase):
    def test_forgejo_subpath_http_transport_auth_visibility_and_conflicts(self) -> None:
        backend = _find_git_http_backend()
        if backend is None:
            self.skipTest("git-http-backend not available on this host")

        token = "tok_test_ephemeral_9f8e7d6c5b4a"
        with tempfile.TemporaryDirectory(prefix="aikb-m3-http-") as td:
            base = Path(td)
            git_root = base / "srv"
            bare = git_root / "team" / "aikb-kb.git"
            bare.mkdir(parents=True)
            _git(bare, "init", "--bare", "-b", "main")
            _git(bare, "config", "http.receivepack", "true")

            server = _ForgejoHttpServer(git_root, backend, token)
            server.start()
            try:
                remote_url = f"http://127.0.0.1:{server.port}/forgejo/team/aikb-kb.git"
                askpass = _write_askpass(base, "svc_test", "AIKB_HTTP_TEST_TOKEN")
                git_env = {
                    "GIT_ASKPASS": str(askpass),
                    "GIT_TERMINAL_PROMPT": "0",
                    "AIKB_HTTP_TEST_TOKEN": token,
                }
                resolver = make_forgejo_visibility_resolver(token)

                # 1. Unauthenticated clone must fail (401)
                unauth = _git(
                    base,
                    "clone",
                    remote_url,
                    str(base / "unauth"),
                    check=False,
                    extra_env={"GIT_TERMINAL_PROMPT": "0"},
                )
                self.assertNotEqual(unauth.returncode, 0)

                # 2. Computer A commits approved + rejected memories and pushes over real HTTP
                ws_a, st_a = base / "comp-a", base / "st-a"
                ws_a.mkdir()
                _git(ws_a, "init", "-b", "main")
                _git(ws_a, "remote", "add", "origin", remote_url)
                svc_a = AikbM1Service(ws_a, st_a, workspace_id="ws-http-42")
                p0 = svc_a.preview_paste(
                    "- Units: Use metric measurements.\n- Unwanted: Prefer imperial cups always",
                    domain="personal",
                    connection="paste-a",
                )
                r0 = svc_a.apply_preview(
                    p0["preview_id"],
                    {
                        p0["items"][0]["revision_key"]: "accept",
                        p0["items"][1]["revision_key"]: "reject",
                    },
                )
                cid = r0["accepted_claims"][0]["claim_id"]
                _git(ws_a, "add", "personal", "_history", ".aikb/workspace.json")
                _git(ws_a, "commit", "-m", "Initial memories over HTTP")
                # Empty repo initial push (creates main ref on server)
                _git(ws_a, "push", "-u", "origin", "main", extra_env=git_env)

                # Computer B clones over real HTTP
                ws_b, st_b = base / "comp-b", base / "st-b"
                _git(base, "clone", remote_url, str(ws_b), extra_env=git_env)
                svc_b = AikbM1Service(ws_b, st_b)
                self.assertEqual(svc_b.workspace_id, "ws-http-42")
                self.assertEqual(svc_b.assistant_retrieve("claude-code", "metric")["status"], "denied")

                # 3. Computer A corrects preference and pushes via sync_workspace_with_remote
                corr_a = svc_a.correct_memory(cid, "Use metric (grams and Celsius) in recipes.")
                self.assertEqual(corr_a["status"], "ok")
                cid = corr_a["claim_id"]
                _git(ws_a, "add", "personal", "_history")
                _git(ws_a, "commit", "-m", "Correction A")
                s_a = sync_workspace_with_remote(
                    ws_a, branch="main", visibility_resolver=resolver, extra_env=git_env
                )
                self.assertEqual(s_a["status"], "pushed")
                self.assertTrue(s_a["pushed"])

                # Computer B fast-forward pulls correction over HTTP
                s_b_ff = sync_workspace_with_remote(
                    ws_b, branch="main", visibility_resolver=resolver, extra_env=git_env
                )
                self.assertEqual(s_b_ff["status"], "pulled_ff")
                self.assertIn("grams and Celsius", (ws_b / "personal" / "memories.md").read_text(encoding="utf-8"))

                # 4. Offline conflicting edits -> Computer A pushes, Computer B preserves conflict
                corr_a2 = svc_a.correct_memory(cid, "Use metric (grams) — Computer A")
                self.assertEqual(corr_a2["status"], "ok")
                cid_a = corr_a2["claim_id"]
                _git(ws_a, "add", "personal", "_history")
                _git(ws_a, "commit", "-m", "Offline A")
                corr_b2 = svc_b.correct_memory(cid, "Use metric (milliliters) — Computer B")
                self.assertEqual(corr_b2["status"], "ok")
                _git(ws_b, "add", "personal", "_history")
                _git(ws_b, "commit", "-m", "Offline B")

                self.assertEqual(
                    sync_workspace_with_remote(
                        ws_a, branch="main", visibility_resolver=resolver, extra_env=git_env
                    )["status"],
                    "pushed",
                )
                s_conf = sync_workspace_with_remote(
                    ws_b, branch="main", visibility_resolver=resolver, extra_env=git_env
                )
                self.assertEqual(s_conf["status"], "conflict_preserved")
                self.assertFalse(s_conf["pushed"])
                self.assertNotIn("<<<<<<<", (ws_b / "personal" / "memories.md").read_text(encoding="utf-8"))
                self.assertIn("Computer A", (Path(s_conf["conflict_dir"]) / "personal" / "memories.md").read_text(encoding="utf-8"))

                # 5. Flip repo visibility to PUBLIC -> visibility resolver catches it live & blocks push!
                server.state["private"] = False
                corr_a3 = svc_a.correct_memory(cid_a, "Should not upload to public repo")
                self.assertEqual(corr_a3["status"], "ok")
                _git(ws_a, "add", "personal", "_history")
                _git(ws_a, "commit", "-m", "Post public flip")
                s_pub = sync_workspace_with_remote(
                    ws_a, branch="main", visibility_resolver=resolver, extra_env=git_env
                )
                self.assertEqual(s_pub["status"], "upload_blocked")
                self.assertFalse(s_pub["pushed"])
                self.assertEqual(s_pub["safety"]["visibilities"][remote_url], "public")

                # 6. Missing auth token on visibility resolver fails closed as 'unknown'
                server.state["private"] = True
                no_tok_resolver = make_forgejo_visibility_resolver(token=None)
                s_unk = sync_workspace_with_remote(
                    ws_a, branch="main", visibility_resolver=no_tok_resolver, extra_env=git_env
                )
                self.assertEqual(s_unk["status"], "upload_blocked")
                self.assertFalse(s_unk["pushed"])
                self.assertEqual(s_unk["safety"]["visibilities"][remote_url], "unknown")

                # Verify zero token bytes leaked into .git/config
                self.assertNotIn(token, (ws_a / ".git" / "config").read_text(encoding="utf-8"))
                self.assertNotIn(token, (ws_b / ".git" / "config").read_text(encoding="utf-8"))
            finally:
                server.stop()


if __name__ == "__main__":
    unittest.main()
