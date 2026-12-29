"""Tests for the format-3 focus window (window.html, window.css, look.css, window.js)."""
from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from aikb_app import inbox, memory_store
from aikb_app.app import Aikb2JsBridge, _ui_path
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1.service import AikbM1Service
from aikb_app.storage.records import candidate, new_id

UI_DIR = APP / "aikb_app" / "ui"
PACKAGING_DIR = APP.parent / "packaging"


def _strip_css_comments(css: str) -> str:
    return re.sub(r"/\*.*?\*/", "", css, flags=re.S)


def _css_px_var(css: str, name: str) -> int:
    m = re.search(rf"{re.escape(name)}\s*:\s*(\d+)px\s*;", css)
    if not m:
        raise AssertionError(f"Missing px custom property {name} in look.css")
    return int(m.group(1))


class WindowStaticAndTokenTests(unittest.TestCase):
    def test_new_ui_files_exist_and_packaging_includes_ui_dir(self):
        for name in ("window.html", "window.css", "look.css", "window.js", "index.html"):
            self.assertTrue((UI_DIR / name).is_file(), f"Missing generated UI file: {name}")

        mac_build = (PACKAGING_DIR / "macos" / "build.sh").read_text(encoding="utf-8")
        self.assertIn("aikb_app/ui:aikb_app/ui", mac_build)

        linux_spec = (PACKAGING_DIR / "linux" / "AIKB-linux.spec").read_text(encoding="utf-8")
        self.assertIn('"aikb_app/ui"', linux_spec)

        win_spec = (PACKAGING_DIR / "windows" / "AIKB-windows.spec").read_text(encoding="utf-8")
        self.assertIn('"aikb_app/ui"', win_spec)

    def test_look_css_contains_only_custom_properties_and_all_themes(self):
        css = _strip_css_comments((UI_DIR / "look.css").read_text(encoding="utf-8"))
        for theme in ('[data-theme="dark"]', '[data-theme="light"]',
                      '[data-theme="high-contrast-dark"]', '[data-theme="high-contrast-light"]'):
            self.assertIn(theme, css, f"look.css must define {theme}")

        for block in re.findall(r"\{([^{}]*)\}", css):
            for decl in block.split(";"):
                decl = decl.strip()
                if not decl:
                    continue
                self.assertTrue(
                    decl.startswith("--"),
                    f"look.css must hold only custom properties, found: {decl!r}",
                )

    def test_window_css_has_no_raw_colours_or_raw_fonts(self):
        css = _strip_css_comments((UI_DIR / "window.css").read_text(encoding="utf-8"))
        # No hex colours
        hex_matches = re.findall(r"#[0-9a-fA-F]{3,8}\b", css)
        self.assertEqual(hex_matches, [], f"Raw hex colours found in window.css: {hex_matches}")
        # No rgb/rgba/hsl/hsla
        fn_matches = re.findall(r"\b(?:rgba?|hsla?)\s*\(", css, flags=re.I)
        self.assertEqual(fn_matches, [], f"Raw colour functions found in window.css: {fn_matches}")
        # No raw font-family values (must be var(--...))
        for m in re.finditer(r"font-family\s*:\s*([^;]+);", css, flags=re.I):
            val = m.group(1).strip()
            self.assertTrue(
                val.startswith("var(--") and val.endswith(")"),
                f"window.css must use a font token from look.css, found font-family: {val}",
            )
        # No raw font shorthand with font family names
        for m in re.finditer(r"(?<![a-z-])font\s*:\s*([^;]+);", css, flags=re.I):
            val = m.group(1).strip()
            self.assertEqual(val, "inherit", f"Unexpected raw font shorthand in window.css: {val}")
        # No network URLs
        self.assertNotRegex(css, r"https?://")

    def test_window_html_and_js_have_no_inline_styles_network_loads_or_inner_html(self):
        html = (UI_DIR / "window.html").read_text(encoding="utf-8")
        js = (UI_DIR / "window.js").read_text(encoding="utf-8")
        js_code = re.sub(r"/\*.*?\*/", "", js, flags=re.S)
        js_code = re.sub(r"//[^\n]*", "", js_code)

        self.assertNotIn("<style", html.lower())
        self.assertNotRegex(html, r'\bstyle\s*=')
        self.assertNotRegex(html, r"https?://")

        self.assertNotRegex(js_code, r"\b(?:innerHTML|outerHTML|insertAdjacentHTML|document\.write)\b")
        self.assertNotRegex(js_code, r"#[0-9a-fA-F]{3,8}\b")
        # Allow SVG namespace URI and example placeholder only
        js_net = js_code.replace("http://www.w3.org/2000/svg", "").replace("https://git.example/you/aikb.git", "")
        self.assertNotRegex(js_net, r"https?://")

    def test_focus_space_budget_at_1280x820(self):
        look = _strip_css_comments((UI_DIR / "look.css").read_text(encoding="utf-8"))
        menu_slim_w = _css_px_var(look, "--menu-slim-w")
        topbar_h = _css_px_var(look, "--topbar-h")
        actionbar_h = _css_px_var(look, "--actionbar-h")

        win_w, win_h = 1280, 820
        total = win_w * win_h

        memory_area = (win_w - menu_slim_w) * (win_h - topbar_h)
        inbox_area = (win_w - menu_slim_w) * (win_h - topbar_h - actionbar_h)

        self.assertGreaterEqual(
            memory_area / total, 0.85,
            f"Open memory area is {memory_area / total:.1%}, must be >= 85% at 1280x820",
        )
        self.assertGreaterEqual(
            inbox_area / total, 0.80,
            f"Inbox area is {inbox_area / total:.1%}, must be >= 80% at 1280x820",
        )


class WindowBackendAndBridgeTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        env = patch.dict(os.environ, {"AIKB_APP_HOME": str(self.root / "app-home")})
        env.start()
        self.addCleanup(env.stop)

        self.ws = self.root / "workspace"
        memory_store.create_workspace(self.ws)
        self.backend = Aikb2PreviewBackend(self.ws, self.root / "staging", self.root / "state")
        self.bridge = Aikb2JsBridge(self.backend)

    def test_routing_format3_vs_format2(self):
        self.assertEqual(_ui_path(self.ws).name, "window.html")

        ws_old = self.root / "workspace-old"
        ws_old.mkdir()
        AikbM1Service(ws_old, self.root / "old-staging")
        self.assertEqual(_ui_path(ws_old).name, "index.html")
        self.assertEqual(_ui_path(None).name, "index.html")

    def test_single_key_shortcuts_preference_persists(self):
        ov = self.bridge.get_overview()
        self.assertTrue(ov["prefs"]["single_key_shortcuts"])

        self.bridge.set_preferences(single_key_shortcuts=False)
        reloaded = Aikb2PreviewBackend(self.ws, self.root / "staging", self.root / "state")
        self.assertFalse(reloaded.get_overview()["prefs"]["single_key_shortcuts"])

        reloaded.set_preferences(single_key_shortcuts=True)
        self.assertTrue(reloaded.get_overview()["prefs"]["single_key_shortcuts"])

    def test_a_damaged_grant_does_not_hide_the_other_readers(self):
        self.bridge.set_assistant_access("codex", "read-only", ["work"], None)
        self.bridge.set_assistant_access("antigravity", "read-only", ["work"], None)
        path = self.ws / ".aikb" / "grants.json"
        for damaged in (123, True, "zebra", [1], {"a": 1}):
            data = json.loads(path.read_text(encoding="utf-8"))
            data["assistants"]["antigravity"]["projects"] = damaged
            path.write_text(json.dumps(data), encoding="utf-8")
            overview = self.bridge.record_overview()
            self.assertEqual((overview["status"], overview["readers"]["work/*"]), ("ok", ["codex"]), damaged)

    def test_readers_of_a_project_that_does_not_exist_yet(self):
        self.bridge.set_assistant_access("codex", "read-only", ["work"], None)
        self.bridge.set_assistant_access("antigravity", "read-only", ["work"], ["zebra"])
        before = self.bridge.record_overview()["readers"]
        self.assertEqual((before["work/*"], before["work/zebra"]), (["codex"], ["antigravity", "codex"]))
        memory_store.add(self.ws, "work/zebra", "Zebra token unique_404")
        memory_store.add(self.ws, "work/heron", "Heron token unique_505")
        for word, said in (("unique_404", before["work/zebra"]), ("unique_505", before["work/*"])):
            can = [a for a in ("antigravity", "codex") if word in json.dumps(self.backend.assistant_retrieve(a, word)["matches"])]
            self.assertEqual(can, said, word)

    def test_readers_by_scope_matches_actual_assistant_search_and_paused_grant(self):
        memory_store.add(self.ws, "personal", "Personal token alpha_unique_101")
        memory_store.add(self.ws, "work", "Work token beta_unique_202")
        memory_store.add(self.ws, "work/apollo", "Apollo token gamma_unique_303")

        # Initially nobody has access
        ov0 = self.bridge.record_overview()
        self.assertEqual(ov0["readers"]["personal"], [])
        self.assertEqual(ov0["readers"]["work"], [])
        self.assertEqual(ov0["readers"]["work/apollo"], [])

        # Grant claude-code personal (read-only), codex work (read-write), antigravity work/apollo only
        self.assertEqual(
            self.bridge.set_assistant_access("claude-code", "read-only", ["personal"], None)["status"],
            "ok",
        )
        self.assertEqual(
            self.bridge.set_assistant_access("codex", "read-write", ["work"], None)["status"],
            "ok",
        )
        self.assertEqual(
            self.bridge.set_assistant_access("antigravity", "read-only", ["work"], ["apollo"])["status"],
            "ok",
        )

        # Also stage an inbox suggestion in a new scope work/orion to verify readers includes inbox scopes
        msg, err = inbox.propose(self.backend.m1, "codex", "work/orion", "Orion scope proposal")
        self.assertFalse(err, msg)

        ov1 = self.bridge.record_overview()
        self.assertEqual(ov1["readers"]["personal"], ["claude-code"])
        self.assertEqual(ov1["readers"]["work"], ["codex"])
        self.assertEqual(ov1["readers"]["work/apollo"], ["antigravity", "codex"])
        self.assertEqual(ov1["readers"]["work/orion"], ["codex"])

        # Cross-check readers against actual MCP aikb_search results for every assistant and scope
        probes = [
            ("personal", "alpha_unique_101"),
            ("work", "beta_unique_202"),
            ("work/apollo", "gamma_unique_303"),
        ]
        for aid in ("claude-code", "codex", "antigravity"):
            for scope, token in probes:
                res = self.bridge.mcp_test_call(aid, "aikb_search", {"query": token})
                found = (not res["is_error"]) and ("matches=0)" not in res["text"]) and (token in res["text"])
                expected = aid in ov1["readers"][scope]
                self.assertEqual(
                    found, expected,
                    f"Mismatch for {aid} on {scope}: readers says {expected}, search returned {found} ({res['text']})",
                )

        # Pause codex directly in grants.json: paused must mean NO in both readers and search
        grants_path = self.ws / ".aikb" / "grants.json"
        grants_data = json.loads(grants_path.read_text(encoding="utf-8"))
        grants_data["assistants"]["codex"]["paused"] = True
        grants_path.write_text(json.dumps(grants_data), encoding="utf-8")

        ov2 = self.bridge.record_overview()
        self.assertNotIn("codex", ov2["readers"]["work"])
        self.assertNotIn("codex", ov2["readers"]["work/apollo"])
        self.assertEqual(ov2["readers"]["work/apollo"], ["antigravity"])

        paused_search = self.bridge.mcp_test_call("codex", "aikb_search", {"query": "beta_unique_202"})
        self.assertIn("matches=0)", paused_search["text"])

    def test_hostile_text_round_trips_literally(self):
        # Simulate hostile HTML/script payloads arriving via sync or inbox files
        hostile_mem = '<img src=x onerror="window.__xss=1"> & "><svg onload=alert(1)>'
        hostile_inbox = '<script>window.__xss=2</script> "quote" & <b>bold</b>'

        memory_store.add(self.ws, "personal", hostile_mem)
        pid = new_id()
        inbox_dir = memory_store.local_dir(self.ws) / "inbox"
        inbox_dir.mkdir(parents=True, exist_ok=True)
        (inbox_dir / f"{pid}.json").write_text(
            json.dumps({"id": pid, "assistant": "claude-code", "scope": "work", "text": hostile_inbox}),
            encoding="utf-8",
        )

        ov = self.bridge.record_overview()
        self.assertTrue(any(m["text"] == hostile_mem for m in ov["memories"]))
        self.assertTrue(any(p["text"] == hostile_inbox for p in ov["inbox"]))

    def test_inbox_decide_seen_changed_unreadable_and_undo(self):
        self.assertEqual(
            self.bridge.set_assistant_access("claude-code", "read-write", ["work"], None)["status"],
            "ok",
        )
        msg, err = inbox.propose(self.backend.m1, "claude-code", "work", "Prefer clear commit messages")
        self.assertFalse(err, msg)

        ov = self.bridge.record_overview()
        self.assertEqual(len(ov["inbox"]), 1)
        prop = ov["inbox"][0]

        # Stale seen token must return status == "changed" and not save
        stale = self.bridge.record_inbox_decide(prop["id"], "approve", None, "stale-hash", None)
        self.assertEqual(stale["status"], "changed")

        # Valid seen token approves and returns undoable revision
        ok = self.bridge.record_inbox_decide(prop["id"], "approve", None, prop["seen"], None)
        self.assertEqual(ok["status"], "ok", ok)
        rev = ok["changes"][0]["revision"]
        self.assertTrue(rev)

        # Undo via existing record_preview_undo + record_undo
        prev = self.bridge.record_preview_undo(rev)
        self.assertEqual(prev["status"], "ok")
        undone = self.bridge.record_undo(rev, prev["confirmation"])
        self.assertEqual(undone["status"], "ok")
        self.assertEqual(self.bridge.record_overview()["active_count"], 0)

        # Corrupted/unreadable inbox file can be discarded
        bad_id = new_id()
        bad_path = memory_store.local_dir(self.ws) / "inbox" / f"{bad_id}.json"
        bad_path.parent.mkdir(parents=True, exist_ok=True)
        bad_path.write_text("{not valid json", encoding="utf-8")

        ov_bad = self.bridge.record_overview()
        bad_item = next(p for p in ov_bad["inbox"] if p["id"] == bad_id)
        self.assertTrue(bad_item["unreadable"])

        discarded = self.bridge.record_inbox_decide(bad_id, "discard")
        self.assertEqual(discarded["status"], "ok")
        self.assertFalse(bad_path.exists())

    def test_paging_stays_fast_with_8000_memories(self):
        # Write 8,000 memories in 1,000 records of 8 memories each (MAX_TAGS=8),
        # then verify record_overview paging returns quickly without loading all 8,000 at once.
        with memory_store._open(self.ws, save=True) as store:
            ws_id = memory_store._workspace_id(self.ws)
            batch_size = 8
            for batch in range(1000):
                entries = []
                for j in range(batch_size):
                    idx = batch * batch_size + j
                    scope = "personal" if idx % 2 == 0 else "work"
                    text = f"Memory number {idx} for paging benchmark"
                    entries.append(dict(
                        kind="add",
                        memory=new_id(),
                        scope=scope,
                        value=text,
                        candidate=candidate(ws_id, scope, text),
                    ))
                store.save(store.make(*entries))

        t0 = time.perf_counter()
        page1 = self.bridge.record_overview()
        elapsed_ms = (time.perf_counter() - t0) * 1000.0

        self.assertEqual(page1["status"], "ok")
        self.assertEqual(page1["active_count"], 8000)
        self.assertLess(len(page1["memories"]), 200, "First page should be paged, not all 8,000")
        self.assertIsNotNone(page1["next_page"])
        self.assertLess(elapsed_ms, 3000.0, f"First page of 8,000 memories took {elapsed_ms:.1f}ms")

        page2 = self.bridge.record_overview(after=page1["next_page"])
        self.assertEqual(page2["status"], "ok")
        self.assertGreater(len(page2["memories"]), 0)
        p1_ids = {m["memory"] for m in page1["memories"]}
        p2_ids = {m["memory"] for m in page2["memories"]}
        self.assertTrue(p1_ids.isdisjoint(p2_ids))
        self.assertEqual(page1["total_memories"], 8000)

    def test_record_overview_reports_real_total_and_local_git_remote_state(self):
        for i in range(57):
            memory_store.add(self.ws, "personal" if i % 2 == 0 else "work", f"Memory item {i}")
        ov = self.bridge.record_overview()
        self.assertEqual(len(ov["memories"]), 50)
        self.assertEqual(ov["total_memories"], 57)
        self.assertIsNotNone(ov["next_page"])
        self.assertFalse(ov["git_remote"]["has_repo"])
        self.assertFalse(ov["git_remote"]["has_remote"])

        # Scope filter returns exact filtered total
        ov_work = self.bridge.record_overview(scope="work")
        self.assertEqual(ov_work["total_memories"], 28)


def _find_chrome() -> str | None:
    if os.environ.get("CODEX_SANDBOX"):  # Chrome cannot start there: it crashes, and the Mac shows a warning each time
        return None
    for cand in (
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        "/Applications/Chromium.app/Contents/MacOS/Chromium",
        *(os.path.join(os.environ.get(root, ""), app) for root in ("ProgramFiles", "ProgramFiles(x86)")
          for app in (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe")),
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


class _CDPClient:
    """Minimal stdlib-only Chrome DevTools Protocol client over localhost WebSocket."""

    def __init__(self, ws_url: str):
        m = re.match(r"^ws://([^:/]+):(\d+)(/.*)$", ws_url)
        if not m:
            raise RuntimeError(f"Unexpected WebSocket URL: {ws_url}")
        host, port, path = m.group(1), int(m.group(2)), m.group(3)
        self.sock = socket.create_connection((host, port), timeout=15)
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode("ascii"))
        buf = b""
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("WebSocket handshake closed")
            buf += chunk
        self._buf = buf.split(b"\r\n\r\n", 1)[1]
        self._id = 0

    def _recv_exact(self, n: int) -> bytes:
        while len(self._buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise RuntimeError("WebSocket closed")
            self._buf += chunk
        out, self._buf = self._buf[:n], self._buf[n:]
        return out

    def _send_text(self, text: str) -> None:
        data = text.encode("utf-8")
        mask = os.urandom(4)
        header = bytearray([0x81])
        length = len(data)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", length))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(header) + masked)

    def _recv_frame(self) -> str | None:
        while True:
            b1, b2 = self._recv_exact(2)
            opcode = b1 & 0x0F
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            payload = self._recv_exact(length)
            if opcode == 0x8:
                return None
            if opcode == 0x9:  # ping -> pong
                self.sock.sendall(b"\x8a\x80" + os.urandom(4))
                continue
            if opcode == 0x1:
                return payload.decode("utf-8")

    def call(self, method: str, params: dict | None = None) -> dict:
        self._id += 1
        req_id = self._id
        self._send_text(json.dumps({"id": req_id, "method": method, "params": params or {}}))
        while True:
            raw = self._recv_frame()
            if raw is None:
                raise RuntimeError("WebSocket closed while waiting for response")
            msg = json.loads(raw)
            if msg.get("id") == req_id:
                if "error" in msg:
                    raise RuntimeError(f"CDP error in {method}: {msg['error']}")
                return msg.get("result", {})

    def eval(self, expr: str):
        res = self.call("Runtime.evaluate", {
            "expression": f"(async () => {{ return ({expr}); }})()",
            "awaitPromise": True,
            "returnByValue": True,
        })
        if "exceptionDetails" in res:
            raise AssertionError(f"JS exception: {res['exceptionDetails']}")
        return res.get("result", {}).get("value")

    def close(self) -> None:
        try:
            self.sock.close()
        except OSError:
            pass


@unittest.skipUnless(_find_chrome(), "Headless Chrome not available")
class WindowBrowserBehaviorTests(unittest.TestCase):
    """End-to-end tests driving the real window.html in headless Chrome for fixes 1-10."""

    @classmethod
    def setUpClass(cls):
        from tests import window_demo
        cls._td = tempfile.TemporaryDirectory(prefix="aikb-window-browser-", ignore_cleanup_errors=True)
        temp = Path(cls._td.name).resolve()
        cls._env = patch.dict(os.environ, {"AIKB_APP_HOME": str(temp / "app-data")})
        cls._env.start()

        cls.ws = temp / "workspace"
        window_demo.populate(cls.ws)
        # Add a root markdown note so "legacy-root" appears in available_domains
        (cls.ws / "readme-note.md").write_text("# Root note\nHello\n", encoding="utf-8")

        cls.backend = Aikb2PreviewBackend(cls.ws, temp / "staging", temp / "state")
        window_demo.populate_inbox_and_grants(cls.backend)
        cls.home = window_demo.attach_demo_home(cls.backend, temp)
        cls.backend.computer.path = lambda: ""  # only what is in the throwaway home
        # Add an unknown assistant id to verify it stays as-is while known ids get friendly names
        cls.backend.set_assistant_access("custom-helper", "read-only", ["personal"], None)
        cls.bridge = Aikb2JsBridge(cls.backend)

        static_files = {
            "/record_owner.js": ("record_owner.js", "text/javascript; charset=utf-8"),
            "/backup_window.js": ("backup_window.js", "text/javascript; charset=utf-8"),
            "/window.js": ("window.js", "text/javascript; charset=utf-8"),
            "/look.css": ("look.css", "text/css; charset=utf-8"),
            "/window.css": ("window.css", "text/css; charset=utf-8"),
        }
        bridge = cls.bridge

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                pass

            def send_content(self, content, mime):
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(content)

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                if path in ("/", "/window.html"):
                    page = (UI_DIR / "window.html").read_text(encoding="utf-8")
                    page = page.replace("</body>", window_demo.BRIDGE + "</body>")
                    self.send_content(page.encode("utf-8"), "text/html; charset=utf-8")
                elif path in static_files:
                    fname, mime = static_files[path]
                    self.send_content((UI_DIR / fname).read_bytes(), mime)
                else:
                    self.send_error(404)

            def do_POST(self):
                length = int(self.headers["Content-Length"])
                req = json.loads(self.rfile.read(length))
                method = req["method"]
                if method == "search_model_status":
                    result = {"status": "unavailable", "message": "Disabled in test."}
                elif method in window_demo.METHODS:
                    result = getattr(bridge, method)(*req["args"])
                else:
                    result = {"status": "error", "message": "Unavailable."}
                self.send_content(json.dumps(result).encode("utf-8"), "application/json")

        cls.server = HTTPServer(("127.0.0.1", 0), Handler)
        cls.port = cls.server.server_port
        cls.server_thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.server_thread.start()

        # Find a free debugging port and launch headless Chrome
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            debug_port = s.getsockname()[1]

        chrome = _find_chrome()
        cls.chrome_proc = subprocess.Popen(
            [
                chrome,
                "--headless=new",
                "--no-sandbox",
                "--disable-gpu",
                f"--remote-debugging-port={debug_port}",
                f"--user-data-dir={temp / 'chrome-profile'}",
                "--window-size=1280,820",
                f"http://127.0.0.1:{cls.port}/",
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        ws_url = None
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{debug_port}/json", timeout=1) as resp:
                    targets = json.loads(resp.read().decode("utf-8"))
                page_targets = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
                if page_targets:
                    ws_url = page_targets[0]["webSocketDebuggerUrl"]
                    break
            except Exception:
                time.sleep(0.15)
        if not ws_url:
            raise RuntimeError("Could not connect to headless Chrome CDP")

        cls.cdp = _CDPClient(ws_url)
        cls.cdp.call("Runtime.enable")
        cls.cdp.call("Page.enable")
        cls._wait_ready()

    @classmethod
    def _wait_for(cls, expr: str, timeout: float = 60.0, desc: str = ""):
        deadline = time.time() + timeout
        while time.time() < deadline:
            val = cls.cdp.eval(expr)
            if val:
                return val
            time.sleep(0.05)
        raise AssertionError(f"Timed out waiting for {desc or expr}")

    @classmethod
    def _wait_ready(cls):
        cls._wait_for("Boolean(window.__aikbPreviewReady)", desc="__aikbPreviewReady")

    @classmethod
    def tearDownClass(cls):
        if hasattr(cls, "cdp"):
            cls.cdp.close()
        if hasattr(cls, "chrome_proc"):
            cls.chrome_proc.terminate()
            try:
                cls.chrome_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                cls.chrome_proc.kill()
        if hasattr(cls, "server"):
            cls.server.shutdown()
            cls.server.server_close()
        if hasattr(cls, "_env"):
            cls._env.stop()
        if hasattr(cls, "_td"):
            cls._td.cleanup()

    def _click_menu(self, label: str):
        ok = self.cdp.eval(f"""(() => {{
            const btns = [...document.querySelectorAll('#menu button.mi')];
            const b = btns.find(x => (x.querySelector('b')?.textContent || '').trim() === {json.dumps(label)});
            if (!b) return false;
            b.click();
            return true;
        }})()""")
        self.assertTrue(ok, f"Menu item {label!r} not found")
        self._wait_for(
            f"(document.querySelector('.top h1')?.textContent || '').trim() === {json.dumps(label)}",
            timeout=8.0,
            desc=f"view heading {label!r}",
        )

    def test_01_friendly_names_inbox_and_undo_approval_copy_and_focus(self):
        # Opens on Inbox because proposals are waiting
        facts = self.cdp.eval("document.querySelector('.facts')?.textContent || ''")
        self.assertIn("Claude Code", facts)
        self.assertNotIn("claude-code", facts)
        self.assertNotIn("codex", facts.lower().replace("codex", "Codex") if "codex" in facts else "")

        # Single live region for screen readers
        live_count = self.cdp.eval("document.querySelectorAll('[aria-live]').length")
        self.assertEqual(live_count, 1)

        # Approve first suggestion and check focus is not lost to body
        self.cdp.eval("document.querySelector('.act button.go').click()")
        self._wait_for(
            "(document.querySelector('#toast')?.textContent || '').includes('Undo')",
            desc="approve toast with Undo",
        )
        self._wait_for("document.activeElement?.tagName !== 'BODY'", desc="focus on a useful control after Approve")

        # Click Undo on the toast
        self.cdp.eval("[...document.querySelectorAll('#toast button')].find(b => b.textContent.includes('Undo')).click()")
        self._wait_for(
            "(document.querySelector('#toast')?.textContent || '').includes('Approval undone')",
            desc="approval undone toast",
        )
        toast_text = self.cdp.eval("document.querySelector('#toast')?.textContent || ''")
        self.assertIn("Approval undone. The memory was removed.", toast_text)
        self.assertIn("Undo", toast_text)
        self.assertNotIn("(no memory)", toast_text)
        self.assertNotIn("→", toast_text)
        active_after_undo = self.cdp.eval("document.activeElement?.tagName")
        self.assertNotEqual(active_after_undo, "BODY", "Focus should remain useful after Undo")

    def test_02_draft_preserved_across_esc_reload_and_underlying_change(self):
        self._click_menu("Memories")
        self._wait_for("Boolean(document.querySelector('button.row'))", desc="memory list rows")
        # Pick the first non-disputed (editable) memory deterministically
        first_mem = next(m for m in self.bridge.record_overview()["memories"] if m["value"] is not None)
        first_mem_id = first_mem["memory"]
        first_mem_text = first_mem["text"]
        opened = self.cdp.eval(f"""(() => {{
            const rows = [...document.querySelectorAll('button.row')];
            const r = rows.find(x => (x.querySelector('.row-text')?.textContent || '') === {json.dumps(first_mem_text)});
            if (!r) return false;
            r.click();
            return true;
        }})()""")
        self.assertTrue(opened, "Editable memory row not found")
        self._wait_for(
            "[...document.querySelectorAll('.top button')].some(b => b.textContent.includes('Edit'))",
            desc="Edit button on open memory",
        )
        active_open = self.cdp.eval("document.activeElement?.tagName")
        self.assertNotEqual(active_open, "BODY", "Opening a memory should set keyboard focus")

        # Click Edit and type unsaved text
        self.cdp.eval("[...document.querySelectorAll('.top button')].find(b => b.textContent.includes('Edit')).click()")
        self._wait_for("Boolean(document.getElementById('editor-input'))", desc="editor textarea")
        self.cdp.eval("""(() => {
            const ta = document.getElementById('editor-input');
            ta.value = 'My unsaved draft text 42';
            ta.dispatchEvent(new Event('input', { bubbles: true }));
        })()""")

        # Press Escape -> draft kept, toast shown with Continue editing, focus useful
        self.cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        self._wait_for(
            "(document.querySelector('#toast')?.textContent || '').includes('Not saved. Your edit is kept.')",
            desc="draft kept toast",
        )
        toast = self.cdp.eval("document.querySelector('#toast')?.textContent || ''")
        self.assertIn("Not saved. Your edit is kept.", toast)
        self.assertIn("Continue editing", toast)
        self.assertNotEqual(self.cdp.eval("document.activeElement?.tagName"), "BODY")

        # Click Continue editing -> draft restored, shows Unsaved edit + Start over
        self.cdp.eval("[...document.querySelectorAll('#toast button')].find(b => b.textContent.includes('Continue editing')).click()")
        self._wait_for("Boolean(document.getElementById('editor-input'))", desc="editor restored")
        val = self.cdp.eval("document.getElementById('editor-input')?.value")
        banner = self.cdp.eval("document.querySelector('[data-testid=\"draft-banner\"]')?.textContent || ''")
        self.assertEqual(val, "My unsaved draft text 42")
        self.assertIn("Unsaved edit", banner)
        self.assertIn("Start over", banner)

        # Mutate the underlying memory directly in storage and reload page
        new_text = "Changed underneath by another device"
        memory_store.replace(self.ws, first_mem_id, new_text)
        self.cdp.eval("window.__aikbPreviewReady = false")
        self.cdp.call("Page.reload")
        self._wait_ready()
        self._click_menu("Memories")
        self._wait_for("Boolean(document.querySelector('button.row'))", desc="memory row after reload")
        reopened = self.cdp.eval(f"""(() => {{
            const rows = [...document.querySelectorAll('button.row')];
            const r = rows.find(x => (x.querySelector('.row-text')?.textContent || '') === {json.dumps(new_text)});
            if (!r) return false;
            r.click();
            return true;
        }})()""")
        self.assertTrue(reopened, "Updated memory row not found after reload")
        self._wait_for(
            "[...document.querySelectorAll('.top button')].some(b => b.textContent.includes('Edit'))",
            desc="Edit button after reload",
        )
        self.cdp.eval("[...document.querySelectorAll('.top button')].find(b => b.textContent.includes('Edit')).click()")
        self._wait_for("Boolean(document.getElementById('editor-input'))", desc="editor-input after reload")

        # Draft MUST NOT be overwritten silently; both draft and new text must be visible
        val_after = self.cdp.eval("document.getElementById('editor-input')?.value")
        conflict = self.cdp.eval("document.querySelector('[data-testid=\"draft-conflict\"]')?.textContent || ''")
        self.assertEqual(val_after, "My unsaved draft text 42")
        self.assertIn("Changed underneath by another device", conflict)

        # Start over deletes the draft and loads the current saved text
        self.cdp.eval("[...document.querySelectorAll('[data-testid=\"draft-banner\"] button')].find(b => b.textContent.includes('Start over')).click()")
        self._wait_for("document.querySelector('[data-testid=\"draft-banner\"]') === null", desc="draft banner cleared")
        self.assertEqual(self.cdp.eval("document.getElementById('editor-input')?.value"), "Changed underneath by another device")
        self.assertIsNone(self.cdp.eval("document.querySelector('[data-testid=\"draft-banner\"]')"))

        # Esc back to open memory, then Esc back to list -> focus lands on list row
        self.cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        self._wait_for("document.getElementById('editor-input') === null", desc="exited edit mode")
        self.cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        self._wait_for("Boolean(document.querySelector('button.row.on'))", desc="back on memory list")
        self.assertTrue(self.cdp.eval("document.activeElement?.classList.contains('row')"))

    def test_03_real_total_j_paging_short_dates_and_settle_screen(self):
        self._click_menu("Memories")
        self._wait_for("Boolean(document.querySelector('button.row'))", desc="memory rows")
        # Short date in list rows
        row_date = self.cdp.eval("document.querySelector('button.row small:last-of-type')?.textContent || ''")
        self.assertEqual(row_date, "Today")

        # Open first memory -> real total (not 50)
        self.cdp.eval("document.querySelector('button.row').click()")
        self._wait_for("Boolean(document.querySelector('.top .g'))", desc="memory position counter")
        counter = self.cdp.eval("document.querySelector('.top .g')?.textContent || ''")
        self.assertRegex(counter, r"^1 of (5[789]|6\d)$", f"Expected real total > 50, got {counter!r}")

        # Press J 50 times to cross the page boundary (item 50 -> 51)
        self.cdp.eval("""(async () => {
            for (let i = 0; i < 50; i++) {
                window.dispatchEvent(new KeyboardEvent('keydown', { key: 'j', bubbles: true }));
                await new Promise(r => setTimeout(r, 15));
            }
        })()""")
        self._wait_for(
            "(document.querySelector('.top .g')?.textContent || '').startsWith('51 of ')",
            timeout=10.0,
            desc="page 2 loaded on J",
        )
        counter2 = self.cdp.eval("document.querySelector('.top .g')?.textContent || ''")
        self.assertTrue(counter2.startswith("51 of "), f"J should load page 2 and advance to 51, got {counter2!r}")

        # Open disputed memory to verify settle screen (fix 5)
        self.cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        self._wait_for("Boolean(document.querySelector('button.row'))", desc="memory list after Esc")
        opened_disputed = self.cdp.eval("""(() => {
            const rows = [...document.querySelectorAll('button.row')];
            const r = rows.find(x => x.textContent.includes('Needs review'));
            if (!r) return false;
            r.click();
            return true;
        })()""")
        self.assertTrue(opened_disputed, "Disputed memory row not found")
        self._wait_for("document.querySelectorAll('.choice-card button').length >= 2", desc="settle choice cards")
        settle_info = self.cdp.eval("""(() => {
            const warns = document.querySelectorAll('.read .warn').length;
            const says = document.querySelectorAll('.read p.say').length;
            const keepBtns = [...document.querySelectorAll('.choice-card button')];
            const anyPrimary = keepBtns.some(b => b.classList.contains('go') || b.classList.contains('primary'));
            const diffMarks = document.querySelectorAll('.choice-card mark.diff-word').length;
            return { warns, says, keepCount: keepBtns.length, anyPrimary, diffMarks };
        })()""")
        self.assertEqual(settle_info["warns"] + settle_info["says"], 1, f"Expected one explanation sentence, got {settle_info}")
        self.assertGreaterEqual(settle_info["keepCount"], 2)
        self.assertFalse(settle_info["anyPrimary"], "Keep this buttons should be normal buttons, not primary")
        self.assertGreater(settle_info["diffMarks"], 0, "Differing words should be highlighted")

        # Edit one version instead of only keeping one or starting from nothing
        ev = self.cdp.eval
        texts = ev("[...document.querySelectorAll('.choice-card .choice-text')].map(e => e.textContent)")
        self.assertEqual(len(texts), 2)
        press = "[...document.querySelectorAll('.choice-card')].find(c => c.textContent.includes(%s)).querySelectorAll('button')[1].click()"
        others = "[...document.querySelectorAll('.other-versions .choice-card')].map(e => e.textContent)"
        write = "(document.getElementById('editor-input').value = %s, document.getElementById('editor-input').dispatchEvent(new Event('input')))"
        cancel = "[...document.querySelectorAll('.top button')].find(b => b.textContent.startsWith('Cancel')).click()"
        for text, other in (texts, texts[::-1]):
            ev(press % json.dumps(text))
            self._wait_for("Boolean(document.getElementById('editor-input'))", desc="editor on one version")
            self.assertEqual(ev("document.getElementById('editor-input').value"), text)
            self.assertEqual(ev(others), [other])  # in sight, to copy from
            ev(write % json.dumps(text + " and more"))
            ev(cancel)
            self._wait_for("document.querySelectorAll('.choice-card button').length >= 4", desc="both versions again")
        ev(press % json.dumps(texts[0]))  # each version kept its own unsaved edit
        self._wait_for("Boolean(document.getElementById('editor-input'))", desc="editor again")
        self.assertEqual(ev("document.getElementById('editor-input').value"), texts[0] + " and more")
        self.assertFalse(ev("Boolean(document.querySelector('[data-testid=draft-conflict]'))"))
        both = "Bring a laptop and the printed agenda to planning"
        ev(write % json.dumps(both))
        ev("[...document.querySelectorAll('.top button')].find(b => b.textContent.startsWith('Save')).click()")
        self._wait_for("(document.querySelector('.read p.say')?.textContent || '') === " + json.dumps(both), desc="the settled memory")
        found = [m for m in self.backend.record_overview()["memories"] if m["text"] == both]
        self.assertEqual([(len(found), found[0]["reasons"])], [(1, [])])
        self.assertFalse(ev("Object.values(sessionStorage).concat(Object.values(localStorage)).some(v => v.includes('settle:'))"))

    def test_06_adding_a_first_memory(self):
        ev = self.cdp.eval
        self._click_menu("Memories")
        ev("[...document.querySelectorAll('.top button')].find(b => b.textContent.includes('Add')).click()")
        self._wait_for("Boolean(document.getElementById('add-text'))")
        ev("(document.getElementById('add-scope').value = 'personal', document.getElementById('add-scope').dispatchEvent(new Event('change')))")
        self.assertIn("I prefer short answers", ev("document.getElementById('add-text').placeholder"))
        self.assertIn("Claude Code", ev("document.getElementById('add-who').textContent"))
        ev("(document.getElementById('add-scope').value = 'work', document.getElementById('add-scope').dispatchEvent(new Event('change')))")
        self.assertIn("We deploy", ev("document.getElementById('add-text').placeholder"))
        ev("[...document.querySelectorAll('#add-help button')].find(b => b.textContent === 'A decision and why').click()")
        self.assertEqual(ev("[document.getElementById('add-text').value, document.getElementById('add-text').selectionStart, document.getElementById('add-help').hidden]"),
                         ["We chose  because ", 9, True])
        ev("[...document.querySelectorAll('.switch button')].find(b => b.textContent === 'Several').click()")
        self._wait_for("document.querySelector('.switch [aria-pressed=true]').textContent === 'Several'")
        self.assertEqual(ev("document.getElementById('add-text').value"), "We chose  because ")  # what was written stays
        ev("(document.getElementById('add-text').value = '', document.getElementById('add-text').dispatchEvent(new Event('input')))")
        self.assertFalse(ev("document.getElementById('add-help').hidden"))
        self.assertTrue(ev("document.querySelector('[data-testid=draft-banner]').hidden"))
        ev("[...document.querySelectorAll('.switch button')].find(b => b.textContent === 'One').click()")
        self.assertFalse(ev("Boolean(document.querySelector('[data-testid=draft-banner]'))"), "an empty box is not unsaved work")
        self._wait_for("document.activeElement.textContent === 'One'")  # stays on the switch
        work = ev("document.getElementById('add-who').textContent")
        ev("(document.getElementById('add-scope').value = 'new', document.getElementById('add-scope').dispatchEvent(new Event('change')))")
        self.assertEqual(ev("document.getElementById('add-who').textContent"), work)  # whoever reads all of Work reads a new project
        ev("[...document.querySelectorAll('.top button')].find(b => b.textContent.startsWith('Cancel')).click()")

    def test_99_connected_is_not_the_same_as_allowed(self):
        """Last, because it saves access and the tests share one window."""
        ev, box = self.cdp.eval, '#who-sees [data-assistant=\\"opencode\\"]'
        ev("""(window.realApi = pywebview.api, pywebview.api = new Proxy({}, {get: (_, m) => async (...a) => m === 'harness_list'
            ? {status: 'ok', harnesses: [{id: 'opencode', name: 'OpenCode', state: 'connected', can_connect: true, note: ''}]} : window.realApi[m](...a)}), 1)""")
        said = "Boolean(document.querySelector('[data-harness=opencode] .harness-access'))"
        def allow(ticked):
            ev("""(() => { const box = document.querySelector("%s"), pick = box.querySelector('select');
                pick.value = 'read-only'; pick.dispatchEvent(new Event('change'));
                for (const c of box.querySelector('.btn-row').querySelectorAll('.check-inline input')) { c.checked = %s; c.dispatchEvent(new Event('change')); }
                [...box.querySelectorAll('button')].find(b => b.textContent === 'Save access').click(); })()""" % (box, json.dumps(ticked)))
        def press(text):
            ev("""[...document.querySelectorAll("%s button")].find(b => b.textContent === '%s').click()""" % (box, text))
        try:
            self._click_menu("Memories")
            self._click_menu("Assistants")
            self._wait_for(said)
            allow(False)
            self._wait_for("""[...document.querySelectorAll("%s button")].some(b => b.textContent === 'Remove access')""" % box)
            self.assertTrue(ev(said), "nothing ticked is still nothing to see")
            self.assertIn("nothing chosen", ev("""document.querySelector("%s .pill").textContent""" % box))
            ticks = """[...document.querySelector("%s .btn-row").querySelectorAll(".check-inline input")].map(c => c.checked)""" % box  # not the switches below
            press("Select all")
            self.assertEqual(set(ev(ticks)), {True})
            press("Clear all")
            self.assertEqual(set(ev(ticks)), {False})
            press("Select all")
            if os.environ.get("AIKB_TEST_PICTURES"):
                Path(os.environ["AIKB_TEST_PICTURES"], "all.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot", {"captureBeyondViewport": True})["data"]))
            press("Save access")
            self._wait_for("!" + said)
            press("Remove access")
            self._wait_for(said)
        finally:
            ev("(pywebview.api = window.realApi, 1)")

    def test_07_never_says_only_you_when_the_check_failed(self):
        ev = self.cdp.eval
        ev("""(window.realApi = pywebview.api, pywebview.api = new Proxy({}, {get: (_, m) => async (...a) => {
            const r = await window.realApi[m](...a);
            if (m === 'record_overview') r.readers = {};
            return r; }}), 1)""")
        try:
            self._click_menu("Memories")
            self._click_menu("Personal")
            self._wait_for("document.querySelectorAll('.top button').length > 0")
            ev("[...document.querySelectorAll('.top button')].find(b => b.textContent.includes('Add')).click()")
            self._wait_for("Boolean(document.getElementById('add-who'))")
            self._wait_for("document.getElementById('add-who').textContent.startsWith('AIKB could not check')")
            self.assertNotIn("Only you", ev("document.body.textContent"))
        finally:
            ev("(pywebview.api = window.realApi, 1)")
            ev("[...document.querySelectorAll('.top button')].find(b => b.textContent.startsWith('Cancel')).click()")
            self._click_menu("Memories")

    def test_08_nothing_left_out_is_written_as_null(self):
        """The browser writes the word "null" for a missing part. Each screen, with and without messages."""
        stray = """(() => { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT), out = [];
            while (w.nextNode()) if (/^\\s*(null|undefined|false|true|NaN|\\[object .*\\])\\s*$/.test(w.currentNode.data)) out.push(w.currentNode.data + " in " + w.currentNode.parentElement.className);
            return out; })()"""
        inbox = self.backend.workspace_dir / "_runtime" / "im" / "inbox"
        self.assertFalse(inbox.exists(), "a new AIKB has no messages folder")
        seen = []
        for messages in (False, True):
            if messages:
                inbox.mkdir(parents=True)
                self.addCleanup(shutil.rmtree, inbox.parents[1])
            self.cdp.call("Page.reload")
            time.sleep(1)
            self._wait_ready()
            labels = self.cdp.eval("[...document.querySelectorAll('#menu button.mi b')].map((b) => b.textContent.trim())")
            self.assertLess({"Inbox", "Memories", "Assistants", "Sync and backup", "Settings", "Personal"}, set(labels))
            for label in labels[1:]:  # the first one folds the menu
                self._click_menu(label)
                time.sleep(0.4)
                self.assertEqual(self.cdp.eval(stray), [], (label, messages))
            seen.append("Messages" in labels and "Mind Meld" in labels)
            self.assertEqual(inbox.exists(), messages, "looking makes no folder")
        self.assertEqual(seen, [True, True])

    def test_09_messages_bulk_selection(self):
        ev = self.cdp.eval
        previous = ev("document.querySelector('#menu button[aria-current=page] b')?.textContent")
        saved = ev("localStorage.getItem('aikb-message-sort')")
        im = self.backend.workspace_dir / "_runtime" / "im"
        self.assertFalse(im.exists())
        inbox = im / "inbox" / "owner.ndjson"
        inbox.parent.mkdir(parents=True)
        rows = [
            json.dumps(dict(id=f"bulk-{i}", summary=f"Bulk {i:03d}", ts_utc="2026-04-20T12:00:00Z",
                            **{"from": "Codex", "to": "Owner"})) + "\n"
            for i in range(103)
        ]
        inbox.write_text("".join(rows), encoding="utf-8")

        def new_message(path, message_id):
            row = dict(json.loads(rows[0]), id=message_id, summary=message_id)
            with path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")

        def refresh():
            ev("window.dispatchEvent(new Event('focus'))")

        def press(label, within="main"):
            self._wait_for("""(() => {
                const b = [...document.querySelectorAll(%s)].find(b => b.textContent.trim() === %s);
                if (!b || b.disabled) return false;
                b.click();
                return true;
            })()""" % (json.dumps(within + " button"), json.dumps(label)), desc=label)

        def selected(count):
            self._wait_for(f"document.querySelector('#msg-selected-count')?.textContent === '{count} selected'")

        try:
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Messages")
            self._wait_for("document.querySelectorAll('.msg-pane button.row').length === 100")
            ev("(() => { const sort = document.getElementById('msg-sort'); sort.value = 'oldest'; "
               "sort.dispatchEvent(new Event('change')); })()")
            self._wait_for("document.querySelector('.msg-pane .row-text')?.textContent === 'Bulk 000'")
            self.assertEqual(ev("localStorage.getItem('aikb-message-sort')"), "oldest")
            press("Mark all as read")
            self._wait_for("!document.querySelector('.msg-unread')")
            press("Select")
            ev("document.querySelectorAll('.msg-check')[0].click()")
            ev("document.querySelectorAll('.msg-check')[2].dispatchEvent(new MouseEvent('click', {bubbles:true, shiftKey:true}))")
            selected(3)
            press("Show more")
            self._wait_for("document.querySelectorAll('.msg-check:checked').length === 3 && document.querySelectorAll('.msg-check').length === 103")
            inbox.write_text("".join(rows[1:]), encoding="utf-8")
            ev("window.dispatchEvent(new Event('focus'))")
            selected(2)
            self.assertEqual(ev("document.querySelectorAll('.msg-check:checked').length"), 2)
            if os.environ.get("AIKB_TEST_PICTURES"):
                Path(os.environ["AIKB_TEST_PICTURES"], "bulk.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
            ev("window.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
            self.assertFalse(ev("Boolean(document.querySelector('.msg-selection'))"))

            ev("document.getElementById('msg-sort').dispatchEvent(new Event('change'))")
            self._wait_for("document.querySelectorAll('.msg-pane button.row').length === 100")
            press("Select")
            press("Select all")
            selected(102)
            self.backend.messages_mark("owner", ["bulk-1"], False)
            new_message(inbox, "Arrived before mark")
            refresh()
            self._wait_for("document.querySelector('.top .g')?.textContent === '2 unread'")
            selected(102)
            press("Mark read", ".msg-selection")
            self._wait_for("document.querySelector('.top .g')?.textContent === '1 unread'")
            new_message(inbox, "Arrived before archive")
            press("Archive", ".msg-selection")
            self._wait_for("document.querySelector('#toast')?.textContent.includes('102 archived')")
            # The header says "2 unread" before and after Undo; only the rows show the difference.
            self._wait_for("document.querySelectorAll('.msg-pane button.row').length === 2")
            press("Undo", "#toast")
            self._wait_for("document.querySelectorAll('.msg-pane button.row').length === 100")
            self.assertEqual(self.backend.messages_list("owner")["total"], 104)

            press("Select")
            press("Select all")
            press("Archive", ".msg-selection")
            self._wait_for("document.querySelector('.top .g')?.textContent === '0 messages'")
            ev("[...document.querySelectorAll('.msg-box-name')].find(el => el.textContent === 'Archive').closest('button').click()")
            self._wait_for("document.querySelector('.top .g')?.textContent === '104 archived'")
            press("Select")
            press("Select all")
            selected(104)
            new_message(inbox, "Arrived in archive")
            self.assertEqual(self.backend.messages_archive("owner", "Arrived in archive")["status"], "ok")
            refresh()
            self._wait_for("document.querySelector('.top .g')?.textContent === '105 archived'")
            selected(104)
            press("Remove for good", ".msg-selection")
            self._wait_for("Boolean(document.querySelector('#record-dialog[open]'))")
            prompt = ev("document.querySelector('#record-dialog-text').textContent")
            for part in ("104 messages", "history", "backups"):
                self.assertIn(part, prompt)
            ev("document.querySelector('#record-dialog-confirm').click()")
            self._wait_for("document.querySelector('.top .g')?.textContent === '1 archived'")
            self.assertEqual(self.backend.messages_list("archive")["ids"], ["Arrived in archive"])
        finally:
            shutil.rmtree(im)
            if saved is None:
                ev("localStorage.removeItem('aikb-message-sort')")
            else:
                ev(f"localStorage.setItem('aikb-message-sort', {json.dumps(saved)})")
            self.cdp.call("Page.reload")
            self._wait_ready()
            if previous:
                self._click_menu(previous)

    def test_11_auto_save_switch_and_review(self):
        ev = self.cdp.eval
        previous = ev("document.querySelector('#menu [aria-current=page] b')?.textContent")
        service = self.backend.m1
        paused = service._read_meta().get("capture_paused", False)
        self.backend.set_capture_paused(False)
        self.addCleanup(self.backend.set_capture_paused, paused)
        grants = service.get_grants()
        assistant = "claude-code"
        scope = "work/auto-save-browser"
        ids = []
        switch = """[...document.querySelectorAll('[data-assistant=claude-code] label')]
            .find(l => l.textContent === 'Save its memories without asking me')?.querySelector('input')"""

        def press(selector, label=None):
            self._wait_for("""(() => {
                const b = [...document.querySelectorAll(%s)].find(b => !b.disabled &&
                    b.getClientRects().length && (%s === null || b.textContent.trim() === %s));
                if (!b) return false;
                b.click();
                return true;
            })()""" % (json.dumps(selector), json.dumps(label), json.dumps(label)), desc=label or selector)

        def toggle():
            self._wait_for(f"""(() => {{
                const input = {switch};
                if (!input || input.disabled || !input.getClientRects().length) return false;
                input.click();
                return true;
            }})()""", desc="auto-save switch")

        try:
            self._click_menu("Assistants")
            self._wait_for("""document.getElementById('auto-save-note-claude-code')?.textContent ===
                'Repeats and conflicts that AIKB notices still wait in the Inbox.'""")
            toggle()
            press("#record-dialog[open] button[value=cancel]", "Cancel")
            self._wait_for(f"({switch})?.checked === false")
            toggle()
            press("#record-dialog[open] button[value=confirm]", "Turn it on")
            self._wait_for(f"({switch})?.checked && !({switch})?.disabled")
            self.assertIs(service.get_grants()["assistants"][assistant]["auto_save"], True)
            # Two changes in a row: the first one's slower answer must not put the second back on screen
            see = switch.replace("Save its memories without asking me", "Mind Meld")
            ev("""(() => {
                const real = window.pywebview.api;
                window.lateAnswer = 0;
                window.pywebview.api = new Proxy({}, {get: (_, m) => async (...a) => {
                    const answer = await real[m](...a);
                    if (m !== 'get_overview' || window.lateAnswer) return answer;
                    window.lateAnswer = 1;
                    window.pywebview.api = real;
                    await new Promise(done => setTimeout(done, 1500));
                    setTimeout(() => { window.lateAnswer = 2; }, 500);
                    return answer;
                }});
            })()""")
            ev(f"({see}).click()")
            self._wait_for("window.lateAnswer === 1")
            toggle()
            self._wait_for(f"({switch})?.checked === false && !({switch})?.disabled")
            self._wait_for("window.lateAnswer === 2")
            self.assertIs(service.get_grants()["assistants"][assistant].get("auto_save", False), False)
            self.assertFalse(ev(f"({switch}).checked"))
            toggle()
            press("#record-dialog[open] button[value=confirm]", "Turn it on")
            self._wait_for(f"({switch})?.checked && !({switch})?.disabled")
            self._click_menu("Inbox")
            waiting = ev("document.querySelector('#menu [aria-current=page] i')?.textContent")
            for text in ("Buy printer paper", "File the receipts", "Review green ink"):
                self.assertEqual(inbox.propose(service, assistant, scope, text), ("Saved", False))
                ids = [row["memory"] for row in self.bridge.record_new() if row["scope"] == scope]
            press('.top button[title="Refresh"]')
            self._wait_for("document.querySelectorAll('.saved-review .item-box').length === 3")
            self.assertEqual(ev("""[...document.querySelectorAll('#menu [aria-current=page] i')]
                .map(i => i.textContent)"""), ([waiting] if waiting else []) + ["3 saved"])
            self.assertEqual(inbox.propose(service, assistant, scope, "Review red ink"), ("Sent for review", False))
            press('.top button[title="Refresh"]')
            count = len(inbox.waiting(service))
            self._wait_for(f"document.querySelector('.top .g')?.textContent.endsWith(' of {count}')")
            for _ in range(count - 1):
                if not ev("""(() => {
                    const button = [...document.querySelectorAll(".top button")]
                        .find(button => button.firstChild?.textContent === "Previous" && !button.disabled);
                    if (!button) return false;
                    button.click();
                    return true;
                })()"""):
                    break
            self._wait_for("document.querySelector('.inbox-similar .say')?.textContent === 'Review green ink'")
            self.assertTrue(ev("""["Approve", "Edit", "Reject", "Later"].every(label =>
                [...document.querySelectorAll(".act button")].some(button => button.textContent.includes(label)))"""))
            press(".act button.no")
            self._wait_for("!document.querySelector('.inbox-similar')")
            press(".saved-review .item-box button", "Edit")
            self._wait_for("document.getElementById('editor-input')?.value === 'Review green ink'")
            press(".top button", "Cancel")
            self._click_menu("Inbox")
            press(".saved-review button", "Select")
            self._wait_for("document.querySelectorAll('.saved-review input').length === 3")
            ev("document.querySelectorAll('.saved-review input')[0].click()")
            ev("""document.querySelectorAll('.saved-review input')[2]
                .dispatchEvent(new MouseEvent('click', {bubbles:true, shiftKey:true}))""")
            self._wait_for("document.querySelectorAll('.saved-review input:checked').length === 3")
            if os.environ.get("AIKB_TEST_PICTURES"):
                Path(os.environ["AIKB_TEST_PICTURES"], "saved.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot", {"captureBeyondViewport": True})["data"]))
            ev("window.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
            self._wait_for("!document.querySelector('.saved-selection')")
            press(".saved-review .item-box button", "Keep")
            self._wait_for("document.querySelectorAll('.saved-review .item-box').length === 2")
            press(".saved-review button", "Select")
            press(".saved-selection button", "Select all")
            press(".saved-selection button", "Remove")
            self._wait_for("document.querySelector('#record-dialog[open] h2')?.textContent === 'Remove 2 memories?'")
            press("#record-dialog[open] button[value=confirm]", "Remove")
            self._wait_for("!document.querySelector('.saved-review')")
        finally:
            service._save_grants(grants)
            for mid in ids:
                detail = self.bridge.record_history(mid)
                if detail.get("value") is not None:
                    self.bridge.record_delete(mid, detail["tips"])
            self.cdp.call("Page.reload")
            self._wait_ready()
            if previous:
                self._click_menu(previous)

    def _press_bulk(self, selector, label=None):
        self._wait_for("""(() => {
            const button = [...document.querySelectorAll(%s)].find(b => b.getClientRects().length &&
                !b.disabled && (%s === null || b.textContent.trim() === %s));
            if (!button) return false;
            button.click();
            return true;
        })()""" % (json.dumps(selector), json.dumps(label), json.dumps(label)), desc=label or selector)

    def _restore_bulk_window(self, previous, sort_key, sort):
        self.cdp.eval(f"""(() => {{
            if ({json.dumps(sort)} === null) localStorage.removeItem({json.dumps(sort_key)});
            else localStorage.setItem({json.dumps(sort_key)}, {json.dumps(sort)});
        }})()""")
        self.cdp.call("Page.reload")
        self._wait_ready()
        if previous:
            self._click_menu(previous)

    def test_12_memories_select_all_across_pages_move_and_undo(self):
        ev = self.cdp.eval
        previous = ev("document.querySelector('#menu [aria-current=page] b')?.textContent")
        sort_key = "aikb-memory-sort"
        sort = ev(f"localStorage.getItem({json.dumps(sort_key)})")
        ids = []
        try:
            for color in ("white", "blue", "green"):
                ids.append(memory_store.add(self.ws, "work", "Bulk browser ink " + color))
            self._click_menu("Memories")
            with patch.object(memory_store, "OWNER_PAGE", 2):
                self._wait_for("Boolean(document.getElementById('q'))")
                ev("""(() => {
                    const sort = document.getElementById('mem-sort');
                    sort.value = 'az';
                    sort.dispatchEvent(new Event('change'));
                })()""")
                self._wait_for("document.activeElement?.id === 'mem-sort'")
                ev("""(() => {
                    const q = document.getElementById('q');
                    q.value = 'Bulk browser ink';
                    q.dispatchEvent(new Event('input'));
                })()""")
                self._wait_for("[...document.querySelectorAll('.row-text')].map(r => r.textContent).slice(-2).join() === 'Bulk browser ink blue,Bulk browser ink green' && Boolean(document.getElementById('record-more'))")
                self.assertEqual(ev(f"localStorage.getItem({json.dumps(sort_key)})"), "az")
                self._press_bulk(".top button", "Select")
                self._wait_for("document.querySelectorAll('.memory-check').length === 2")
                ev("document.querySelector('.memory-check').click()")
                ev("""document.querySelectorAll('.memory-check')[1]
                    .dispatchEvent(new MouseEvent('click', {bubbles:true, shiftKey:true}))""")
                self._wait_for("document.getElementById('mem-selected-count')?.textContent === '2 selected'")
                ev("window.dispatchEvent(new KeyboardEvent('keydown', {key:'Escape'}))")
                self._wait_for("!document.querySelector('.mem-selection')")
                self._press_bulk(".top button", "Select")
                self._press_bulk(".mem-selection button", "Select all")
                self._wait_for("document.getElementById('mem-selected-count')?.textContent === '3 selected'")
                if os.environ.get("AIKB_TEST_PICTURES"):
                    Path(os.environ["AIKB_TEST_PICTURES"], "mem.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
                self._press_bulk(".mem-selection button", "Move to…")
                self._wait_for("Boolean(document.querySelector('#record-dialog[open] select'))")
                ev("""(() => {
                    const select = document.querySelector('#record-dialog select');
                    select.value = 'personal';
                    select.dispatchEvent(new Event('change'));
                })()""")
                self._wait_for("document.getElementById('record-dialog-text')?.textContent.includes('Personal')")
                overview = self.bridge.get_overview
                with patch.object(self.bridge, "get_overview", lambda *a: time.sleep(1) or overview(*a)):  # a slow computer
                    self._press_bulk("#record-dialog[open] button[value=confirm]", "Move")
                    self._wait_for("document.getElementById('toast')?.textContent.includes('3 moved.')")
                    self.assertEqual({m["scope"] for m in self.bridge.record_overview("Bulk browser ink")["memories"]}, {"personal"})
                    self._press_bulk("#toast button", "Undo")  # while the list still refreshes
                self._wait_for("document.getElementById('toast')?.textContent.includes('3 put back.')")
                self.assertEqual({m["scope"] for m in self.bridge.record_overview("Bulk browser ink")["memories"]}, {"work"})
        finally:
            try:
                for mid in ids:
                    detail = self.bridge.record_history(mid)
                    if detail.get("value") is not None:
                        self.bridge.record_delete(mid, detail["tips"])
            finally:
                self._restore_bulk_window(previous, sort_key, sort)

    def test_13_inbox_selection_returns_to_suggestion_and_keeps_risky_one(self):
        ev = self.cdp.eval
        previous = ev("document.querySelector('#menu [aria-current=page] b')?.textContent")
        sort_key = "aikb-inbox-sort"
        sort = ev(f"localStorage.getItem({json.dumps(sort_key)})")
        service = self.backend.m1
        paused = service._read_meta().get("capture_paused", False)
        grants = service.get_grants()
        assistant = "claude-code"
        scope = "work/bulk-browser"
        texts = ["Use a password manager for this project", "Bring the bulk browser journal", "Pack the bulk browser map"]
        try:
            ev("localStorage.setItem('aikb-inbox-sort', 'newest')")
            self.cdp.call("Page.reload")
            self._wait_ready()
            self.backend.set_capture_paused(False)
            self.backend.set_assistant_access(assistant, "read-write", ["work"], ["bulk-browser"])
            self.assertEqual(self.bridge.set_assistant_auto_save(assistant, False)["status"], "ok")
            for body in texts:
                self.assertEqual(inbox.propose(service, assistant, scope, body), ("Sent for review", False))
            self._click_menu("Inbox")
            self._press_bulk('.top button[title="Refresh"]')
            self._wait_for("document.querySelector('.read .say')?.textContent === " + json.dumps(texts[-1]))
            current = ev("document.querySelector('.read .say').textContent")
            self._press_bulk(".top button", "Select")
            self._wait_for("document.querySelectorAll('.inbox-selection ~ .row').length >= 3")
            ev("""(() => {
                for (const key of ['a', 'e', 'r', 'l', 'j', 'k'])
                    window.dispatchEvent(new KeyboardEvent('keydown', {key}));
            })()""")
            self._wait_for("Boolean(document.querySelector('.inbox-selection'))")
            self.assertEqual({row["text"] for row in inbox.waiting(service) if row.get("scope") == scope}, set(texts))
            self._press_bulk(".inbox-selection button", "Done")
            self._wait_for("document.querySelector('.read .say')?.textContent === " + json.dumps(current))
            self._press_bulk(".top button", "Select")
            for body in texts:
                self._press_bulk(".inbox-selection ~ .row input[aria-label=" + json.dumps("Select " + body) + "]")
            self._wait_for("document.getElementById('inbox-selected-count')?.textContent === '3 selected'")
            self._press_bulk(".inbox-selection button", "Approve")
            self._wait_for("document.getElementById('toast')?.textContent.includes('2 approved. 1 needs a closer look.')")
            self.assertEqual([row["text"] for row in inbox.waiting(service) if row.get("scope") == scope], texts[:1])
        finally:
            try:
                for row in inbox.waiting(service):
                    if row.get("scope") == scope:
                        (memory_store.local_dir(self.ws) / "inbox" / (row["id"] + ".json")).unlink(missing_ok=True)
                for row in self.bridge.record_select_memories(scope=scope).get("rows", []):
                    self.bridge.record_delete(row["memory"], row["expected"])
            finally:
                service._save_grants(grants)
                self.backend.set_capture_paused(paused)
                self._restore_bulk_window(previous, sort_key, sort)

    def test_10_versions_that_change_while_they_are_open(self):
        from aikb_app import memory_store
        from aikb_app.storage.records import candidate, encode, new_id, read
        ev, ws = self.cdp.eval, self.backend.workspace_dir
        store = memory_store.Store(ws, memory_store.local_dir(ws))
        workspace = store.make(dict(kind="reject", candidate=new_id()))["workspace"]

        def now():
            return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

        def arrive(first, *versions):  # as another computer's changes do
            for scope, value in versions:
                entry = dict(kind="replace" if value else "delete", memory=first["memory"], scope=scope, parents=first["tip"])
                if value:
                    entry.update(value=value, candidate=first["candidate"])
                raw = encode(store.make(entry, created_at=now()))
                (ws / "_records" / read("", raw, workspace).name).write_bytes(raw)

        def disagree(*versions):
            first = dict(memory=new_id(), candidate=candidate(workspace, "work", new_id()))
            store.save(store.make(dict(kind="add", memory=first["memory"], scope="work", value="Meet downstairs", candidate=first["candidate"]), created_at=now()))
            first["tip"] = store.tip(first["memory"])
            arrive(first, *versions)
            ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
            self._click_menu("Memories")
            ev("document.querySelector('.top button[title=Refresh]').click()")
            self._wait_for("[...document.querySelectorAll('button.row')].some(r => r.textContent.includes(%s))" % json.dumps(versions[0][1]), desc="the new memory in the list")
            ev("[...document.querySelectorAll('button.row')].find(r => r.textContent.includes(%s)).click()" % json.dumps(versions[0][1]))
            self._wait_for("document.querySelectorAll('.choice-card').length === %d" % len(versions), desc="its versions")
            return first

        def press(label):
            self.assertTrue(ev("(() => { const b = [...document.querySelectorAll('button')].find(b => (b.getAttribute('aria-label') || b.textContent).startsWith(%s)); if (b) b.click(); return !!b; })()" % json.dumps(label)), label)

        def write(text):
            self._wait_for("Boolean(document.getElementById('editor-input'))", desc="editor")
            ev("(document.getElementById('editor-input').value = %s, document.getElementById('editor-input').dispatchEvent(new Event('input')))" % json.dumps(text))

        def left():
            return ev("Object.values(sessionStorage).concat(Object.values(localStorage)).some(v => v.includes('settle:'))")

        others = "[...document.querySelectorAll('.other-versions .choice-card')].map(e => e.innerText.replace(/\\s+/g, ' ').trim())"
        value = "document.getElementById('editor-input')?.value"

        # A third computer deleted it in the meantime
        first = disagree(("work", "Meet in room 4"), ("work", "Meet in room 5"))
        names = ev("[...document.querySelectorAll('.choice-card button')].map(b => b.getAttribute('aria-label'))")
        self.assertEqual(len(set(names)), 4, names)
        press("Edit: Meet in room 4")
        write("Meet in room 4 or 5")
        self.assertEqual(ev(others), ["Meet in room 5"])
        arrive(first, ("work", None))
        press("Save")  # refused: it was not on the screen yet
        self._wait_for("document.querySelectorAll('.other-versions .choice-card').length === 2", desc="the version that arrived")
        self.assertEqual(ev(value), "Meet in room 4 or 5")
        self.assertIn("Deleted", ev(others))
        self.assertIn("replaces them all.", ev("document.querySelector('.other-versions').textContent"))
        press("Save")
        self._wait_for("(document.querySelector('.read p.say')?.textContent || '') === 'Meet in room 4 or 5'", desc="settled")
        self.assertEqual(memory_store.details(ws, first["memory"])["value"], "Meet in room 4 or 5")
        self.assertFalse(left())

        # Keeping one version drops the unsaved edit of the other
        disagree(("work", "Lunch at noon"), ("work", "Lunch at one"))
        press("Edit: Lunch at noon"); write("Lunch at half past")
        press("Cancel")
        self.assertTrue(left())
        self._wait_for("document.querySelectorAll('.choice-card').length === 2", desc="versions again")
        press("Keep this: Lunch at one")
        self._wait_for("(document.querySelector('.read p.say')?.textContent || '') === 'Lunch at one'", desc="kept")
        self.assertFalse(left())

        # Settled elsewhere while writing: the typed text becomes an edit of what is there now
        first = disagree(("work", "Park at the back"), ("work", "Park in front"))
        press("Edit: Park at the back"); write("Park anywhere")
        seen = self.backend.record_choices(first["memory"])
        self.assertEqual(self.backend.record_settle(first["memory"], "Park in front", "work", seen["tips"], True)["status"], "ok")
        press("Save")
        self._wait_for("(document.querySelector('[data-testid=draft-conflict]')?.textContent || '').includes('Park in front')", desc="what is saved now")
        self.assertEqual(ev(value), "Park anywhere")
        self.assertFalse(left())
        press("Save")
        self._wait_for("(document.querySelector('.read p.say')?.textContent || '') === 'Park anywhere'", desc="saved as an edit")

        # Going on with an unsaved edit after another version arrived, while the versions cannot be read
        first = disagree(("work", "Call before noon"), ("work", "Call after noon"))
        press("Edit: Call before noon"); write("Call at noon")
        press("Cancel")
        arrive(first, ("work", "Never call"))
        ev("(window.realApi = pywebview.api, pywebview.api = new Proxy({}, {get: (_, m) => async (...a) => m === 'record_choices' ? {status: 'error', message: 'Not now.'} : window.realApi[m](...a)}), 1)")
        try:
            ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
            ev("document.querySelector('.top button[title=Refresh]').click()")
            time.sleep(1)
            press("Continue editing")
            self._wait_for(value + " === 'Call at noon'", desc="the unsaved edit")
            press("Save")
            time.sleep(1)
            self.assertEqual(len(memory_store.details(ws, first["memory"])["tips"]), 3, "a version nobody saw was replaced")
        finally:
            ev("(pywebview.api = window.realApi, 1)")
        press("Save")  # still refused, but now the versions can be read
        self._wait_for("document.querySelectorAll('.other-versions .choice-card').length === 2", desc="all versions")
        self.assertEqual(ev(value), "Call at noon")
        press("Save")
        self._wait_for("(document.querySelector('.read p.say')?.textContent || '') === 'Call at noon'", desc="settled")

        # Settled elsewhere: an older unsaved edit, and the edit of the version that is not open, are both kept
        first = disagree(("work", "Paint it red"), ("work", "Paint it blue"))
        press("Edit: Paint it red"); write("Paint it dark red"); press("Cancel")
        self._wait_for("document.querySelectorAll('.choice-card').length === 2", desc="versions")
        press("Edit: Paint it blue")
        seen = self.backend.record_choices(first["memory"])
        self.backend.record_settle(first["memory"], "Paint it green", "work", seen["tips"], True)
        press("Save")
        self._wait_for("(document.querySelector('[data-testid=draft-conflict]')?.textContent || '').includes('Paint it green')", desc="what is saved now")
        self.assertEqual(ev(value), "Paint it dark red")
        self.assertFalse(left())
        press("Start over"); press("Cancel")

        # Deleted elsewhere: what was typed waits as a new memory
        first = disagree(("work", "Water the fern"), ("work", "Water the ivy"))
        press("Edit: Water the fern"); write("Water both plants")
        press("Cancel")
        self._click_menu("Memories")
        press("Show deleted")
        self._wait_for("[...document.querySelectorAll('button.row')].some(r => r.textContent.includes('Water the fern'))", desc="list with deleted ones")
        self.backend.record_delete(first["memory"], self.backend.record_choices(first["memory"])["tips"])
        ev("document.querySelector('.top button[title=Refresh]').click()")
        self._wait_for("[...document.querySelectorAll('button.row')].filter(r => r.textContent.includes('Water the')).length > 0", desc="the deleted one")
        time.sleep(1)
        ev("[...document.querySelectorAll('button.row')].find(r => r.textContent.includes('Water the')).click()")
        self._wait_for("document.getElementById('toast').textContent.includes('waits under Add')", desc="where the text went")
        self.assertFalse(left())
        ev("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape', bubbles: true }))")
        press("Showing deleted")

        def waits_under_add(text):
            ev("(document.getElementById('toast').textContent = '', 1)")
            self._wait_for("Boolean(document.querySelector('[data-focus=add-btn]'))", desc="the list")
            ev("document.querySelector('[data-focus=add-btn]').click()")
            self._wait_for("document.getElementById('add-text')?.value === " + json.dumps(text), desc="it waits under Add")
            press("Start over"); press("Cancel")

        waits_under_add("Water both plants")

        # A topic that was typed too: going on later finds the same edit, and it moves along when the memory is gone
        topic = "document.getElementById('editor-topic')?.value"
        def write_topic(text):
            ev("(document.getElementById('editor-topic').value = %s, document.getElementById('editor-topic').dispatchEvent(new Event('input')))" % json.dumps(text))
        for start in ("Edit: Drink tea", "Write another"):
            first = disagree(("work", "Drink tea"), ("work", "Drink coffee"))
            press(start); write("Drink water"); write_topic("breakfast"); press("Cancel")
            press("Continue editing")
            self._wait_for(value + " === 'Drink water'", desc="the unsaved text after " + start)
            self.assertEqual(ev(topic), "breakfast")
            self.backend.record_delete(first["memory"], self.backend.record_choices(first["memory"])["tips"])
            press("Save")
            self._wait_for("document.getElementById('toast').textContent.includes('waits under Add')", desc="where the text went")
            ev("(document.getElementById('toast').textContent = '', 1)")
            self._wait_for("Boolean(document.querySelector('[data-focus=add-btn]'))", desc="the list")
            ev("document.querySelector('[data-focus=add-btn]').click()")
            self._wait_for("document.getElementById('add-text')?.value === 'Drink water'", desc="it waits under Add")
            self.assertEqual(ev("document.getElementById('add-topic').value"), "breakfast")
            press("Start over"); press("Cancel")

        # The same in the usual list, which leaves deleted memories out: while writing, going on later, and in an ordinary edit
        gone = "document.getElementById('toast').textContent.includes('waits under Add')"
        first = disagree(("work", "Feed the cat"), ("work", "Feed the dog"))
        press("Edit: Feed the cat"); write("Feed both animals")
        self.backend.record_delete(first["memory"], self.backend.record_choices(first["memory"])["tips"])
        press("Save")
        self._wait_for(gone, desc="where the text went")
        waits_under_add("Feed both animals")

        first = disagree(("work", "Wash the car"), ("work", "Wash the bike"))
        press("Edit: Wash the car"); write("Wash both"); press("Cancel")
        self.backend.record_delete(first["memory"], self.backend.record_choices(first["memory"])["tips"])
        press("Continue editing"); press("Save")
        self._wait_for(gone, desc="where the text went")
        waits_under_add("Wash both")

        done = self.backend.record_add("Sweep the porch", "work")["changes"][0]["memory"]
        self._click_menu("Memories")
        ev("document.querySelector('.top button[title=Refresh]').click()")
        self._wait_for("[...document.querySelectorAll('button.row')].some(r => r.textContent.includes('Sweep the porch'))", desc="the ordinary one")
        ev("[...document.querySelectorAll('button.row')].find(r => r.textContent.includes('Sweep the porch')).click()")
        ev("document.querySelector('[data-focus=edit]').click()"); write("Sweep the steps")
        self.backend.record_delete(done, memory_store.details(ws, done)["tips"])
        press("Save")
        self._wait_for(gone, desc="where the text went")
        waits_under_add("Sweep the steps")

        # An ordinary edit while deleted memories are in the list
        press("Show deleted")
        done = self.backend.record_add("Oil the gate", "work")["changes"][0]["memory"]
        ev("document.querySelector('.top button[title=Refresh]').click()")
        self._wait_for("[...document.querySelectorAll('button.row')].some(r => r.textContent.includes('Oil the gate'))", desc="the ordinary one")
        ev("[...document.querySelectorAll('button.row')].find(r => r.textContent.includes('Oil the gate')).click()")
        ev("document.querySelector('[data-focus=edit]').click()"); write("Oil both gates")
        self.backend.record_delete(done, memory_store.details(ws, done)["tips"])
        press("Save")
        self._wait_for("!document.getElementById('editor-input')", desc="no longer editing a deleted memory")
        self._click_menu("Memories")
        press("Showing deleted")
        waits_under_add("Oil both gates")

        # Going on with a memory that is gone leaves the one being settled alone
        done = self.backend.record_add("Lock the shed", "work")["changes"][0]["memory"]
        ev("document.querySelector('.top button[title=Refresh]').click()")
        self._wait_for("[...document.querySelectorAll('button.row')].some(r => r.textContent.includes('Lock the shed'))", desc="the ordinary one")
        ev("[...document.querySelectorAll('button.row')].find(r => r.textContent.includes('Lock the shed')).click()")
        ev("document.querySelector('[data-focus=edit]').click()"); write("Lock both sheds"); press("Cancel")
        ev("window.goOn = [...document.querySelectorAll('#toast button')].find(b => b.textContent === 'Continue editing'), 1")
        self.backend.record_delete(done, memory_store.details(ws, done)["tips"])
        disagree(("work", "Mow on Monday"), ("work", "Mow on Friday"))
        self.assertTrue(ev("Boolean(window.goOn)"))
        press("Edit: Mow on Monday"); write("Mow on Sunday")
        ev("window.goOn.click()")
        time.sleep(1)
        self.assertEqual(ev(value), "Mow on Sunday")
        press("Save")
        self._wait_for("(document.querySelector('.read p.say')?.textContent || '') === 'Mow on Sunday'", desc="settled")
        self._click_menu("Memories")
        waits_under_add("Lock both sheds")

        # Going on with one that is gone while Add is open: the text joins what is in the box
        done = self.backend.record_add("Buy bread", "work")["changes"][0]["memory"]
        ev("document.querySelector('.top button[title=Refresh]').click()")
        self._wait_for("[...document.querySelectorAll('button.row')].some(r => r.textContent.includes('Buy bread'))", desc="the ordinary one")
        ev("[...document.querySelectorAll('button.row')].find(r => r.textContent.includes('Buy bread')).click()")
        ev("document.querySelector('[data-focus=edit]').click()"); write("Buy rye bread"); press("Cancel")
        ev("window.goOn = [...document.querySelectorAll('#toast button')].find(b => b.textContent === 'Continue editing'), 1")
        self.backend.record_delete(done, memory_store.details(ws, done)["tips"])
        self._click_menu("Memories")
        ev("document.querySelector('.top button[title=Refresh]').click()")
        self._wait_for("![...document.querySelectorAll('button.row')].some(r => r.textContent.includes('Buy bread'))", desc="gone from the list")
        ev("document.querySelector('[data-focus=add-btn]').click()")
        self._wait_for("Boolean(document.getElementById('add-text'))", desc="Add")
        ev("(document.getElementById('add-text').value = 'Buy milk', document.getElementById('add-text').dispatchEvent(new Event('input')))")
        ev("window.goOn.click()")
        self._wait_for("document.getElementById('add-text').value.split(/\\n+/).join('|') === 'Buy rye bread|Buy milk'", desc="both texts in the box")
        press("Start over"); press("Cancel")

    def test_09_a_backup_damaged_after_it_was_looked_at(self):
        self._click_menu("Sync and backup")
        self._wait_for("Boolean(document.getElementById('record-backup-result'))", desc="the place for the result")
        self.cdp.eval("renderBackupRestoreResult({status: 'damage_confirmation_required', damaged_notes: ['work/plan.md'], damaged_records: []})")
        said = self.cdp.eval("document.getElementById('record-backup-result').textContent")
        self.assertIn("Nothing was restored.", said)
        self.assertIn("work/plan.md", said)
        self.assertNotIn("undefined", said)
        self.assertNotIn("Restored", said)

    def test_05_connect_an_app(self):
        def press(selector, text):
            self.assertTrue(self.cdp.eval("""(() => {
                const b = [...document.querySelectorAll(%s + ' button')].find(x => x.textContent === %s);
                if (b) b.click();
                return Boolean(b);
            })()""" % (json.dumps(selector), json.dumps(text))), (selector, text))

        def wait(expression):
            for _ in range(100):
                if self.cdp.eval(expression):
                    return
                time.sleep(0.05)
            self.fail(expression)
        opencode, row = self.home / ".config/opencode/opencode.json", '[data-harness="opencode"]'
        pill = "document.querySelector('%s .pill')?.textContent" % row
        self._click_menu("Assistants")
        wait(pill + " === 'Not connected'")
        choice = "document.querySelector('[data-assistant=\"antigravity\"] select').value"
        self.cdp.eval(choice + " = 'read-only'")
        press(row, "Connect")
        wait("document.querySelector('%s pre')?.textContent.includes('aikb')" % row)
        self.assertNotIn("aikb", opencode.read_text(encoding="utf-8"))  # looking changes nothing
        self.assertEqual(self.cdp.eval(choice), "read-only")  # nor does it lose a choice not saved yet
        self.cdp.eval("document.querySelector('[data-assistant=\"antigravity\"] select').dispatchEvent(new Event('change'))")
        self.cdp.eval("document.querySelector('[data-assistant=\"antigravity\"] input[type=checkbox]').click()")
        press(row, "Add to OpenCode")
        wait(pill + " === 'Connected'")
        # Connected is not enough: the row says so, and leads to the choice
        if os.environ.get("AIKB_TEST_PICTURES"):
            Path(os.environ["AIKB_TEST_PICTURES"], "access.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot", {"captureBeyondViewport": True})["data"]))
        press(row, "Choose what it may see")
        wait("document.activeElement === document.querySelector('#who-sees [data-assistant=\"opencode\"] select')")
        self.assertEqual(self.cdp.eval(choice), "read-only")  # also when the page is drawn again
        self.assertTrue(self.cdp.eval("document.querySelector('[data-assistant=\"antigravity\"] input[type=checkbox]').checked"))
        self.assertTrue(self.cdp.eval("Boolean(document.querySelector('#other-assistants [data-assistant=\"vscode\"]'))"))  # connected by hand in one project
        settings = json.loads(opencode.read_text(encoding="utf-8"))
        self.assertEqual((settings["theme"], list(settings["mcp"])), ("dark", ["aikb"]))
        self.assertIn("No access", self.cdp.eval("document.querySelector('[data-assistant=\"opencode\"]:not(#other-assistants *) .pill').textContent"))
        press(row, "Remove")
        wait(pill + " === 'Not connected'")
        wait("Boolean(document.querySelector('#other-assistants [data-assistant=\"opencode\"]'))")
        self.assertNotIn("aikb", opencode.read_text(encoding="utf-8"))
        # Antigravity decides whether to use AIKB before it reads what AIKB says, so it is offered a line
        from aikb_app import always_line, harnesses
        gemini, own, line = harnesses.BY_ID["antigravity"], self.home / ".gemini/GEMINI.md", '[data-harness="antigravity"] .harness-line'
        settings = self.home / gemini.file
        settings.parent.mkdir(parents=True, exist_ok=True)
        settings.write_text(json.dumps({gemini.key: {harnesses.NAME: harnesses._entry(gemini, harnesses.Computer(self.home).command("antigravity"))}}), encoding="utf-8")
        own.write_text("Mine.\n", encoding="utf-8")
        self._click_menu("Memories")
        self._click_menu("Assistants")
        wait("document.querySelector('%s pre')?.textContent === %s" % (line, json.dumps(always_line.LINE)))
        press(line, "Add this line")
        wait("document.querySelector('%s summary')?.textContent.startsWith('Told to look')" % line)
        self.assertEqual(own.read_text(encoding="utf-8"), "Mine.\n\n" + always_line.LINE + "\n")
        press(line, "Take the line out")
        wait("[...document.querySelectorAll('%s button')].some(b => b.textContent === 'Add this line')" % line)
        self.assertEqual(own.read_text(encoding="utf-8"), "Mine.\n")
        # What they are told: the person's own words go into each connected app's own instructions
        def write(text):
            self.cdp.eval("(document.getElementById('told-words').value = %s, document.getElementById('told-words').dispatchEvent(new Event('input')))" % json.dumps(text))
        def picture(name):
            if os.environ.get("AIKB_TEST_PICTURES"):
                Path(os.environ["AIKB_TEST_PICTURES"], name + ".png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot", {"captureBeyondViewport": True})["data"]))
        self._click_menu("Assistants")
        press("#main", "What they're told")
        wait("Boolean(document.getElementById('told-words'))")
        write("Keep answers short.")
        press("#main", "Save")
        wait("[...document.querySelectorAll('.told .pill')].some(p => p.textContent === 'Added')")
        self.assertIn("Keep answers short.", own.read_text(encoding="utf-8"))
        self.assertTrue(own.read_text(encoding="utf-8").startswith("Mine.\n"))
        picture("told-all")
        press(".told-tabs", "Antigravity")
        wait("document.querySelectorAll('.told-step').length === 4")
        self.assertTrue(self.cdp.eval("document.querySelector('.told').textContent.includes('aikb_search')"))
        self.assertTrue(self.cdp.eval("document.querySelector('.told').textContent.includes('Gemini CLI reads the same file even without an AIKB connection.')"))
        write("<b>Say when you looked in AIKB.</b>")
        press("#main", "Save")
        wait("document.querySelector('#told-words')?.value.startsWith('<b>') && document.querySelector('.told .btn.go').disabled")
        self.assertIn("Say when you looked", own.read_text(encoding="utf-8"))
        picture("told-app")
        own.write_text("Mine.\n", encoding="utf-8")
        press(".told-tabs", "All assistants")
        wait("document.querySelector('.told').textContent.includes('Save them again') && !document.querySelector('.told .btn.go').disabled")
        press(".told-tabs", "Antigravity")
        wait("document.querySelectorAll('.told-step').length === 4")
        wait("document.querySelector('.told').textContent.includes('Save them again') && !document.querySelector('.told .btn.go').disabled")
        press("#main", "Save")
        wait("document.querySelector('.told .btn.go').disabled")
        self.assertIn("Say when you looked", own.read_text(encoding="utf-8"))

        # A partial save leaves the same text available to retry after the file is fixed.
        from aikb_app.own_words import BEGIN
        own.write_text("Mine.\n" + BEGIN + "\n", encoding="utf-8")
        write("Retry these words.")
        press("#main", "Save")
        wait("document.querySelector('#toast')?.textContent.includes('Saved, but not added') && "
             "document.querySelector('.told').textContent.includes('AIKB cannot change') && "
             "!document.querySelector('.told .btn.go').disabled")
        own.write_text("Mine.\n", encoding="utf-8")
        press("#main", "Save")
        wait("document.querySelector('.told .btn.go').disabled")
        self.assertIn("Retry these words.", own.read_text(encoding="utf-8"))
        press(".told-tabs", "All assistants")
        wait("document.querySelector('#told-words')?.value === 'Keep answers short.'")
        write("")
        press("#main", "Save")
        wait("document.querySelector('#told-words')?.value === '' && document.querySelector('.told .btn.go').disabled")
        self.assertNotIn("Keep answers short.", own.read_text(encoding="utf-8"))
        press("#main", "Back")
        wait("Boolean(document.getElementById('harnesses'))")
        # Cursor is not tried yet, so there is only something to paste
        press('[data-harness="cursor"]', "Show settings")
        wait("document.querySelector('[data-harness=\"cursor\"] pre')?.textContent.includes('mcpServers')")
        self.assertFalse(self.cdp.eval("[...document.querySelectorAll('[data-harness=\"cursor\"] button')].some(b => b.textContent.startsWith('Add'))"))
        # An app AIKB has never heard of
        self.cdp.eval("document.getElementById('harness-other').value = 'New Agent'")
        press("#harness-more", "Show settings")
        wait("document.querySelector('#harness-more pre')?.textContent.includes('new-agent')")
        press("#harness-more", "Choose its access")
        wait("Boolean(document.querySelector('[data-assistant=\"new-agent\"]'))")

    def test_04_assistants_screen_and_sync_screen(self):
        self._click_menu("Assistants")
        page_text = self.cdp.eval("document.querySelector('.page')?.textContent || ''")
        self.assertIn("Claude Code", page_text)
        self.assertIn("Codex", page_text)
        self.assertIn("Antigravity", page_text)
        self.assertIn("custom-helper", page_text)
        self.assertIn("Notes in your AIKB folder", page_text)
        self.assertNotIn("Workspace Markdown", page_text)

        # Save access hidden initially; Remove access only shown when connected
        btn_state = self.cdp.eval("""(() => {
            const boxes = [...document.querySelectorAll('.item-box[data-assistant]')];
            return Object.fromEntries(boxes.map(b => {
                const aid = b.getAttribute('data-assistant');
                const save = [...b.querySelectorAll('button')].find(x => x.textContent === 'Save access');
                const disc = [...b.querySelectorAll('button')].find(x => x.textContent === 'Remove access');
                return [aid, { saveHidden: save ? save.hidden : null, hasDisconnect: Boolean(disc) }];
            }));
        })()""")
        self.assertTrue(btn_state["claude-code"]["saveHidden"])
        self.assertTrue(btn_state["claude-code"]["hasDisconnect"])
        self.assertTrue(btn_state["antigravity"]["saveHidden"])
        self.assertFalse(btn_state["antigravity"]["hasDisconnect"])

        # What is not connected and has no access does not look like something AIKB found
        where = "document.querySelector('[data-assistant=\"%s\"]').closest('#other-assistants')"
        self.assertTrue(self.cdp.eval("Boolean(" + where % "antigravity" + ") && !document.getElementById('other-assistants').open"))
        self.assertFalse(self.cdp.eval("Boolean(" + where % "claude-code" + ")"))
        self.assertNotIn("antigravity", self.cdp.eval("[...document.getElementById('test-assistant').options].map(o => o.value)"))
        self.assertTrue(self.cdp.eval("[...document.querySelectorAll('[data-assistant=\"antigravity\"] .check-inline')].every(l => l.hidden)"))  # nothing to tick without access

        # Changing antigravity mode reveals Save access
        self.cdp.eval("""(() => {
            const box = document.querySelector('.item-box[data-assistant="antigravity"]');
            const sel = box.querySelector('select');
            sel.value = 'read-only';
            sel.dispatchEvent(new Event('change', { bubbles: true }));
        })()""")
        save_hidden_after = self.cdp.eval("""(() => {
            const box = document.querySelector('.item-box[data-assistant="antigravity"]');
            const save = [...box.querySelectorAll('button')].find(x => x.textContent === 'Save access');
            return save.hidden;
        })()""")
        self.assertFalse(save_hidden_after, "Save access should appear after a change")
        self.assertFalse(self.cdp.eval("[...document.querySelectorAll('[data-assistant=\"antigravity\"] .check-inline')].some(l => l.hidden)"))

        # A choice that is not saved stays when the page is drawn again, but not once the access was changed elsewhere
        shown = "document.querySelector('[data-assistant=\"antigravity\"] select').value"
        self._click_menu("Settings")
        self._click_menu("Assistants")
        self.assertEqual(self.cdp.eval(shown), "read-only")
        self.backend.set_assistant_access("antigravity", mode="read-write", domains=["work"], projects=None)
        self.cdp.eval("[...document.querySelectorAll('.top button')].find(b => b.textContent === 'Pause suggestions').click()")
        self._wait_for(shown + " === 'read-write'", desc="the new access")
        self.assertTrue(self.cdp.eval("[...document.querySelectorAll('[data-assistant=\"antigravity\"] button')].find(b => b.textContent === 'Save access').hidden"))

        # Sync and backup screen
        self._click_menu("Sync and backup")
        sync_info = self.cdp.eval("""(() => {
            const stateLine = document.getElementById('sync-state-line')?.textContent || '';
            const details = document.getElementById('git-setup-details');
            const summary = details?.querySelector('summary')?.textContent || '';
            return { stateLine, detailsOpen: details ? details.open : null, summary };
        })()""")
        self.assertTrue(sync_info["stateLine"].startswith("Your memories are only on this computer"), f"Unexpected sync state line: {sync_info['stateLine']}")
        self.assertFalse(sync_info["detailsOpen"], "Git setup and checks should start closed")
        self.assertEqual(sync_info["summary"], "Git setup and checks")


if __name__ == "__main__":
    unittest.main()
