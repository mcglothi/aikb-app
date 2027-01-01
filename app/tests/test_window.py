"""Tests for the format-3 focus window (window.html, window.css, look.css, window.js)."""
from __future__ import annotations

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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

    def test_folded_note_pages_keep_folder_totals_and_skip_note_text(self):
        from aikb_app import note_list

        for name, count in (("personal", 105), ("work", 2)):
            folder = self.ws / name
            folder.mkdir(exist_ok=True)
            for i in range(count):
                (folder / f"{i:03}.md").write_text(f"# Note {i}\n{name} needle {i}")
        with patch.object(note_list, "_text", wraps=note_list._text) as read:
            folded = self.bridge.note_list(folded={"except": []})
            self.assertEqual(folded["notes"], [])
            self.assertIsNone(folded["next"])
            self.assertEqual({f["name"]: f["count"] for f in folded["folders"]}, {"personal": 105, "work": 2})
            read.assert_not_called()

            page = self.bridge.note_list(folded=["personal"])
            self.assertEqual([row["folder"] for row in page["notes"]], ["work", "work"])
            self.assertEqual(read.call_count, 2)
            self.assertIsNone(page["next"])

        hit = self.bridge.note_list("personal needle 104", folded={"except": []})
        self.assertEqual([row["path"] for row in hit["notes"]], ["personal/104.md"])

    def test_window_preferences_persist_locally_per_workspace(self):
        self.assertEqual(self.bridge.set_window_preference("notes-fold", [True, ["work"]])["status"], "ok")
        self.assertEqual(self.bridge.set_window_preference("hide-hint:note", True)["status"], "ok")
        self.assertEqual(self.bridge.set_window_preference("notes-fold", "bad")["status"], "error")
        reloaded = Aikb2PreviewBackend(self.ws, self.root / "staging", self.root / "state")
        expected = {"notes-fold": [True, ["work"]], "hide-hint:note": True}
        self.assertEqual(reloaded.get_overview()["workspace"]["window_preferences"], expected)
        other = self.root / "other"
        memory_store.create_workspace(other)
        separate = Aikb2PreviewBackend(other, self.root / "staging", self.root / "state")
        self.assertEqual(separate.get_overview()["workspace"]["window_preferences"], {})
        self.assertFalse((self.ws / "window-preferences.json").exists())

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
        cls.demo_updates = window_demo.DemoUpdates()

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
                with one_call:
                    if method == "search_model_status":
                        result = {"status": "unavailable", "message": "Disabled in test."}
                    elif method in cls.demo_updates.methods:
                        result = cls.demo_updates.answer(method)
                    elif method in window_demo.METHODS:
                        result = getattr(bridge, method)(*req["args"])
                    else:
                        result = {"status": "error", "message": "Unavailable."}
                self.send_content(json.dumps(result).encode("utf-8"), "application/json")

        # A browser opens connections ahead of need: with one thread, an idle one would block every answer.
        one_call = threading.Lock()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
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
    def _press_edit(cls):
        """Edit does nothing while the window is still busy with the step before."""
        cls._wait_for("Boolean(document.querySelector('[data-focus=edit]:not(:disabled)'))", desc="Edit to be free")
        cls.cdp.eval("document.querySelector('[data-focus=edit]').click()")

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
        ok = self._wait_for(f"""(() => {{
            const btns = [...document.querySelectorAll('#menu button.mi')];
            const b = btns.find(x => (x.querySelector('b')?.textContent || '').trim() === {json.dumps(label)});
            if (!b) return false;
            b.click();
            return true;
        }})()""", timeout=8.0, desc=f"menu item {label!r}")
        self.assertTrue(ok)
        self._wait_for(
            f"(document.querySelector('.top h1')?.textContent || '').trim() === {json.dumps(label)}",
            timeout=8.0,
            desc=f"view heading {label!r}",
        )

    def _window_history_key(self, forward=False):
        self.cdp.eval("""(() => {
            const mac = /Mac/.test(navigator.platform), forward = %s;
            document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {
                key: mac ? (forward ? ']' : '[') : (forward ? 'ArrowRight' : 'ArrowLeft'),
                metaKey: mac, altKey: !mac, bubbles: true, cancelable: true,
            }));
        })()""" % json.dumps(forward))

    def _open_add_labels(self):
        self._click_menu("Memories")
        self._press_bulk('[data-focus="add-btn"]')
        self._press_bulk('[data-focus="compose-labels-toggle"]')

    def _type_window_field(self, selector, value):
        self.cdp.eval("""(() => {
            const field = document.querySelector(%s);
            field.value = %s;
            field.dispatchEvent(new Event('input', {bubbles: true}));
        })()""" % (json.dumps(selector), json.dumps(value)))

    def _clear_proposal(self, text, grants, paused):
        for row in inbox.waiting(self.backend.m1):
            if row.get("text") == text:
                (memory_store.local_dir(self.ws) / "inbox" / (row["id"] + ".json")).unlink(missing_ok=True)
                self.cdp.eval("""(() => {
                    for (const key of Object.keys(sessionStorage).filter(key => key.startsWith('aikb_drafts:'))) {
                        const drafts = JSON.parse(sessionStorage.getItem(key));
                        delete drafts[%s];
                        sessionStorage.setItem(key, JSON.stringify(drafts));
                    }
                })()""" % json.dumps("labels:inbox:" + row["id"]))
        for row in self.bridge.record_overview(text)["memories"]:
            if row["text"] == text:
                self.bridge.record_delete(row["memory"], row["tips"])
        self.backend.m1._save_grants(grants)
        self.backend.set_capture_paused(paused)
        self.cdp.call("Page.reload")
        self._wait_ready()

    def _clear_add_label_fixture(self, texts=()):
        for text in texts:
            for row in self.bridge.record_overview(text)["memories"]:
                if row["text"] == text:
                    self.bridge.record_delete(row["memory"], row["tips"])
        self.cdp.eval("""(() => {
            for (const key of Object.keys(sessionStorage).filter(key => key.startsWith('aikb_drafts:'))) {
                const drafts = JSON.parse(sessionStorage.getItem(key));
                delete drafts.add;
                delete drafts['labels:add'];
                sessionStorage.setItem(key, JSON.stringify(drafts));
            }
        })()""")
        self.cdp.call("Page.reload")
        self._wait_ready()

    def test_rc6_add_pasted_memories_with_two_scopes_and_tags(self):
        texts = ("The amethyst canoe travels upstream.", "The bronze compass points east.")
        try:
            self._open_add_labels()
            self._press_bulk('#compose-labels input[value="work"]')
            self._type_window_field("#compose-labels [list=tag-list]", "Boating")
            self.cdp.eval("document.querySelector('#compose-labels [list=tag-list]').focus()")
            self._key("Enter")
            self._type_window_field("#compose-labels [list=tag-list]", "Outdoors")
            self._press_bulk(".switch button", "Several")
            self._wait_for("document.querySelector('.switch [aria-pressed=true]')?.textContent === 'Several'")
            self.assertEqual(self.cdp.eval("[...document.querySelectorAll('#compose-labels input:checked')].map(i => i.value)"),
                             ["Boating", "personal", "work"])
            self.assertEqual(self.cdp.eval("document.getElementById('add-also').textContent"), "+ Work")
            self.assertIn("can read this once it is saved", self.cdp.eval("document.querySelector('#add-who').textContent"))
            self._type_window_field("#add-text", "\n".join(texts))
            self._press_bulk(".top button.go")
            self._wait_for("!document.querySelector('#add-text')")
            for text in texts:
                row = next(row for row in self.bridge.record_overview(text)["memories"] if row["text"] == text)
                self.assertEqual(row["scopes"], ["personal", "work"])
                self.assertEqual(set(row["tags"]), {"Boating", "Outdoors"})
            self._press_bulk('[data-focus="add-btn"]')
            self.assertEqual(self.cdp.eval("document.querySelector('[data-focus=compose-labels-toggle]').getAttribute('aria-expanded')"), "false")
        finally:
            self._clear_add_label_fixture(texts)

    def test_rc6_inbox_approve_with_two_scopes_and_typed_tag(self):
        service = self.backend.m1
        grants = service.get_grants()
        paused = service._read_meta().get("capture_paused", False)
        text = "The orange field notebook belongs in the porch cabinet."
        ev = self.cdp.eval
        try:
            self.backend.set_capture_paused(False)
            self.backend.set_assistant_access("claude-code", "read-write", ["work"], None)
            self.assertEqual(self.bridge.set_assistant_auto_save("claude-code", False)["status"], "ok")
            self.assertEqual(inbox.propose(service, "claude-code", "work", text), ("Sent for review", False))
            self._click_menu("Inbox")
            self._press_bulk('.top button[title="Refresh"]')
            self._press_bulk(".top button", "Select")
            self._wait_for("""(() => {
                const row = [...document.querySelectorAll('.inbox-selection ~ .row')].find(
                    row => row.querySelector('.row-text').textContent === %s);
                if (!row) return false;
                row.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true}));
                return Boolean(document.querySelector('.row-menu'));
            })()""" % json.dumps(text))
            self.assertFalse(ev("Boolean(document.querySelector('[data-focus=compose-labels-toggle]'))"))
            self._press_bulk(".row-menu button", "Open")
            self._press_bulk('[data-focus="compose-labels-toggle"]')
            self.assertEqual(ev("[...document.querySelectorAll('#compose-labels input:checked')].map(i => i.value)"), ["work"])
            self._press_bulk('#compose-labels input[value="personal"]')
            self._type_window_field("#compose-labels [list=tag-list]", "Fieldwork")
            self._press_bulk(".act button.go")
            self._wait_for("document.querySelector('.read .say')?.textContent !== " + json.dumps(text))
            row = next(row for row in self.bridge.record_overview(text)["memories"] if row["text"] == text)
            self.assertEqual((row["scopes"], row["tags"]), (["personal", "work"], ["Fieldwork"]))
        finally:
            self._clear_proposal(text, grants, paused)

    def test_rc6_choices_of_a_memory_never_written_do_not_come_back(self):
        ev = self.cdp.eval
        try:
            self._open_add_labels()
            self._press_bulk('#compose-labels input[value="work"]')
            self._type_window_field("#compose-labels [list=tag-list]", "Boating")
            self._press_bulk('[data-focus="compose-labels-toggle"]')
            self.assertEqual(ev("document.getElementById('compose-labels-now').textContent"), "Personal + Work · Boating")
            self._press_bulk(".top button", "Cancel")
            self._press_bulk('[data-focus="add-btn"]')
            self._wait_for("Boolean(document.querySelector('#add-text'))")
            self.assertEqual(ev("[...document.querySelectorAll('#compose-labels input:checked')].map(i => i.value)"), ["personal"])
            self.assertEqual(ev("[document.getElementById('compose-labels-now').textContent, document.getElementById('add-also').textContent]"), ["", ""])
        finally:
            self._clear_add_label_fixture()

    def test_rc6_a_removed_scope_is_not_chosen_any_more(self):
        added = self.bridge.scope_add("RC Six Temporary")
        scope = added["scope"]
        ev = self.cdp.eval
        try:
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._open_add_labels()
            self._press_bulk('#compose-labels input[value="%s"]' % scope)
            self._press_bulk('#compose-labels input[value="personal"]')
            self._type_window_field("#add-text", "The jade kettle whistles twice.")
            self.assertEqual(self.bridge.scope_remove(scope)["status"], "ok")
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Memories")
            self._press_bulk('[data-focus="add-btn"]')
            self._wait_for("Boolean(document.querySelector('#add-text'))")
            self.assertEqual(ev("document.querySelector('#add-text').value"), "The jade kettle whistles twice.")
            self.assertEqual(ev("[...document.querySelectorAll('#compose-labels input:checked')].map(i => i.value)"), [])
            self.assertTrue(ev("document.querySelector('.top button.go').disabled"))
            ev("(() => { const s = document.getElementById('add-scope'); s.value = 'work'; s.dispatchEvent(new Event('change')); })()")
            self.assertEqual(ev("[...document.querySelectorAll('#compose-labels input:checked')].map(i => i.value)"), ["work"])
            self.assertFalse(ev("document.querySelector('.top button.go').disabled"))
        finally:
            self.bridge.scope_remove(scope)
            self._clear_add_label_fixture()

    def test_rc6_approving_many_leaves_a_suggestion_with_own_changes(self):
        service = self.backend.m1
        grants = service.get_grants()
        paused = service._read_meta().get("capture_paused", False)
        text = "The violet ladder leans on the north wall."
        ev = self.cdp.eval
        row = """[...document.querySelectorAll('.inbox-selection ~ .row')].find(
            row => row.querySelector('.row-text').textContent === %s)""" % json.dumps(text)
        try:
            self.backend.set_capture_paused(False)
            self.backend.set_assistant_access("claude-code", "read-write", ["work"], None)
            self.assertEqual(self.bridge.set_assistant_auto_save("claude-code", False)["status"], "ok")
            self.assertEqual(inbox.propose(service, "claude-code", "work", text), ("Sent for review", False))
            self._click_menu("Inbox")
            self._press_bulk('.top button[title="Refresh"]')
            self._wait_for("document.querySelector('.read .say')?.textContent === " + json.dumps(text))
            self._press_bulk(".act button[data-focus=edit]")
            self._wait_for("Boolean(document.querySelector('[data-focus=compose-labels-toggle]')) && !document.getElementById('inbox-label-who').hidden")
            self.assertIn("can read this once it is saved", ev("document.getElementById('inbox-label-who').textContent"))
            self.cdp.eval("[...document.querySelectorAll('.act button')].find(b => b.textContent.startsWith('Cancel')).click()")
            self._press_bulk('[data-focus="compose-labels-toggle"]')
            self._press_bulk('#compose-labels input[value="personal"]')
            self._press_bulk(".top button", "Select")
            self._wait_for("Boolean(%s)" % row)
            ev("%s.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true}))" % row)
            self.assertFalse(ev("[...document.querySelectorAll('.row-menu button')].some(b => b.textContent.startsWith('Approve'))"))
            self._key("Escape")
            ev("%s.querySelector('input').click()" % row)
            self._press_bulk(".inbox-selection button", "Approve")
            self._wait_for("(document.querySelector('#toast')?.textContent || '').includes('has changes of yours')")
            self.assertTrue(any(p.get("text") == text for p in self.bridge.record_overview("")["inbox"]))
        finally:
            self._clear_proposal(text, grants, paused)

    def test_rc6_save_requires_one_scope(self):
        try:
            self._open_add_labels()
            self._press_bulk("#compose-labels input:checked")
            self.assertTrue(self.cdp.eval("document.querySelector('.top button.go').disabled"))
            self.assertEqual(self.cdp.eval("document.getElementById('add-who').textContent"), "Choose at least one scope.")
            self._press_bulk('#compose-labels input[value="work"]')
            self.assertFalse(self.cdp.eval("document.querySelector('.top button.go').disabled"))
        finally:
            self._clear_add_label_fixture()

    def test_rc6_add_keeps_labels_after_declining_a_warning(self):
        try:
            self._open_add_labels()
            self._press_bulk('#compose-labels input[value="work"]')
            self._type_window_field("#compose-labels [list=tag-list]", "Security")
            self._type_window_field("#add-text", "Use a password manager when travelling.")
            self._press_bulk(".top button.go")
            self._press_bulk("#record-dialog[open] button[value=cancel]")
            self._wait_for("!document.querySelector('.top button.go').disabled")
            self.assertEqual(self.cdp.eval("[...document.querySelectorAll('#compose-labels input:checked')].map(i => i.value)"),
                             ["personal", "work"])
            self.assertEqual(self.cdp.eval("document.querySelector('#compose-labels [list=tag-list]').value"), "Security")
        finally:
            self._clear_add_label_fixture()

    def test_rc6_scope_buttons_already_on_screen_disable_and_restore_focus(self):
        added = self.bridge.scope_add("RC Six Harbour")
        self.assertEqual(added["status"], "ok")
        scope = added["scope"]
        ev = self.cdp.eval
        try:
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("RC Six Harbour")
            self._wait_for("Boolean(document.querySelector('[data-focus=scope-remove]'))")
            ev("""(() => {
                pywebview.api.scope_remove = () => new Promise(done => {
                    window.finishRemoval = () => done({status: 'error', message: 'Try again'});
                });
                document.querySelector('[data-focus=scope-remove]').focus();
            })()""")
            self._press_bulk('[data-focus="scope-remove"]')
            buttons = "[...document.querySelectorAll('[data-focus=scope-add], [data-focus=scope-rename], [data-focus=scope-remove]')]"
            self._wait_for(f"Boolean(window.finishRemoval) && {buttons}.length === 3 && {buttons}.every(b => b.disabled)")
            ev("window.finishRemoval()")
            self._wait_for(f"{buttons}.every(b => !b.disabled) && document.activeElement.dataset.focus === 'scope-remove'")
        finally:
            self.bridge.scope_remove(scope)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc6_notes_drop_ticks_hidden_by_folding_sorting_or_search(self):
        ev = self.cdp.eval
        paths = ["personal/rc-six-lantern.md", "work/rc-six-trellis.md"]
        prior_fold = self.backend.window_preferences().get("notes-fold", [False, []])
        sort_key = "aikb-note-sort"
        prior_sort = ev(f"localStorage.getItem({json.dumps(sort_key)})")
        try:
            for path in paths:
                (self.ws / path).write_text("# Browser fixture\n" + path, encoding="utf-8")
            self.bridge.set_window_preference("notes-fold", [False, []])
            ev("localStorage.setItem('aikb-note-sort', 'name')")
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Notes")
            self._press_bulk(".body button", "Select notes")
            for path in paths:
                self._press_bulk(".note-folder-group input[value=" + json.dumps(path) + "]")
            ev("""[...document.querySelectorAll('.note-folder-group')].find(
                group => group.querySelector('input[value="personal/rc-six-lantern.md"]')
            ).querySelector('button.list-section-head').click()""")
            self._wait_for("document.getElementById('note-selected-count')?.textContent === '1 selected'")
            # Use the real list, with the selected note moved to a later page by the new sort.
            ev("""(() => {
                const list = pywebview.api.note_list;
                pywebview.api.note_list = async (...args) => {
                    const result = await list(...args);
                    if (args[4] === 'newest' && result.status === 'ok') {
                        result.notes = result.notes.filter(note => note.path !== 'work/rc-six-trellis.md');
                    }
                    return result;
                };
                const sort = document.querySelector('#note-sort');
                sort.value = 'newest';
                sort.dispatchEvent(new Event('change'));
            })()""")
            self._wait_for("document.getElementById('note-selected-count')?.textContent === '0 selected'")
            ev("""(() => {
                delete pywebview.api.note_list;
                const sort = document.querySelector('#note-sort');
                sort.value = 'name';
                sort.dispatchEvent(new Event('change'));
            })()""")
            self._press_bulk('.note-folder-group input[value="work/rc-six-trellis.md"]')
            self._type_window_field("#note-q", "rc-six-lantern")
            self._wait_for("document.getElementById('note-selected-count')?.textContent === '0 selected'")
            self.assertTrue(ev("document.querySelector('.note-selection button:nth-of-type(2)').disabled"))
        finally:
            for path in paths:
                (self.ws / path).unlink(missing_ok=True)
            self.bridge.set_window_preference("notes-fold", prior_fold)
            self._restore_bulk_window(None, sort_key, prior_sort)

    def test_rc6_note_conversion_banner_says_capturing_is_paused(self):
        from aikb_app import note_memories

        path = "work/rc-six-paused.md"
        paused = self.backend.m1._read_meta().get("capture_paused", False)
        try:
            (self.ws / path).write_text("# Paused fixture\nWait before sending.", encoding="utf-8")
            self.assertEqual(self.bridge.note_memory_queue([path]).get("count"), 1)
            self.backend.set_capture_paused(True)
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Notes")
            self._wait_for("document.getElementById('note-conversion')?.textContent.includes('Capturing is paused.')")
        finally:
            for key, job in note_memories._state(memory_store._store(self.ws))["jobs"].items():
                if job["path"] == path:
                    self.bridge.note_memory_decide(key, "skip")
            (self.ws / path).unlink(missing_ok=True)
            self.backend.set_capture_paused(paused)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_folded_notes_can_be_searched_and_stay_folded_after_reload(self):
        ev = self.cdp.eval
        self._click_menu("Notes")
        self._wait_for("document.querySelectorAll('.list-section-head').length >= 3")
        previous = self.backend.window_preferences().get("notes-fold", [False, []])
        try:
            self._press_bulk(".note-fold-controls button", "Fold all")
            self._wait_for("!document.querySelector('.note-folder-group .row')")
            self.assertTrue(ev("[...document.querySelectorAll('button.list-section-head')].every(b => b.getAttribute('aria-expanded') === 'false')"))
            self._wait_for("(await pywebview.api.get_overview()).workspace.window_preferences['notes-fold']?.[0] === true")
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Notes")
            self._wait_for("document.querySelectorAll('.list-section-head[aria-expanded=false]').length >= 3")
            ev("""(() => {
                const q = document.getElementById('note-q');
                q.focus(); q.value = 'metric measurements';
                q.dispatchEvent(new Event('input', {bubbles: true}));
            })()""")
            self._wait_for("document.querySelector('.note-folder-group .row')?.textContent.includes('Recipes')")
            self.assertEqual(ev("document.activeElement.id"), "note-q")
            self._window_history_key()
            self._wait_for("document.getElementById('note-q')?.value === '' && Boolean(document.querySelector('.list-section-head[aria-expanded=false]'))")
        finally:
            self.bridge.set_window_preference("notes-fold", previous)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_turn_notes_into_memories_and_undo_the_group(self):
        from aikb_app import note_memories

        ev = self.cdp.eval
        path = "work/browser-conversion.md"
        self.backend.set_assistant_access("codex", "read-write", ["work"], None)  # another test limits it to a project
        self.addCleanup(self.backend.set_capture_paused, self.backend.m1._read_meta().get("capture_paused", False))
        self.backend.set_capture_paused(False)
        file = self.ws / path
        file.write_text("# Review fixture\nCheck the release labels.\n", encoding="utf-8")
        prior_fold = self.backend.window_preferences().get("notes-fold", [False, []])
        self.bridge.set_window_preference("notes-fold", [False, []])
        self.cdp.call("Page.reload")
        self._wait_ready()
        try:
            self._click_menu("Notes")
            self._wait_for("""(() => {
                const row = [...document.querySelectorAll('.note-folder-group .row')].find(
                    row => row.textContent.includes('browser-conversion.md'));
                if (!row) return false;
                row.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true}));
                return Boolean(document.querySelector('.row-menu'));
            })()""")
            self._press_bulk(".row-menu button", "Turn into memories")
            self._wait_for("Boolean(document.querySelector('#note-conversion')) && document.querySelector('#note-conversion').textContent.includes('1 note waiting')")
            self.assertTrue(ev("document.querySelector('#note-conversion').textContent.includes('will see the text of the notes')"))
            self.assertIn("Copy the prompt", ev("document.querySelector('#note-conversion').textContent"))
            self.assertRegex(ev("document.querySelectorAll('#note-conversion li')[1].textContent"), "Use .*Codex.* It needs access")
            state = note_memories._state(memory_store._store(self.ws))
            note = note_memories.next_note(self.backend.m1, "codex", state["request"])
            section = note["sections"][0]["section"]
            note_memories.submit(self.backend.m1, "codex", note["id"], [
                dict(text="Check the release labels.", topic="release labels", section=section),
                dict(text="Review token rotation quarterly.", topic="rotation policy", section=section),
            ])
            self._press_bulk(".top button[title=Refresh]")
            self._press_bulk("#note-conversion button", "Review next note")
            self._wait_for("document.querySelectorAll('#note-review input[type=checkbox]').length === 2")
            self.assertEqual(ev("[...document.querySelectorAll('#note-review input[type=checkbox]')].map(box => box.checked)"),
                             [True, False])
            self._press_bulk("#note-review button", "Open note")
            self._wait_for("Boolean(document.querySelector('.note-read')) && document.querySelector('.note-read').textContent.includes('Check the release labels.')")
            self._press_bulk(".top button[data-focus=back]")
            self._wait_for("Boolean(document.getElementById('note-review'))")
            ev("""(() => {
                const first = document.querySelector('#note-review textarea');
                first.value = 'Check release labels before publishing.';
                first.dispatchEvent(new Event('input', {bubbles: true}));
                const checks = document.querySelectorAll('#note-review input[type=checkbox]');
                if (!checks[0].checked) throw new Error('an edited memory stays ticked');
                checks[1].click();
            })()""")
            ev("document.querySelectorAll('#note-review input[type=checkbox]').forEach(box => box.click())")
            self.assertTrue(ev("[...document.querySelectorAll('#note-review button')].find(b => b.textContent === 'Save selected').disabled"))
            ev("document.querySelectorAll('#note-review input[type=checkbox]').forEach(box => box.click())")
            self._press_bulk("#note-review button", "Back to notes")  # what was typed is still there afterwards
            self._wait_for("document.activeElement?.dataset.focus === 'review-next'")
            self._press_bulk("#note-conversion button", "Review next note")
            self._wait_for("document.querySelector('#note-review textarea')?.value === 'Check release labels before publishing.'")
            self.assertEqual(ev("document.querySelectorAll('#note-review input[type=checkbox]:checked').length"), 2)
            ev("""(() => {
                pywebview.api.note_memory_decide = () => new Promise(done => {
                    window.finishNoteSave = () => done({status: 'error', message: 'Try again'});
                });
                window.noteSave = [...document.querySelectorAll('#note-review button')].find(b => b.textContent === 'Save selected');
                window.noteSave.focus();
            })()""")
            self._press_bulk("#note-review button", "Save selected")
            self._wait_for("Boolean(window.finishNoteSave) && window.noteSave.disabled")
            ev("(window.finishNoteSave(), delete pywebview.api.note_memory_decide)")
            self._wait_for("!window.noteSave.disabled && document.activeElement === window.noteSave")
            self._press_bulk("#note-review button", "Save selected")
            self._wait_for("!document.getElementById('note-review') && ![...document.querySelectorAll('.note-folder-group .row')].some(row => row.textContent.includes('browser-conversion.md'))")
            self._wait_for("Boolean(document.querySelector('#toast button')) && document.querySelector('#toast').textContent.includes('2 memories saved')")
            self._press_bulk("#toast button")
            self._wait_for("Boolean(document.querySelector('#record-dialog[open]'))")
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Undo")
            self._wait_for("[...document.querySelectorAll('.note-folder-group .row')].some(row => row.textContent.includes('browser-conversion.md'))")
        finally:
            file.unlink(missing_ok=True)
            state = note_memories._state(memory_store._store(self.ws))
            for key, job in state["jobs"].items():
                if job["path"] == path:
                    self.bridge.note_memory_decide(key, "skip")
            for memory in self.bridge.record_overview()["memories"]:
                if memory.get("source", {}).get("note") == path and not memory["deleted"]:
                    self.bridge.record_delete(memory["memory"], memory["tips"])
            self.bridge.set_window_preference("notes-fold", prior_fold)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc8_empty_notes_hidden_values_and_the_count_in_the_menu(self):
        from aikb_app import memory_store, note_memories
        ev = self.cdp.eval
        names = ["rc8-a-empty.md", "rc8-b-login.md", "rc8-c-good.md"]
        paths, files = ["work/" + n for n in names], [self.ws / "work" / n for n in names]
        grants = self.backend.m1.grants_path
        prior_grants, prior_paused = grants.read_bytes(), self.backend.m1._read_meta().get("capture_paused", False)
        store = memory_store._store(self.ws)
        prior_queue = note_memories._state(store)
        menu = "document.querySelector('[data-menu-view=note]').textContent"
        try:
            self.backend.set_assistant_access("codex", "read-write", ["work"])
            self.backend.set_capture_paused(False)
            for file, text in zip(files, ("Nothing here.", "| password |\n|---|\n| Hunter2!x |", "Labels are blue.")):
                file.write_text("# Fixture\n" + text + "\n", encoding="utf-8")
            self.assertEqual(self.bridge.note_memory_queue(paths)["count"], 3)
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Notes")
            self._wait_for("document.querySelector('#note-conversion')?.textContent.includes('One of these notes has text that looks like a password')")
            if os.environ.get("AIKB_TEST_PICTURES"):
                Path(os.environ["AIKB_TEST_PICTURES"], "notes-hidden.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
            request = note_memories._state(store)["request"]
            for path in paths:
                note = note_memories.next_note(self.backend.m1, "codex", request)
                self.assertEqual(note["note"], path)
                self.assertNotIn("Hunter2", str(note))
                rows = [dict(text="Release labels are blue.", topic="release labels", section=note["sections"][0]["section"])] if path == paths[2] else []
                self.assertFalse(note_memories.submit(self.backend.m1, "codex", note["id"], rows)[1])
            self._wait_for(menu + ".includes('1 to review')")  # by itself, without a refresh
            self.assertTrue(ev("""(() => {  // the name stays whole beside large numbers
                const row = document.querySelector('[data-menu-view=note]'), name = row.querySelector('b');
                for (const part of row.querySelectorAll('i')) part.textContent = part.textContent.replace(/[0-9]+/, '1234');
                return name.scrollWidth <= name.clientWidth;
            })()"""))
            self._wait_for("document.querySelector('#notes-nothing summary')?.textContent === '2 notes had nothing to save'")
            ev("document.querySelector('#notes-nothing').open = true")
            if os.environ.get("AIKB_TEST_PICTURES"):
                Path(os.environ["AIKB_TEST_PICTURES"], "notes-nothing.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
            self._press_bulk("#notes-nothing button", "Put back")
            self._wait_for("document.querySelector('#notes-nothing summary')?.textContent === '1 note had nothing to save'")
            self._click_menu("Memories")
            self._wait_for(menu + ".includes('1 to review')")
        finally:
            grants.write_bytes(prior_grants)
            self.backend.set_capture_paused(prior_paused)
            note_memories._write(store, prior_queue)
            for file in files:
                file.unlink(missing_ok=True)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc9_review_all_filter_warnings_and_select_all(self):
        from aikb_app import note_memories

        ev = self.cdp.eval
        paths = ["work/filter-a.md", "work/filter-b.md"]
        files = [self.ws / path for path in paths]
        grants = self.backend.m1.grants_path
        prior_grants, prior_paused = grants.read_bytes(), self.backend.m1._read_meta().get("capture_paused", False)
        prior_queue = note_memories._state(memory_store._store(self.ws))
        shown = "[...document.querySelectorAll('.note-review-row')].filter(row => row.offsetParent).length"
        status = "document.querySelector('#note-review-all [role=status]').textContent"
        choose = "(() => { const f = document.getElementById('note-review-show'); f.value = '%s'; f.dispatchEvent(new Event('change')) })()"
        try:
            self.backend.set_assistant_access("codex", "read-write", ["work"])
            self.backend.set_capture_paused(False)
            for file in files:
                file.write_text("# Filter fixture\nReset the password every spring.\n", encoding="utf-8")
            self.assertEqual(self.bridge.note_memory_queue(paths)["count"], 2)
            request = note_memories._state(memory_store._store(self.ws))["request"]
            for index in range(2):
                note = note_memories.next_note(self.backend.m1, "codex", request)
                section = note["sections"][0]["section"]
                suggestions = [dict(text=f"Water garden bed {index + 1} on Mondays.", topic="garden", section=section)]
                if index == 0:
                    suggestions.append(dict(text="The password is changed every spring.", topic="accounts", section=section))
                self.assertFalse(note_memories.submit(self.backend.m1, "codex", note["id"], suggestions)[1])
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Notes")
            self._press_bulk('#note-conversion button[data-focus="review-all"]')
            self._wait_for(status.replace("').", "')?.") + " === '2 of 3 selected'")
            self.assertNotIn("Select this note", ev("document.querySelector('#note-review-all').textContent"))
            self.assertIn("password", ev("document.querySelector('#note-review-all .note-warning').textContent"))
            if os.environ.get("AIKB_TEST_PICTURES"):
                Path(os.environ["AIKB_TEST_PICTURES"], "review-all.png").write_bytes(
                    __import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
            ev(choose % "left")
            self.assertEqual((ev(shown), ev("[...document.querySelectorAll('.note-review-group')].filter(g => g.offsetParent).length")), (1, 1))
            self._press_bulk("#note-review-all button", "Select all shown")
            self.assertEqual(ev(status), "3 of 3 selected, 1 with a warning")
            self.assertEqual(ev(shown), 1)  # it does not jump away under the pointer
            ev(choose % "left")
            self.assertEqual(ev(shown), 0)
            self.assertTrue(ev("document.querySelector('#note-review-all').innerText.includes('Nothing to show here')"))
            ev(choose % "warned")
            self._press_bulk("#note-review-all button", "Clear all shown")
            self.assertEqual((ev(shown), ev(status)), (1, "2 of 3 selected"))
            ev(choose % "all")
            self._press_bulk("#note-review-all button", "Clear all")
            self._press_bulk("#note-review-all button", "Select all safe ones")
            self.assertEqual((ev(shown), ev(status)), (3, "2 of 3 selected"))
            self._press_bulk("#note-review-all button", "Select all")
            self._press_bulk("#note-review-all button", "Save selected")
            self._wait_for("document.querySelector('#toast')?.textContent.includes('3 memories saved from 2 notes.')")
        finally:
            for file in files:
                file.unlink(missing_ok=True)
            for memory in self.bridge.record_overview()["memories"]:
                if memory.get("source", {}).get("note") in paths and not memory["deleted"]:
                    self.bridge.record_delete(memory["memory"], memory["tips"])
            with memory_store._open(self.ws, save=True) as store:
                note_memories._write(store, prior_queue)
            grants.write_bytes(prior_grants)
            self.backend.set_capture_paused(prior_paused)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_review_all_note_memories_and_undo(self):
        from aikb_app import note_memories

        ev = self.cdp.eval
        paths = ["work/browser-bulk-a.md", "work/browser-bulk-b.md"]
        files = [self.ws / path for path in paths]
        grants = self.backend.m1.grants_path
        prior_grants = grants.read_bytes()
        prior_paused = self.backend.m1._read_meta().get("capture_paused", False)
        store = memory_store._store(self.ws)
        prior_queue = note_memories._state(store)
        try:
            self.backend.set_assistant_access("codex", "read-write", ["work"])
            self.backend.set_capture_paused(False)
            for file in files:
                file.write_text("# Review fixture\nCheck the release labels.\n", encoding="utf-8")
            self.assertEqual(self.bridge.note_memory_queue(paths)["count"], 2)
            request = note_memories._state(store)["request"]
            for index, path in enumerate(paths):
                note = note_memories.next_note(self.backend.m1, "codex", request)
                self.assertEqual(note["note"], path)
                section = note["sections"][0]["section"]
                suggestions = [dict(text=f"Check release labels for stage {index + 1}.", topic="release labels", section=section)]
                if index == 0:
                    suggestions.append(dict(text="Check the build number.", topic="build numbers", section=section))
                self.assertFalse(note_memories.submit(self.backend.m1, "codex", note["id"], suggestions)[1])

            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Notes")
            self._press_bulk('#note-conversion button[data-focus="review-all"]')
            self._wait_for("document.activeElement?.dataset.focus === 'note-review-all'")
            self._wait_for("document.querySelector('#note-review-all [role=status]')?.textContent === '3 of 3 selected'")
            self._press_bulk("#note-review-all h3 button", paths[0])
            self._wait_for("Boolean(document.querySelector('.note-read'))")
            self._press_bulk(".top button[data-focus=back]")
            self._press_bulk("#note-review-all .note-review-row button", "Edit")
            ev("""(() => {
                const field = document.querySelector('#note-review-all textarea');
                field.value = 'Check labels before publishing this release.';
                field.dispatchEvent(new Event('input', {bubbles: true}));
                document.querySelectorAll('#note-review-all .note-review-row input[type=checkbox]')[1].click();
            })()""")
            self._press_bulk("#note-review-all button", "Back to notes")
            self._press_bulk('#note-conversion button[data-focus="review-all"]')
            self._wait_for("document.querySelector('#note-review-all textarea')?.value === 'Check labels before publishing this release.'")
            self._wait_for("document.querySelector('#note-review-all [role=status]')?.textContent === '2 of 3 selected'")
            self._press_bulk("#note-review-all button", "Save selected")
            self._wait_for("document.querySelector('#toast')?.textContent.includes('2 memories saved from 2 notes.')")
            self._wait_for("document.querySelector('#note-review-all [role=status]')?.textContent === '0 of 1 selected'")
            self.assertIn("Check the build number.", ev("document.querySelector('#note-review-all').textContent"))
            self._wait_for("document.activeElement?.dataset.focus === 'note-review-all'")
            self._press_bulk("#toast button")
            self._wait_for("Boolean(document.querySelector('#record-dialog[open]'))")
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Undo")
            self._wait_for("document.querySelector('#toast')?.textContent.includes('Change undone.')")
            self.assertFalse(any(m.get("source", {}).get("note") in paths and not m["deleted"]
                                 for m in self.bridge.record_overview()["memories"]))
            self._press_bulk("#note-review-all button", "Skip the rest")
            self._wait_for("document.querySelector('#record-dialog[open]')?.textContent.includes('1 suggestion')")
            self.assertIn("Your notes stay.", ev("document.querySelector('#record-dialog[open]').textContent"))
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Skip the rest")
            self._wait_for("!document.getElementById('note-review-all')")
            self.assertTrue(all(file.is_file() for file in files))
        finally:
            for file in files:
                file.unlink(missing_ok=True)
            for memory in self.bridge.record_overview()["memories"]:
                if memory.get("source", {}).get("note") in paths and not memory["deleted"]:
                    self.bridge.record_delete(memory["memory"], memory["tips"])
            with memory_store._open(self.ws, save=True) as store:
                note_memories._write(store, prior_queue)
            grants.write_bytes(prior_grants)
            self.backend.set_capture_paused(prior_paused)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_choose_several_notes_or_a_folder_and_keep_documents(self):
        from aikb_app import note_memories

        ev = self.cdp.eval
        folder = self.ws / "browser-conversion"
        folder.mkdir()
        for name in ("choose-a.md", "choose-b.md", "choose-c.md"):
            (folder / name).write_text("# Sample note\nOwner selected.\n", encoding="utf-8")
        prior_fold = self.backend.window_preferences().get("notes-fold", [False, []])
        self.bridge.set_window_preference("notes-fold", [False, []])
        self.cdp.call("Page.reload")
        self._wait_ready()
        try:
            self._click_menu("Notes")
            self._wait_for("""(() => {
                const select = document.getElementById('note-folder');
                if (!select || ![...select.options].some(option => option.value === '/browser-conversion')) return false;
                select.value = '/browser-conversion';
                select.dispatchEvent(new Event('change'));
                return true;
            })()""")
            self._wait_for("document.querySelectorAll('.note-folder-group .row').length === 3")
            self._press_bulk(".note-folder-group .row")
            self._press_bulk(".top button", "Turn into memories")
            self._wait_for("Boolean(document.querySelector('#note-conversion')) && document.querySelector('#note-conversion').textContent.includes('1 note waiting')")
            self._press_bulk(".body button", "Select notes")
            self._wait_for("document.querySelectorAll('.msg-select-row input[type=checkbox]:enabled').length === 2")
            ev("[...document.querySelectorAll('.msg-select-row input[type=checkbox]:enabled')].forEach(box => box.click())")
            self._press_bulk(".note-selection button", "Turn into memories")
            self._wait_for("Boolean(document.querySelector('#note-conversion')) && document.querySelector('#note-conversion').textContent.includes('3 notes waiting')")
            self._press_bulk(".note-folder-head button[aria-label^=Actions]")
            self._press_bulk(".row-menu button", "Keep as documents")
            self._wait_for("!document.querySelector('#note-conversion') && !document.querySelector('.note-folder-group .row')")
            self._press_bulk(".body button", "Show all notes and documents")
            self._wait_for("document.querySelectorAll('.note-folder-group .row').length === 3")
        finally:
            state = note_memories._state(memory_store._store(self.ws))
            for key, job in state["jobs"].items():
                if job["path"].startswith(folder.name + "/"):
                    self.bridge.note_memory_decide(key, "skip")
            (self.ws / note_memories.CHOICES / note_memories._choice_name(folder.name)).unlink(missing_ok=True)
            for file in folder.glob("*.md"):
                file.unlink()
            folder.rmdir()
            self.bridge.set_window_preference("notes-fold", prior_fold)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_section_hint_matches_keyboard_tooltip_and_can_be_hidden(self):
        ev = self.cdp.eval
        self._click_menu("Notes")
        previous = self.backend.window_preferences().get("hide-hint:note", False)
        try:
            ev("(() => { document.activeElement.blur(); document.querySelector('[data-menu-view=note]').focus(); })()")
            self._wait_for("!document.getElementById('section-tooltip').hidden")
            self.assertTrue(ev("""(() => {
                const tip = document.getElementById('section-tooltip');
                return tip.getBoundingClientRect().left >= document.getElementById('menu').getBoundingClientRect().right &&
                    document.querySelector('.section-hint span').textContent === tip.textContent &&
                    tip.textContent.includes('short facts');
            })()"""))
            self._press_bulk(".section-hint button", "Hide")
            self._wait_for("(await pywebview.api.get_overview()).workspace.window_preferences['hide-hint:note'] === true")
            self._click_menu("Memories")
            self.assertTrue(ev("document.querySelector('.section-hint').textContent.includes('short facts')"))
            self._click_menu("Notes")
            self.assertFalse(ev("Boolean(document.querySelector('.section-hint'))"))
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Notes")
            self.assertFalse(ev("Boolean(document.querySelector('.section-hint'))"))
        finally:
            self.bridge.set_window_preference("hide-hint:note", previous)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def _need_notes(self):
        """The menu shows Notes only while there are some. Do not rely on another test for that."""
        if not list((self.ws / "work").glob("*.md")):
            file = self.ws / "work" / "any-note.md"
            file.parent.mkdir(exist_ok=True)
            file.write_text("# Any note\nA plain line.\n", encoding="utf-8")
            self.addCleanup(file.unlink, missing_ok=True)
        self.cdp.call("Page.reload")
        self._wait_ready()
        self._wait_for("[...document.querySelectorAll('#menu .mi b')].some(b => b.textContent.trim() === 'Notes')")

    def _tick(self, label):
        self._wait_for(f"""[...document.querySelectorAll('#record-dialog[open] .label-box')].some(b => b.textContent.startsWith({json.dumps(label)}))""")
        self.cdp.eval(f"""[...document.querySelectorAll('#record-dialog[open] .label-box')].find(b => b.textContent.startsWith({json.dumps(label)})).querySelector('input').click()""")

    def _undo_labels(self):
        """Undo asks first only when somebody gains or loses access."""
        self._wait_for("Boolean(document.querySelector('#record-dialog[open]')) || document.getElementById('toast')?.textContent.includes('Change undone.')")
        if self.cdp.eval("Boolean(document.querySelector('#record-dialog[open]'))"):
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Undo")
        self._wait_for("document.getElementById('toast')?.textContent.includes('Change undone.')")

    def _key(self, key, **mods):
        event = json.dumps({"key": key, "bubbles": True, "cancelable": True, **mods})
        return self.cdp.eval(f"document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {event}))")

    def test_rc5_shortcut_presets_and_own_keys(self):
        ev = self.cdp.eval
        mac = ev("/Mac/.test(navigator.platform)")
        key = lambda action: f"document.querySelector('[data-key-action={action}]').textContent"
        def preset(name):
            ev(f"(() => {{ const s = document.getElementById('setting-key-preset'); s.value = '{name}'; s.dispatchEvent(new Event('change')); }})()")
        prior = self.backend.window_preferences().get("shortcuts", ["aikb", {}])
        try:
            self._click_menu("Settings")
            self._wait_for("Boolean(document.getElementById('setting-key-preset'))")
            for name in ("nano", "emacs", "vscode", "vim"):
                preset(name)
                self._wait_for(f"document.getElementById('setting-key-preset').value === '{name}' && document.activeElement.id === 'setting-key-preset'")
                self.assertEqual(ev("[...document.querySelectorAll('[data-key-action]')].filter(b => b.textContent === 'None').length"), 0, name)
            self.assertEqual(ev(key("undo")), "U")
            ev("document.querySelector('#key-details summary').click()")
            self._wait_for("document.getElementById('key-details').open")
            if os.environ.get("AIKB_TEST_PICTURES"):
                ev("document.getElementById('key-details').scrollIntoView({block: 'center'})")
                Path(os.environ["AIKB_TEST_PICTURES"], "keys.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
            ev("(b => { b.focus(); b.click(); })(document.querySelector('[data-key-action=add]'))")
            self._key("j")
            self.assertIn("Next in the list", ev("document.getElementById('key-said').textContent"))
            self._key("c", **{"metaKey" if mac else "ctrlKey": True})
            self.assertIn("already does something else", ev("document.getElementById('key-said').textContent"))
            self._key("g", ctrlKey=True)
            self._wait_for(f"{key('add')} === '{'⌃G' if mac else 'Ctrl+G'}' && document.activeElement.dataset.keyAction === 'add'")
            self._wait_for("(await pywebview.api.get_overview()).workspace.window_preferences.shortcuts?.[1].add === 'ctrl+g'")
            self._click_menu("Memories")
            self._wait_for("document.querySelector('main h1')?.textContent === 'Memories'")
            ev("document.activeElement.blur()")
            self._key("n")
            self.assertFalse(ev("Boolean(document.getElementById('add-text'))"))  # the AIKB key does nothing under Vim
            self.assertFalse(self._key("g", ctrlKey=True))  # taken, so the browser does nothing with it
            self._wait_for("Boolean(document.getElementById('add-text'))")
            self._key("Escape")
            self._wait_for("!document.getElementById('add-text')")
            self._click_menu("Settings")
            self._wait_for("Boolean(document.querySelector('[data-key-action=add]'))")
            ev("(b => { b.focus(); b.click(); })(document.querySelector('[data-key-action=add]'))")
            self._key("Backspace")
            self._wait_for(f"{key('add')} === 'None'")
            preset("aikb")
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Use them")
            self._wait_for(f"{key('add')} === 'N'")
            for bad in (["vim"], ["x" * 21, {}], ["vim", {"add": 5}], ["vim", []], "vim"):
                self.assertEqual(self.bridge.set_window_preference("shortcuts", bad)["status"], "error", bad)
        finally:
            ev("document.querySelector('dialog[open]')?.close('cancel')")
            self.bridge.set_window_preference("shortcuts", prior)

    def test_rc5_buttons_work_after_an_undo_on_another_screen(self):
        ev = self.cdp.eval
        made = [self.bridge.record_add(f"Kettle {n} whistles", "personal")["changes"][0] for n in range(2)]
        try:
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Memories")
            self._press_bulk('[data-focus="mem-select"]')
            ev("[...document.querySelectorAll('.memory-check')].filter(c => c.closest('.row, li, div').textContent.includes('Kettle')).slice(0, 2).forEach(c => c.click())")
            self._press_bulk("main button", "Remove")
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Remove")
            self._wait_for("document.getElementById('toast')?.textContent.includes('removed')")
            self._click_menu("Inbox")
            self._press_bulk("#toast button")
            self._wait_for("document.getElementById('toast')?.textContent.includes('put back')")
            time.sleep(.5)
            self.assertEqual(ev("[...document.querySelectorAll('main .btn')].filter(b => b.disabled).map(b => b.textContent)"), [])
        finally:
            for one in self.bridge.record_overview("Kettle")["memories"]:
                if not one["deleted"]:
                    self.bridge.record_delete(one["memory"], one["tips"])

    def test_rc5_a_cancelled_labels_question_leaves_the_next_one_usable(self):
        ev = self.cdp.eval
        made = self.bridge.record_add("The anchor is rusty", "personal")["changes"][0]
        try:
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Memories")
            self._wait_for("[...document.querySelectorAll('button.row')].some(r => r.textContent.includes('anchor'))")
            ev("[...document.querySelectorAll('button.row')].find(r => r.textContent.includes('anchor')).click()")
            self._press_bulk("main [data-focus=labels]")
            self._wait_for("Boolean(document.querySelector('#record-dialog[open] input[type=text]'))")
            # A choice that cannot be saved, then away before the look at it has come back.
            ev("""(() => {
                const d = document.getElementById('record-dialog');
                d.querySelectorAll('input[type=checkbox]').forEach(c => { if (c.checked) c.click(); });
                const tag = d.querySelector('input[type=text]');
                tag.value = 'x';
                tag.dispatchEvent(new Event('input', { bubbles: true }));
                d.close('cancel');
            })()""")
            time.sleep(.6)
            self._press_bulk("main .btn.no", "Delete")
            self._wait_for("Boolean(document.querySelector('#record-dialog[open]'))")
            self.assertFalse(ev("document.getElementById('record-dialog-confirm').disabled"))
            ev("document.querySelector('#record-dialog').close('cancel')")
        finally:
            for one in self.bridge.record_overview("anchor")["memories"]:
                self.bridge.record_delete(one["memory"], one["tips"])
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_a_late_list_leaves_the_keyboard_on_a_tick_box(self):
        go = threading.Event()
        real = self.bridge.record_overview
        def late(*args):
            go.wait(10)
            return real(*args)
        try:
            self._click_menu("Help and support")
            self.bridge.record_overview = late
            self._click_menu("Memories")
            self._press_bulk('[data-focus="mem-select"]')
            self.cdp.eval("""(() => {
                window.oldBox = document.querySelectorAll('.memory-check')[1];
                window.oldName = oldBox.getAttribute('aria-label');
                oldBox.focus();
            })()""")
            go.set()
            self._wait_for("!window.oldBox.isConnected", timeout=8, desc="the late list")
            self.assertTrue(self.cdp.eval("document.activeElement.matches('.memory-check') && document.activeElement.getAttribute('aria-label') === window.oldName"))
        finally:
            go.set()
            del self.bridge.record_overview
            self._press_bulk('[data-focus="mem-done"]')

    def test_rc5_a_step_in_the_list_does_not_draw_it_again(self):
        ev = self.cdp.eval
        for n in range(3):
            self.bridge.record_add(f"Paddle {n} is in the shed", "personal")
        try:
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Memories")
            self._wait_for("document.querySelectorAll('button.row[data-at]').length >= 3")
            self._wait_for("""(() => {  // the list that the menu asked for has arrived
                const row = document.querySelector('button.row[data-at]');
                if (window.firstRow !== row) { window.firstRow = row; window.firstRowAt = performance.now(); }
                return performance.now() - window.firstRowAt > 1000;
            })()""")
            ev("document.activeElement.blur()")
            before = ev("Number(document.querySelector('button.row.on').dataset.at)")
            self._key("j")
            self._wait_for(f"document.querySelector('button.row.on').dataset.at === '{before + 1}'")
            self.assertTrue(ev("window.firstRow.isConnected && document.querySelectorAll('button.row.on').length === 1"))
            self.assertTrue(ev("document.activeElement === document.querySelector('button.row.on')"))
        finally:
            for one in self.bridge.record_overview("Paddle")["memories"]:
                self.bridge.record_delete(one["memory"], one["tips"])
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_a_late_list_leaves_the_keyboard_in_the_menu(self):
        ev = self.cdp.eval
        self._click_menu("Memories")
        ev("document.activeElement.blur()")
        self._key("Tab")
        self._wait_for("Boolean(document.querySelector('[data-menu-view=note]'))")
        ev("document.querySelector('[data-menu-view=note]').focus({ focusVisible: true })")
        ev("window.dispatchEvent(new Event('focus'))")
        self.assertTrue(ev("document.activeElement.matches(':focus-visible')"))
        ev("(() => { window.oldMenu = document.activeElement; document.querySelector('[data-menu-view=note]').click(); })()")
        self._wait_for("(document.querySelector('.top h1')?.textContent || '').trim() === 'Notes' && !window.oldMenu.isConnected")
        time.sleep(.5)
        self.assertEqual(ev("document.activeElement.dataset.menuView || document.activeElement.tagName"), "note")

    def _reload_with_notes(self, answer):
        """Start the window again while the list of notes gives this answer."""
        self._need_notes()
        real = self.bridge.note_list
        self.bridge.record_add("The ladder is behind the shed", "personal")
        self.bridge.note_list = lambda *a: answer(lambda: real(*a))
        self.cdp.call("Page.reload")

    def _back_to_normal(self):
        del self.bridge.note_list
        for one in self.bridge.record_overview("ladder")["memories"]:
            self.bridge.record_delete(one["memory"], one["tips"])
        self.cdp.call("Page.reload")
        self._wait_ready()

    def test_rc5_notes_stay_in_the_menu_when_the_first_list_is_late(self):
        import threading
        go = threading.Event()
        def late(real):
            go.wait(10)
            return real()
        try:
            self._reload_with_notes(late)
            self._wait_ready()
            self.assertFalse(self.cdp.eval("Boolean(document.querySelector('[data-menu-view=note]'))"))
            self._click_menu("Assistants")
            go.set()
            self._wait_for("Boolean(document.querySelector('[data-menu-view=note]'))", timeout=8)
            self.assertEqual(self.cdp.eval("document.querySelector('.top h1').textContent.trim()"), "Assistants")
            self._click_menu("Notes")
            self._wait_for("Boolean(document.querySelector('.note-folder-group button.row'))", timeout=8)
        finally:
            go.set()
            self._back_to_normal()

    def test_rc5_notes_stay_in_the_menu_when_the_list_cannot_be_read(self):
        import threading
        failed = dict(status="error", message="AIKB could not read your notes.", notes=[], found=0, next=None, total=0, guides=0, folders=[])
        for move in (False, True):
            go = threading.Event()
            def late(real):
                go.wait(10)
                return failed
            with self.subTest(move=move):
                try:
                    self._reload_with_notes(late)
                    self._wait_ready()
                    if move:
                        self._click_menu("Assistants")
                    go.set()
                    self._wait_for("Boolean(document.querySelector('[data-menu-view=note]'))", timeout=8)
                finally:
                    go.set()
                    self._back_to_normal()

    def test_rc5_keys_act_on_what_is_in_front(self):
        ev = self.cdp.eval
        prior = self.backend.window_preferences().get("shortcuts", ["aikb", {}])
        made = [self.bridge.record_add(f"Lantern {n} hangs in the shed", "personal")["changes"][0] for n in range(3)]
        try:
            self.bridge.set_window_preference("shortcuts", ["vscode", {}])
            self.cdp.call("Page.reload")
            self._wait_ready()
            self._click_menu("Memories")
            self._wait_for("document.querySelectorAll('button.row').length >= 3")
            # The row with the focus counts, not the one the keys left behind.
            wanted = ev("(r => { r.focus(); return r.querySelector('.row-text').textContent; })(document.querySelectorAll('button.row')[2])")
            self._key("t", **{"metaKey" if ev("/Mac/.test(navigator.platform)") else "ctrlKey": True})
            self._wait_for(f"document.querySelector('#record-dialog[open] .label-of')?.textContent === {json.dumps(wanted)}")
            ev("document.querySelector('dialog[open]').close('cancel')")
            self._wait_for("!document.querySelector('dialog[open]')")
            ev("document.querySelectorAll('button.row')[2].click()")
            self._wait_for(f"document.querySelector('.read')?.textContent.includes({json.dumps(wanted)})")
            ev("document.activeElement.blur()")
            self.assertTrue(self._key("ArrowDown"))  # an open text scrolls
            self.assertTrue(ev(f"document.querySelector('.read').textContent.includes({json.dumps(wanted)})"))
            self._press_bulk(".top [data-focus=back]")
            self._wait_for("document.querySelectorAll('button.row').length >= 3")
            ev("document.activeElement.blur()")
            self.assertFalse(self._key("ArrowDown"))  # a list moves
        finally:
            for one in made:
                self.bridge.record_delete(one["memory"], [one["revision"]])
            self.bridge.set_window_preference("shortcuts", prior)
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_tags_and_scopes_from_the_window(self):
        ev = self.cdp.eval
        saved = self.bridge.record_add("The ferry leaves at nine", "personal")["changes"][0]
        mine = lambda: next(m for m in self.bridge.record_overview("ferry leaves")["memories"])
        made = None
        try:
            self._click_menu("Memories")
            self._press_bulk('[data-focus="scope-add"]')
            self._wait_for("document.activeElement?.matches('#record-dialog[open] .dialog-field input')")
            self.assertTrue(ev("document.getElementById('record-dialog-confirm').disabled"))
            ev("""(() => { const i = document.activeElement; i.value = 'Boat <trip>'; i.dispatchEvent(new Event('input', {bubbles: true})); })()""")
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Add")
            self._wait_for("[...document.querySelectorAll('#menu .mi b')].some(b => b.textContent === 'Boat <trip>')")
            self._wait_for("document.activeElement?.dataset.focus === 'scope-add'")
            made = self.bridge.record_overview()["own_scopes"][0]
            self._wait_for("[...document.querySelectorAll('.row-text')].some(r => r.textContent.includes('ferry leaves'))")
            ev("[...document.querySelectorAll('button.row')].find(r => r.textContent.includes('ferry leaves')).click()")
            self._press_bulk('[data-focus="labels"]')
            self._wait_for("document.activeElement?.matches('#record-dialog[open] [list=tag-list]')")
            self.assertTrue(ev("document.getElementById('record-dialog-confirm').disabled"))
            self._tick("Boat")
            ev("""(() => { const i = document.querySelector('#record-dialog [list=tag-list]'); i.value = 'Summer'; i.dispatchEvent(new Event('input', {bubbles: true})); })()""")
            if os.environ.get("AIKB_TEST_PICTURES"):
                time.sleep(.3)
                Path(os.environ["AIKB_TEST_PICTURES"], "labels.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Save")
            self._wait_for("document.getElementById('toast')?.textContent.includes('Saved.')")
            self.assertEqual((mine()["scopes"], mine()["tags"]), (sorted([made, "personal"]), ["Summer"]))
            self._wait_for("document.querySelector('.tag-chip')?.textContent === '#Summer'")
            self._wait_for("document.activeElement?.dataset.focus === 'labels' && !document.activeElement.disabled")
            if os.environ.get("AIKB_TEST_PICTURES"):
                Path(os.environ["AIKB_TEST_PICTURES"], "labelled.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
            ev("document.querySelector('.tag-chip').click()")
            self._wait_for("document.querySelector('h1')?.textContent === '#Summer' && document.querySelectorAll('button.row').length === 1")
            self._press_bulk("#toast button", "UndoZ")
            self._undo_labels()
            self.assertEqual((mine()["scope"], mine().get("tags") or []), ("personal", []))
            ev("[...document.querySelectorAll('#menu .mi')].find(b => b.textContent.includes('Boat')).click()")
            self._press_bulk('[data-focus="scope-remove"]')
            self._wait_for("![...document.querySelectorAll('#menu .mi b')].some(b => b.textContent.includes('Boat'))")
            made = None
        finally:
            ev("document.querySelector('dialog[open]')?.close('cancel')")
            self.bridge.record_delete(saved["memory"], mine()["tips"])
            if made:
                self.bridge.scope_remove(made)

    def test_rc5_row_menu_uses_selection_and_restores_focus(self):
        ev = self.cdp.eval
        self._click_menu("Memories")
        self._press_bulk('[data-focus="mem-select"]')
        try:
            ev("""(() => {
                const [first, second] = document.querySelectorAll('.memory-check');
                first.click(); second.click(); second.focus();
                second.dispatchEvent(new KeyboardEvent('keydown', {key: 'F10', shiftKey: true, bubbles: true}));
            })()""")
            self._wait_for("document.querySelector('.row-menu')?.getAttribute('aria-label') === '2 selected'")
            self.assertEqual(ev("[...document.querySelectorAll('.row-menu button')].map(b => b.textContent)"), ["Remove", "Tags and scopes…"])
            ev("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true}))")
            self.assertEqual(ev("document.activeElement.textContent"), "Tags and scopes…")
            ev("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
            self.assertTrue(ev("document.activeElement.matches('.memory-check:checked')"))
            ev("""document.activeElement.dispatchEvent(new MouseEvent('contextmenu', {
                bubbles: true, cancelable: true, clientX: innerWidth - 1, clientY: innerHeight - 1
            }))""")
            self.assertTrue(ev("document.querySelector('.row-menu').getBoundingClientRect().right <= innerWidth"))
            self._press_bulk(".row-menu button", "Remove")
            self._wait_for("document.querySelector('#record-dialog[open] h2')?.textContent === 'Remove 2 memories?'")
        finally:
            ev("document.querySelector('#record-dialog[open] button[value=cancel]')?.click()")
            self._press_bulk('[data-focus="mem-done"]')

    def test_no_to_a_question_goes_back_to_the_text_box_even_if_it_was_drawn_again(self):
        self._click_menu("Memories")
        self._press_bulk("button.row:not(:has(.pill))")
        self._press_bulk('[data-focus="edit"]')
        try:
            self._wait_for("""(() => {  // the list that the menu asked for has arrived
                const box = document.getElementById('editor-input');
                if (window.lastBox !== box) { window.lastBox = box; window.lastBoxAt = performance.now(); }
                return performance.now() - window.lastBoxAt > 1000;
            })()""")
            self.cdp.eval("""(() => {
                document.getElementById('editor-input').focus();
                window.answered = recordConfirm('Sure?', '', 'Yes');
                const old = document.getElementById('editor-input');
                old.replaceWith(old.cloneNode(true));  // what a list that arrives late does
            })()""")
            self._press_bulk('#record-dialog[open] button[value=cancel]')
            self._wait_for("document.activeElement.id === 'editor-input'", timeout=5)
        finally:
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_back_asks_before_leaving_unsaved_text(self):
        ev = self.cdp.eval
        self._click_menu("Memories")
        self._press_bulk("button.row:not(:has(.pill))")
        self._press_bulk('[data-focus="edit"]')
        key = ev("Object.keys(sessionStorage).find(k => k.startsWith('aikb_drafts:'))")
        original = ev(f"sessionStorage.getItem({json.dumps(key)})")
        try:
            ev("""(() => {
                const ta = document.getElementById('editor-input');
                ta.focus(); ta.value = 'Unsaved navigation draft';
                ta.dispatchEvent(new Event('input', {bubbles: true}));
            })()""")
            self._window_history_key()
            self._wait_for("document.querySelector('#record-dialog[open] h2')?.textContent === 'Leave this edit?'")
            self._press_bulk('#record-dialog[open] button[value=cancel]')
            self._wait_for("document.activeElement.id === 'editor-input'")
            self._window_history_key()
            self._press_bulk('#record-dialog[open] button[value=confirm]')
            self._wait_for("!document.getElementById('editor-input') && Boolean(document.querySelector('#q'))")
            self._window_history_key(forward=True)
            self._wait_for("document.getElementById('editor-input')?.value === 'Unsaved navigation draft'")
        finally:
            if key is not None and original is not None:
                ev(f"sessionStorage.setItem({json.dumps(key)}, {json.dumps(original)})")
            else:
                ev("Object.keys(sessionStorage).filter(k => k.startsWith('aikb_drafts:')).forEach(k => sessionStorage.removeItem(k))")
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_a_question_only_gets_its_own_answer(self):
        self.assertEqual(self.cdp.eval("""(async () => {
            const press = value => document.querySelector('#record-dialog button[value=' + value + ']').click();
            const first = recordConfirm('First', '', 'Go'); press('cancel');
            const second = recordConfirm('Second', '', 'Go'); press('confirm');
            const third = recordConfirm('Third', '', 'Go');
            const early = await Promise.all([first, second]);
            press('cancel');
            return [...early, await third, document.getElementById('record-dialog').open];
        })()"""), [False, True, False, False])

    def test_rc5_side_buttons_and_mac_wheel_gesture(self):
        ev = self.cdp.eval
        self._need_notes()
        self._click_menu("Memories")
        self._click_menu("Notes")
        self._click_menu("Help and support")
        ev("document.body.dispatchEvent(new MouseEvent('mouseup', {button: 3, bubbles: true}))")
        self._wait_for("Boolean(document.getElementById('note-q'))")
        ev("document.body.dispatchEvent(new MouseEvent('mouseup', {button: 4, bubbles: true}))")
        self._wait_for("document.querySelector('.top h1')?.textContent === 'Help and support'")
        if not ev("/Mac/.test(navigator.platform)"):
            return
        ev("""(() => {
            const scroller = document.createElement('div');
            scroller.style.cssText = 'width:100px;overflow-x:auto';
            const content = document.createElement('div');
            content.style.cssText = 'width:300px;height:10px';
            scroller.append(content);
            document.body.append(scroller);
            window.rc5Wheel = target => target.dispatchEvent(new WheelEvent('wheel', {
                deltaX: -90, bubbles: true, cancelable: true,
            }));
            window.rc5Wheel(content);
            scroller.remove();
            // After the first gesture ends, two events from the next one cause a single Back.
            setTimeout(() => { window.rc5Wheel(document.body); window.rc5Wheel(document.body); }, 300);
        })()""")
        self.assertEqual(ev("document.querySelector('.top h1')?.textContent"), "Help and support")
        self._wait_for("Boolean(document.getElementById('note-q'))")
        self.assertNotEqual(ev("document.querySelector('.top h1')?.textContent"), "Memories")

    def test_rc5_buttons_wake_up_when_a_slow_action_on_another_screen_ends(self):
        ev = self.cdp.eval
        self.bridge.record_add("The slow boat is green", "personal")
        self.assertEqual(self.bridge.scope_add("Harbour")["status"], "ok")
        harbour = next(s for s in self.bridge.record_overview()["own_scopes"] if "harbour" in s)
        try:
            self.cdp.call("Page.reload")
            self._wait_ready()
            ev("""(() => {
                pywebview.api.record_delete_many = () => new Promise(done => {
                    window.releaseRemoval = () => done({ status: 'error', message: 'Not now' });
                });
            })()""")
            self._click_menu("Memories")
            self._press_bulk('[data-focus="mem-select"]')
            ev("[...document.querySelectorAll('.memory-check')].find(c => c.closest('.row, li, div').textContent.includes('slow boat')).click()")
            self._press_bulk("main button", "Remove")
            self._press_bulk("#record-dialog[open] button[value=confirm]", "Remove")
            self._wait_for("Boolean(window.releaseRemoval)")
            self._click_menu("Inbox")
            self._click_menu("Harbour")  # an empty scope, so it can be removed, but not during another action
            self._wait_for("document.querySelector('[data-focus=scope-remove]')?.disabled === true")
            self.assertTrue(ev("document.querySelector('[data-focus=scope-add]').disabled && document.querySelector('[data-focus=scope-rename]').disabled"))
            self._click_menu("Memories")
            self._press_bulk("button.row:not(:has(.pill))")
            self._wait_for("document.querySelector('main [data-focus=labels]')?.disabled === true")
            ev("(() => { window.keptScreen = document.querySelector('main').firstChild; window.releaseRemoval(); })()")
            self._wait_for("document.querySelector('main [data-focus=labels]')?.disabled === false")
            self.assertTrue(ev("window.keptScreen === document.querySelector('main').firstChild"))
            self._click_menu("Harbour")
            self._press_bulk("[data-focus=scope-remove]")
            self._wait_for("![...document.querySelectorAll('#menu .mi b')].some(b => b.textContent === 'Harbour')")
        finally:
            ev("(window.releaseRemoval?.(), delete pywebview.api.record_delete_many)")
            if harbour in self.bridge.record_overview()["own_scopes"]:
                self.bridge.scope_remove(harbour)
            for one in self.bridge.record_overview("slow boat")["memories"]:
                self.bridge.record_delete(one["memory"], one["tips"])
            self.cdp.call("Page.reload")
            self._wait_ready()

    def test_rc5_slow_note_reply_cannot_reopen_after_back(self):
        ev = self.cdp.eval
        self._need_notes()
        self._click_menu("Memories")
        self._click_menu("Notes")
        ev("""(() => {
            const api = pywebview.api, read = api.note_read;
            api.note_read = async path => {
                const result = await read(path);
                await new Promise(done => { window.releaseNoteReply = done; });
                window.noteReplyReleased = true;
                return result;
            };
        })()""")
        try:
            self._press_bulk(".note-folder-group button.row")
            self._wait_for("Boolean(window.releaseNoteReply)")
            self._window_history_key()
            self._wait_for("Boolean(document.getElementById('q'))")
            self._window_history_key(forward=True)
            self._wait_for("Boolean(document.getElementById('note-q'))")
            ev("window.releaseNoteReply()")
            self._wait_for("window.noteReplyReleased && Boolean(document.getElementById('note-q'))")
            self.assertFalse(ev("Boolean(document.querySelector('.note-read'))"))
        finally:
            ev("(window.releaseNoteReply?.(), delete pywebview.api.note_read)")

    def test_feedback_list_review_and_confirmation(self):
        self._click_menu("Notes")
        self._click_menu("Feedback")
        self._wait_for("document.querySelector('.body').textContent.includes('About: Notes')")
        self._type_window_field("#feedback-text", "Make notes easier to find")
        self._click_menu("Help and support")
        self._click_menu("Feedback")
        self.assertEqual(self.cdp.eval("document.querySelector('#feedback-text').value"), "Make notes easier to find")
        self._wait_for("document.querySelector('.body').textContent.includes('About: Notes')")

        def click(label):
            self._wait_for("""(() => {
                const button = [...document.querySelectorAll('.body button')].find(b =>
                    b.textContent.trim() === %s && !b.disabled && !b.closest('[hidden]'));
                if (!button) return false;
                button.click();
                return true;
            })()""" % json.dumps(label))

        click("Add to the list")
        self._wait_for("document.querySelector('.feedback-note')?.textContent === 'Make notes easier to find'")
        self.assertEqual(self.cdp.eval("document.querySelector('[data-menu-view=feedback] i').textContent"), "1")
        click("Edit")
        self._type_window_field("#feedback-edit", "Show the note list")
        click("Save changes")
        self._wait_for("document.querySelector('.feedback-note')?.textContent === 'Show the note list'")
        from aikb_app import feedback
        feedback.add("Make the menu easier to find", "idea", by="codex")
        self._wait_for("document.querySelector('[data-menu-view=feedback] i')?.textContent === '2'")
        self.assertIn("Codex", self.cdp.eval("document.querySelector('.body').textContent"))
        if os.environ.get("AIKB_TEST_PICTURES"):
            Path(os.environ["AIKB_TEST_PICTURES"], "feedback-list.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
        self.cdp.eval("document.querySelector('#feedback-all').click()")
        click("Send selected")
        self._wait_for("document.querySelector('#feedback-review')?.value.includes('Show the note list')")
        self.assertIn("Anyone can read this on GitHub. Check it for anything private.",
                      self.cdp.eval("document.querySelector('.body').textContent"))
        self.assertIn("2. Idea", self.cdp.eval("document.querySelector('#feedback-review').value"))
        if os.environ.get("AIKB_TEST_PICTURES"):
            Path(os.environ["AIKB_TEST_PICTURES"], "feedback-review.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot")["data"]))
        self._type_window_field("#feedback-review", "Reviewed feedback")
        with patch("aikb_app.feedback.webbrowser.open", return_value=True) as opened:
            click("Open on GitHub")
            self._wait_for("[...document.querySelectorAll('.body p')].some(p => p.textContent === 'Did you send it?' && !p.closest('[hidden]'))")
            self.assertIn("happened=Reviewed+feedback", opened.call_args.args[0])
            click("Not yet")
            self.assertEqual(len(self.bridge.feedback_list()["notes"]), 2)
            click("Open on GitHub")
            click("Yes, take them off the list")
        self._wait_for("document.querySelector('.body').textContent.includes('No feedback notes yet.')")
        self.assertEqual(self.bridge.feedback_list()["notes"], [])

    def test_zz_folder_settings_from_help_and_move_preview(self):
        self._click_menu("Help and support")
        self.cdp.eval("""document.querySelector('a[href="#your-aikb-folder"]').click()""")
        self._wait_for("document.querySelector('#your-aikb-folder h2')?.textContent === 'Your AIKB folder'")
        self.assertIn(str(self.ws), self.cdp.eval("document.querySelector('#your-aikb-folder').textContent"))
        self.assertIn("Show folder", self.cdp.eval("document.querySelector('#your-aikb-folder').textContent"))

        self.cdp.eval("document.getElementById('change-folder').click()")
        self.assertTrue(self.cdp.eval("document.querySelector('input[name=folder-choice]').checked"))
        try:
            self.backend.set_backup_dialogs(lambda *_a, **_kw: [str(self.home)])
            self.cdp.eval("document.getElementById('record-dialog-confirm').click()")
            self._wait_for("document.querySelector('#record-dialog[open] #record-dialog-confirm')?.textContent === 'Move it'")
            preview = self.cdp.eval("document.getElementById('record-dialog-text').textContent")
            self.assertIn(str(self.ws), preview)
            self.assertIn(str(self.home / self.ws.name), preview)
            self.assertTrue(self.ws.exists())
            target = str(self.home / self.ws.name)
            self.cdp.eval(f"""window.pywebview.api.folder_run = async () => ({{
                status: 'ok', path: {json.dumps(target)}, message: 'Reopen AIKB'
            }})""")
            self.cdp.eval("document.getElementById('record-dialog-confirm').click()")
            self._wait_for("Boolean(document.getElementById('close-aikb'))")
            completion = self.cdp.eval("document.getElementById('close-aikb').parentElement.textContent")
            self.assertIn(target, completion)
            self.assertIn("If you start AIKB or an assistant with a --workspace setting, change it there too.", completion)
        finally:
            self.backend.set_backup_dialogs(None)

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
        # the message comes first, then the list refreshes and gives the focus back
        self._wait_for("document.activeElement?.tagName !== 'BODY'", desc="focus on a useful control after Undo")

    def test_02_draft_preserved_across_esc_reload_and_underlying_change(self):
        self._click_menu("Memories")
        self._wait_for("Boolean(document.querySelector('button.row'))", desc="the list")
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
        self._wait_for("document.activeElement?.tagName !== 'BODY'", desc="Opening a memory should set keyboard focus")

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
        self._wait_for("Boolean(document.activeElement?.classList.contains('row'))", desc="focus on the row")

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
        overview = self.bridge.record_overview
        with patch.object(self.bridge, "record_overview", lambda *a: time.sleep(.5) or overview(*a)):  # the list comes late
            self._click_menu("Memories")
            ev("[...document.querySelectorAll('.top button')].find(b => b.textContent.includes('Add')).click()")
            self._wait_for("Boolean(document.getElementById('add-text'))")
            ev("window.sameBox = document.getElementById('add-text')")
            time.sleep(.9)
            self.assertTrue(ev("window.sameBox === document.getElementById('add-text')"))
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
        ev, box = self.cdp.eval, '#harnesses [data-assistant=\\"opencode\\"]'
        ev("""(window.realApi = pywebview.api, pywebview.api = new Proxy({}, {get: (_, m) => async (...a) => m === 'harness_list'
            ? {status: 'ok', harnesses: [{id: 'opencode', name: 'OpenCode', state: 'connected', can_connect: true, note: ''}]} : window.realApi[m](...a)}), 1)""")
        said = "Boolean(document.querySelector('[data-harness=opencode] .harness-access[data-no-access=yes]'))"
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
            ev("document.querySelector('[data-harness=opencode] .harness-access').open = true")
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

    def test_memory_source_opens_a_note_and_can_be_checked_again(self):
        path = self.ws / "browser-source.md"
        original = b"# Source note\nThe first wording.\n"
        path.write_bytes(original)
        source = dict(note=path.name, revision=hashlib.sha256(original).hexdigest())
        memory = memory_store.add(self.ws, "personal", "Keep a green sketchbook", source=source)
        previous = self.cdp.eval("document.querySelector('#menu [aria-current=page] b')?.textContent")
        ev = self.cdp.eval

        def open_memory():
            self._click_menu("Memories")
            self._wait_for("Boolean(document.getElementById('q'))")
            ev("""(() => {
                const q = document.getElementById('q');
                q.value = 'Keep a green sketchbook';
                q.dispatchEvent(new Event('input'));
            })()""")
            self._wait_for("""(() => {
                const row = [...document.querySelectorAll('.row-text')].find(
                    el => el.textContent === 'Keep a green sketchbook');
                if (!row) return false;
                row.click();
                return true;
            })()""")
            self._wait_for("document.querySelector('.read')?.textContent.includes('From: browser-source.md')")

        try:
            path.write_text("# Source note\nThe second wording.\n", encoding="utf-8")
            open_memory()
            self._wait_for("document.querySelector('.read')?.textContent.includes('Its note changed. Check it again.')")
            self._press_bulk(".read button", "Still right")
            self._wait_for("!document.querySelector('.read')?.textContent.includes('Its note changed. Check it again.')")
            self._press_bulk(".read button", "Open note")
            self._wait_for("document.querySelector('.body')?.textContent.includes('The second wording.')")
            path.unlink()
            open_memory()
            self._wait_for("document.querySelector('.read')?.textContent.includes('The original is no longer there.')")
        finally:
            path.unlink(missing_ok=True)
            detail = self.bridge.record_history(memory)
            if detail.get("value") is not None:
                self.bridge.record_delete(memory, detail["tips"])
            self._restore_bulk_window(previous, "aikb-memory-sort", ev("localStorage.getItem('aikb-memory-sort')"))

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
                self._press_bulk(".mem-selection button", "Tags and scopes…")
                self._wait_for("Boolean(document.querySelector('#record-dialog[open] .label-editor'))")
                self._tick("Personal")
                self._tick("Work")
                self._wait_for("document.getElementById('record-dialog-text').textContent.includes('of these.') || document.getElementById('record-dialog-text').textContent.includes('stays the same')")
                overview = self.bridge.get_overview
                with patch.object(self.bridge, "get_overview", lambda *a: time.sleep(1) or overview(*a)):  # a slow computer
                    self._press_bulk("#record-dialog[open] button[value=confirm]", "Save")
                    self._wait_for("document.getElementById('toast')?.textContent.includes('3 changed.')")
                    self.assertEqual({m["scope"] for m in self.bridge.record_overview("Bulk browser ink")["memories"]}, {"personal"})
                    self._press_bulk("#toast button", "UndoZ")  # while the list still refreshes
                self._undo_labels()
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
        self._press_edit(); write("Sweep the steps")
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
        self._press_edit(); write("Oil both gates")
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
        self._press_edit(); write("Lock both sheds"); press("Cancel")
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
        self._press_edit(); write("Buy rye bread"); press("Cancel")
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

    def _with_update_window(self, **options):
        from tests import window_demo

        cls = type(self)
        before = cls.demo_updates
        drafts = self.cdp.eval("Object.entries(sessionStorage).filter(([key]) => key.startsWith('aikb_drafts:'))")
        clear = "Object.keys(sessionStorage).filter(key => key.startsWith('aikb_drafts:')).forEach(key => sessionStorage.removeItem(key))"

        def restore():
            cls.demo_updates = before
            self.cdp.eval(clear)
            self.cdp.eval(json.dumps(drafts) + ".forEach(([key, value]) => sessionStorage.setItem(key, value))")
            self.cdp.call("Page.reload")
            self._wait_ready()

        self.addCleanup(restore)
        self.cdp.eval(clear)
        cls.demo_updates = window_demo.DemoUpdates(**options)
        self.cdp.call("Page.reload")
        self._wait_ready()
        return cls.demo_updates

    def _update_click(self, name):
        self._wait_for(f"""(() => {{
            const button = document.getElementById('updates-{name}');
            if (!button || button.hidden || button.disabled) return false;
            button.click();
            return true;
        }})()""")

    def test_update_offer_depends_on_install_capability(self):
        fake = self._with_update_window(newer=True)
        self._click_menu("Help and support")
        self._wait_for("document.querySelector('#updates-open:not([hidden])')?.textContent === 'Open the download page'")
        self.assertTrue(self.cdp.eval("document.getElementById('updates-install').hidden"))
        fake.can_install = True
        self._update_click("look")
        self._wait_for("document.querySelector('#updates-install:not([hidden])')?.textContent === 'Update now'")
        self.assertEqual(self.cdp.eval("document.querySelector('#updates-open:not([hidden])')?.textContent"), "What's new")
        self.assertIn("download it, close, and open again", self.cdp.eval("document.getElementById('updates-answer').textContent"))

    def test_update_progress_then_automatic_restart(self):
        fake = self._with_update_window(can_install=True, newer=True)
        self._click_menu("Help and support")
        self._update_click("install")
        self._wait_for("document.querySelector('#updates-progress:not([hidden])')?.value === 34000000")
        self.assertEqual(self.cdp.eval("document.getElementById('updates-progress-label').textContent"),
                         "Downloading AIKB 9.0.0: 34 of 120 MB")
        fake.job = dict(step="check")
        self._wait_for("document.getElementById('updates-answer')?.textContent === 'Checking the download'")
        fake.job = dict(step="ready")
        self._wait_for("Boolean(document.querySelector('#updates-restart:disabled'))")
        self.assertTrue(fake.restarted.wait(5))
        self.assertEqual(fake.calls.count("updates_install_restart"), 1)

    def test_update_restart_asks_before_losing_unsaved_memory(self):
        fake = self._with_update_window(can_install=True, newer=True)
        self._click_menu("Help and support")
        self._update_click("install")
        self._wait_for("document.getElementById('updates-progress')?.value === 34000000")
        self._click_menu("Memories")
        self._press_bulk("[data-focus=add-btn]")
        self._wait_for("Boolean(document.getElementById('add-text'))")
        self.cdp.eval("""(() => {
            const box = document.getElementById('add-text');
            box.value = 'Unsaved memory for the updater test';
            box.dispatchEvent(new Event('input'));
        })()""")
        fake.job = dict(step="ready")
        self._click_menu("Help and support")
        self._wait_for("!(document.getElementById('updates-restart')?.hidden ?? true)")
        self.assertIn("AIKB will close and reopen" if os.name == "nt" else "AIKB closes and opens again",
                      self.cdp.eval("document.getElementById('updates-answer').textContent"))
        self.assertNotIn("updates_install_restart", fake.calls)
        self._update_click("restart")
        self._wait_for("Boolean(document.querySelector('#record-dialog[open]'))")
        self.assertIn("will be lost", self.cdp.eval("document.getElementById('record-dialog-text').textContent"))
        self.cdp.eval("document.getElementById('record-dialog').close('cancel')")
        self._wait_for("!document.querySelector('#record-dialog[open]')")
        self.assertNotIn("updates_install_restart", fake.calls)
        fake.restart_error = "The helper could not start."
        self._update_click("restart")
        self._wait_for("Boolean(document.querySelector('#record-dialog[open]'))")
        self.cdp.eval("document.getElementById('record-dialog-confirm').click()")
        self._wait_for("document.getElementById('updates-answer')?.textContent === 'The helper could not start.'")
        self.assertTrue(self.cdp.eval("Boolean(document.querySelector('#updates-restart:not([disabled], [hidden])'))"))

    def test_update_waits_for_assistants_at_work(self):
        fake = self._with_update_window(can_install=True, newer=True)
        fake.in_use = ["Claude Code"]
        self._click_menu("Help and support")
        self._update_click("install")
        self._wait_for("document.getElementById('updates-progress')?.value === 34000000")
        fake.job = dict(step="ready")
        self._wait_for("document.getElementById('updates-answer')?.textContent === "
                       "'Claude Code is using AIKB right now. AIKB updates when it is finished.'")
        self.assertEqual(self.cdp.eval("document.getElementById('updates-restart').textContent"), "Update now anyway")
        polls = fake.calls.count("updates_install_state")
        deadline = time.monotonic() + 8
        while fake.calls.count("updates_install_state") == polls and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertGreater(fake.calls.count("updates_install_state"), polls)
        self.assertNotIn("updates_install_restart", fake.calls)
        fake.in_use = []
        self.assertTrue(fake.restarted.wait(8))
        self.assertEqual(fake.calls.count("updates_install_restart"), 1)

    def test_update_need_not_wait_for_assistants(self):
        fake = self._with_update_window(can_install=True, newer=True)
        fake.in_use = ["Claude Code", "Codex"]
        self._update_click_from_help()
        fake.job = dict(step="ready")
        self._wait_for("document.getElementById('updates-answer')?.textContent === "
                       "'Claude Code and Codex are using AIKB right now. AIKB updates when they are finished.'")
        self.assertNotIn("updates_install_restart", fake.calls)
        self._update_click("cancel")
        self._wait_for("document.getElementById('updates-answer')?.textContent === 'The update was cancelled.'")
        time.sleep(3.3)
        self.assertNotIn("updates_install_restart", fake.calls)
        self._update_click("install")
        self._wait_for("document.getElementById('updates-progress-label')?.textContent.includes('34 of 120')")
        self._wait_for("document.getElementById('updates-progress')?.hidden === false")
        fake.job = dict(step="ready")
        self._wait_for("document.getElementById('updates-restart')?.textContent === 'Update now anyway'")
        self._update_click("restart")
        self.assertTrue(fake.restarted.wait(5))

    def _update_click_from_help(self):
        self._click_menu("Help and support")
        self._update_click("install")
        self._wait_for("document.getElementById('updates-progress')?.value === 34000000")

    def test_update_error_and_cancel_allow_retry(self):
        fake = self._with_update_window(can_install=True, newer=True)
        self._click_menu("Help and support")
        self._update_click("install")
        self._wait_for("document.getElementById('updates-progress')?.value === 34000000")
        fake.job = dict(step="error", message="The download could not be checked.")
        self._wait_for("document.getElementById('updates-answer')?.textContent === 'The download could not be checked.'")
        self.assertEqual(self.cdp.eval("document.querySelector('#updates-open:not([hidden])')?.textContent"), "Open the download page")
        self._update_click("install")
        self._update_click("cancel")
        self._wait_for("document.getElementById('updates-answer')?.textContent === 'The update was cancelled.'")
        self.assertTrue(self.cdp.eval("Boolean(document.querySelector('#updates-install:not([hidden])'))"))
        self.assertEqual(self.cdp.eval("document.querySelector('#updates-open:not([hidden])')?.textContent"), "Open the download page")

    def test_update_progress_keeps_running_away_from_help(self):
        fake = self._with_update_window(can_install=True, newer=True)
        self._click_menu("Help and support")
        self._update_click("install")
        self._wait_for("document.getElementById('updates-progress')?.value === 34000000")
        self._click_menu("Settings")
        fake.job = dict(step="download", done=56_000_000, total=0)
        polls = fake.calls.count("updates_install_state")
        deadline = time.monotonic() + 5
        while fake.calls.count("updates_install_state") == polls and time.monotonic() < deadline:
            time.sleep(.05)
        self.assertGreater(fake.calls.count("updates_install_state"), polls)
        self._click_menu("Help and support")
        self._wait_for("document.querySelector('#updates-progress-label:not([hidden])')?.textContent === 'Downloading AIKB 9.0.0: 56 MB'")
        self.assertFalse(self.cdp.eval("document.getElementById('updates-progress').hasAttribute('value')"))
        self._update_click("cancel")
        self._wait_for("document.getElementById('updates-answer')?.textContent === 'The update was cancelled.'")
        polls = fake.calls.count("updates_install_state")
        time.sleep(.65)
        self.assertEqual(fake.calls.count("updates_install_state"), polls)

    def test_update_result_toast_once_per_window(self):
        from aikb_app import VERSION

        for result, words in (
            ("updated", f"AIKB was updated to {VERSION}. Restart Claude, Codex and your other assistants so they use it too."),
            ("failed", f"AIKB could not install the update. You still have {VERSION}."),
        ):
            with self.subTest(result=result):
                fake = self._with_update_window(result=result)
                self._wait_for(f"document.querySelector('#toast:not([hidden]) span')?.textContent === {json.dumps(words)}")
                self.cdp.eval("document.getElementById('toast').hidden = true")
                asked = fake.calls.count("updates_install_state")  # the page before the reload may have asked too
                self._click_menu("Help and support")
                self._click_menu("Settings")
                self.assertTrue(self.cdp.eval("document.getElementById('toast').hidden"))
                self.assertEqual(fake.calls.count("updates_install_state"), asked)

    def test_restart_notice_updates_and_can_be_dismissed(self):
        from aikb_app import restart_hint
        computer = self.backend.computer
        hints = patch.object(restart_hint, "_folder", return_value=self.home / "test-restart-hints")
        hints.start()
        self.addCleanup(hints.stop)
        restart_hint.changed(computer, "opencode")
        restart_hint.changed(computer, "codex")
        self._click_menu("Memories")
        self._wait_for("document.querySelector('[data-restart]')?.textContent.includes('Restart Codex and OpenCode to finish')")
        restart_hint.clear(None, "codex", started=time.time_ns())
        self._wait_for("document.querySelector('[data-restart]')?.textContent.includes('Restart OpenCode to finish')")
        self._click_menu("Assistants")
        row = """document.querySelector('[data-restart="opencode"]')"""
        self._wait_for(row + "?.textContent.includes('Restart OpenCode to finish')")
        self.cdp.eval(row + ".querySelector('button').click()")
        self._wait_for(row + "?.textContent === ''")
        self.assertEqual(self.backend.restart_hints()["waiting"], [])

    def test_every_screen_can_be_scrolled_to_its_end_in_a_small_window(self):
        from aikb_app import harnesses, restart_hint
        computer = self.backend.computer
        h = harnesses.BY_ID["claude-code"]
        mcp = computer.file(h)
        mcp.write_text(harnesses.snippet(h, computer.command(h.id)), encoding="utf-8")
        self.addCleanup(mcp.unlink, missing_ok=True)

        hints = patch.object(restart_hint, "_folder", return_value=self.home / "test-scroll-hints")
        hints.start()
        self.addCleanup(hints.stop)

        def leave():
            self.bridge.told_save(h.id, "")
            self.cdp.call("Emulation.clearDeviceMetricsOverride")
            self.cdp.call("Page.reload")
            self._wait_ready()
        self.addCleanup(leave)
        self.cdp.call("Emulation.setDeviceMetricsOverride", {"width": 960, "height": 420, "deviceScaleFactor": 1, "mobile": False})

        def fits(what):  # whatever sticks out of <main> is cut off, with no way to reach it
            over = self.cdp.eval("(m => m.scrollHeight - m.clientHeight)(document.querySelector('main'))")
            self.assertLessEqual(over, 1, what)

        for label in self.cdp.eval("[...document.querySelectorAll('#menu button.mi b')].map(b => b.textContent.trim()).filter(t => t !== 'AIKB')"):
            self._click_menu(label)
            fits(label)
        self._open_add_labels()
        fits("Add memory")
        self._click_menu("Assistants")
        self._wait_for("Boolean(document.querySelector('[data-harness=\"claude-code\"] .pill'))")
        self.cdp.eval("document.getElementById('told-open').click()")
        self._wait_for("Boolean(document.querySelector('.told-tabs'))")
        fits("What your assistants are told")
        self.cdp.eval("[...document.querySelectorAll('.told-tabs button')].find(b => b.textContent === 'Claude Code').click()")
        self._wait_for("document.querySelectorAll('.told-step').length === 4")
        fits("What Claude Code is told")
        last = "document.querySelector('.told-step:last-child').getBoundingClientRect().bottom <= innerHeight"
        self.assertFalse(self.cdp.eval(last))
        self.cdp.call("Input.dispatchMouseEvent", {"type": "mouseWheel", "x": 600, "y": 300, "deltaX": 0, "deltaY": 20000})
        self._wait_for(last, timeout=10)
        # Saving words keeps the place
        self.cdp.eval("document.querySelector('.body').scrollTop = 120")
        self._type_window_field("#told-words", "Answer in plain words.")
        self.cdp.eval("(window.oldTold = document.querySelector('.told'), [...document.querySelectorAll('.told button')].find(b => b.textContent === 'Save').click())")
        self._wait_for("document.querySelector('.told') !== window.oldTold")
        self.assertEqual(self.cdp.eval("document.querySelector('.body').scrollTop"), 120)
        self.assertEqual(self.cdp.eval("document.activeElement.id"), "told-words")

    def test_what_assistants_send_shows_up_by_itself(self):
        from aikb_app import note_memories
        ev, service = self.cdp.eval, self.backend.m1
        grants = memory_store.read_grants(service)
        self.addCleanup(self.backend.set_capture_paused, service._read_meta().get("capture_paused", False))
        self.backend.set_capture_paused(False)
        self.backend.set_assistant_access("codex", "read-write", ["work"], None)
        words = ["News one arrives alone", "News two waits for the pen", "News three comes last"]
        path = "work/arrives-alone.md"
        (self.ws / path).write_text("# Alone\nThe kiln is hot on Fridays.\n", encoding="utf-8")
        suggest = lambda text: self.assertFalse(inbox.propose(service, "codex", "work", text, "news")[1])

        def leave():
            for key, job in note_memories._state(memory_store._store(self.ws))["jobs"].items():
                if job["path"] == path:
                    self.bridge.note_memory_decide(key, "skip")
            (self.ws / path).unlink(missing_ok=True)
            for row in inbox.waiting(service):
                if row.get("text") in words:
                    (memory_store.local_dir(self.ws) / "inbox" / (row["id"] + ".json")).unlink()
            service._save_grants(grants)
            self.cdp.call("Page.reload")
            self._wait_ready()
        self.addCleanup(leave)

        mark = self.bridge.whats_new()["mark"]
        self.bridge.get_overview()
        self.bridge.note_list()
        self.assertEqual(self.bridge.whats_new()["mark"], mark)  # looking is not news
        self.cdp.call("Page.reload")
        self._wait_ready()
        count = "Number([...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Inbox')).textContent.replace(/\\D/g, '') || 0)"
        self._click_menu("Inbox")
        before = ev(count)
        front = ev("document.querySelector('.body').innerText")
        suggest(words[0])
        self._wait_for(f"{count} === {before + 1}", timeout=15)
        if before:
            self.assertEqual(ev("document.querySelector('.body').innerText"), front)  # the one being read stays in front

        # A suggestion that takes the place of another one does not get its pressed button
        ev("document.querySelector('main [data-focus=\"primary\"]').focus()")
        kept = [(p, p.read_bytes()) for p in (memory_store.local_dir(self.ws) / "inbox").glob("*.json")]
        for p, _ in kept:
            p.unlink()
        self._wait_for("document.querySelector('.body').innerText.includes('Nothing is waiting')", timeout=15)
        ev("document.querySelector('main [data-focus=\"primary\"]').focus()")
        for p, raw in kept:
            p.write_bytes(raw)
        self._wait_for(f"{count} === {before + 1}", timeout=15)
        self.assertEqual(ev("document.activeElement.tagName"), "BODY")

        # Nothing moves while someone writes
        self._click_menu("Memories")
        self._press_bulk('[data-focus="add-btn"]')
        ev("(window.addPage = document.querySelector('.body'), true)")
        suggest(words[1])
        time.sleep(4)
        self.assertTrue(ev("document.querySelector('.body') === window.addPage"))

        self._click_menu("Memories")
        self._press_bulk("main button", "Show deleted")
        self._wait_for(f"{count} === {before + 2}", timeout=15)
        self._press_bulk("main button", "Showing deleted")
        self._press_bulk("#menu button", "Work")  # one scope's list was open last
        suggest(words[2])
        self._wait_for("document.querySelector('.top h1').textContent === 'Work'")
        self._click_menu("Notes")
        self._wait_for(f"{count} === {before + 3}", timeout=15)
        self.assertEqual(self.bridge.note_memory_queue([path])["count"], 1)
        self._wait_for("document.getElementById('note-conversion')?.textContent.includes('waiting')", timeout=15)
        ev("[...document.querySelectorAll('#note-conversion summary')].find(s => s.textContent === 'Show the prompt').click()")
        note = note_memories.next_note(service, "codex", note_memories._state(memory_store._store(self.ws))["request"])
        self._wait_for("document.getElementById('note-conversion').textContent.includes('handed to an assistant')", timeout=15)
        self.assertTrue(ev("[...document.querySelectorAll('#note-conversion details')].find(d => d.textContent.includes('Show the prompt')).open"))
        self.assertFalse(note_memories.submit(service, "codex", note["id"], [
            dict(text="The kiln is hot on Fridays.", topic="kiln", section=note["sections"][0]["section"])])[1])
        self._wait_for("document.getElementById('note-conversion').textContent.includes('ready for review')", timeout=15)

    def test_claude_permission_requires_a_click_and_can_be_removed(self):
        from aikb_app import tool_permission, harnesses
        computer = self.backend.computer
        h = harnesses.BY_ID["claude-code"]
        mcp = computer.file(h)
        mcp.write_text(harnesses.snippet(h, computer.command(h.id)), encoding="utf-8")
        self.addCleanup(mcp.unlink, missing_ok=True)
        settings = computer.file(tool_permission.SETTINGS["claude-code"][0])
        self.addCleanup(settings.unlink, missing_ok=True)
        self._click_menu("Memories")
        self._click_menu("Assistants")
        row = """document.querySelector('[data-harness="claude-code"]')"""
        stop = f"[...({row}?.querySelectorAll('button') || [])].find(b => b.textContent === 'Stop asking for AIKB')"
        self._wait_for(f"Boolean({stop})")
        self.assertFalse(settings.exists())
        self.cdp.eval(f"({stop}).click()")
        details = row + "?.querySelector('details.harness-line')"
        self._wait_for(details + "?.textContent.includes('Claude Code can use AIKB without asking')")
        self.assertFalse(self.cdp.eval(details + ".open"))
        self.assertEqual(json.loads(settings.read_bytes())["permissions"]["allow"], [tool_permission.SETTINGS["claude-code"][1]])
        self.cdp.eval(details + ".querySelector('summary').click()")
        self.cdp.eval(details + ".querySelector('button').click()")
        self._wait_for(f"Boolean({stop})")
        self.assertEqual(json.loads(settings.read_bytes())["permissions"]["allow"], [])

    def test_connection_permission_checkbox_starts_checked_and_can_be_unticked(self):
        from aikb_app import harnesses, tool_permission
        computer = self.backend.computer
        h = harnesses.BY_ID["claude-code"]
        mcp = computer.file(h)
        settings = computer.file(tool_permission.SETTINGS[h.id][0])
        self.addCleanup(mcp.unlink, missing_ok=True)
        self.addCleanup(settings.unlink, missing_ok=True)

        def save_connection(app, _args):
            mcp.write_text(harnesses.snippet(app, computer.command(app.id)), encoding="utf-8")

        with patch.object(computer, "program", side_effect=lambda app: app.program if app == h else None), \
                patch.object(computer, "run", side_effect=save_connection):
            self._click_menu("Memories")
            self._click_menu("Assistants")
            row = """document.querySelector('[data-harness="claude-code"]')"""
            connect = f"[...({row}?.querySelectorAll('button') || [])].find(b => b.textContent === 'Connect')"
            self._wait_for(f"Boolean({connect})")  # the list from before may still be there for a moment
            self.cdp.eval(f"({connect}).click()")
            panel = row + ".querySelector('.harness-panel')"
            check = panel + "?.querySelector(':scope > label input')"
            self._wait_for(check + "?.checked")
            self.assertIn(str(mcp), self.cdp.eval(panel + ".textContent"))
            self.assertIn(str(settings), self.cdp.eval(panel + ".textContent"))
            self.assertEqual(self.cdp.eval(panel + ".querySelectorAll('details:not([open]) pre').length"), 2)
            self.cdp.eval(check + ".click()")
            self.cdp.eval(panel + ".querySelector('button.go').click()")
            self._wait_for(row + "?.querySelector('.pill').textContent === 'Connected'")
            self.assertFalse(settings.exists())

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
        self.cdp.eval("document.querySelector('[data-assistant=\"antigravity\"] select').dispatchEvent(new Event('change', { bubbles: true }))")
        press(row, "Connect")
        wait("document.querySelector('%s pre')?.textContent.includes('aikb')" % row)
        self.assertNotIn("aikb", opencode.read_text(encoding="utf-8"))  # looking changes nothing
        self.assertEqual(self.cdp.eval(choice), "read-only")  # nor does it lose a choice not saved yet
        self.cdp.eval("document.querySelector('[data-assistant=\"antigravity\"] select').dispatchEvent(new Event('change'))")
        self.cdp.eval("document.querySelector('[data-assistant=\"antigravity\"] input[type=checkbox]').click()")
        self.cdp.eval("""(() => {
            const search = document.getElementById('test-query');
            search.value = 'draft search';
            search.dispatchEvent(new Event('input'));
            search.focus();
            search.setSelectionRange(2, 5);
            [...document.querySelectorAll('[data-harness=opencode] button')]
                .find(b => b.textContent === 'Add to OpenCode').click();
        })()""")
        wait(pill + " === 'Connected'")
        self.assertEqual(self.cdp.eval("""(() => {
            const search = document.getElementById('test-query');
            return [document.activeElement === search, search.value, search.selectionStart, search.selectionEnd];
        })()"""), [True, "draft search", 2, 5])
        self.assertFalse(self.cdp.eval("document.querySelector(" + json.dumps(row) + ").textContent.includes('Stop asking for AIKB')"))
        # The access editor is already expanded in the connected row.
        if os.environ.get("AIKB_TEST_PICTURES"):
            Path(os.environ["AIKB_TEST_PICTURES"], "access.png").write_bytes(__import__("base64").b64decode(self.cdp.call("Page.captureScreenshot", {"captureBeyondViewport": True})["data"]))
        self.assertTrue(self.cdp.eval("document.querySelector('[data-harness=opencode] .harness-access').open"))
        self.assertEqual(self.cdp.eval("document.querySelectorAll('[data-assistant=opencode]').length"), 1)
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
        def written(words):  # the button is also disabled while it saves, so look at the file
            for _ in range(100):
                if words in own.read_text(encoding="utf-8"):
                    return
                time.sleep(0.05)
            self.fail(words)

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
        wait("document.querySelector('#told-words')?.value.startsWith('<b>') && document.querySelector('.told .btn.go').disabled && !document.querySelector('[data-focus=scope-add]').disabled")
        written("Say when you looked")
        picture("told-app")
        own.write_text("Mine.\n", encoding="utf-8")
        press(".told-tabs", "All assistants")
        wait("document.querySelector('.told').textContent.includes('Save them again') && !document.querySelector('.told .btn.go').disabled")
        press(".told-tabs", "Antigravity")
        wait("document.querySelectorAll('.told-step').length === 4")
        wait("document.querySelector('.told').textContent.includes('Save them again') && !document.querySelector('.told .btn.go').disabled")
        press("#main", "Save")
        wait("document.querySelector('.told .btn.go').disabled && !document.querySelector('[data-focus=scope-add]').disabled")
        written("Say when you looked")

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
        wait("document.querySelector('.told .btn.go').disabled && !document.querySelector('[data-focus=scope-add]').disabled")
        written("Retry these words.")
        press(".told-tabs", "All assistants")
        wait("document.querySelector('#told-words')?.value === 'Keep answers short.'")
        write("")
        press("#main", "Save")
        wait("document.querySelector('#told-words')?.value === '' && document.querySelector('.told .btn.go').disabled && !document.querySelector('[data-focus=scope-add]').disabled")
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

    def _open_opencode_connection_panel(self):
        path = self.home / ".config/opencode/opencode.json"
        self.addCleanup(path.write_bytes, path.read_bytes())
        self._click_menu("Memories")
        self._click_menu("Assistants")
        row = "document.querySelector('[data-harness=opencode]')"
        connect = f"[...({row}?.querySelectorAll('button') || [])].find(b => b.textContent === 'Connect')"
        self._wait_for(f"Boolean({connect})")
        self.cdp.eval(f"({connect}).click()")
        panel = row + "?.querySelector('.harness-panel')"
        self._wait_for(f"Boolean({panel}?.querySelector('.harness-access-choice select'))")
        self.assertEqual(self.cdp.eval(panel + ".querySelector('select').value"), "read-write")
        self.assertFalse(self.cdp.eval(panel + ".querySelector('.harness-access-choice input:checked') !== null"))
        return row, panel

    def test_05_connect_panel_empty_gives_no_access_and_opens_the_editor(self):
        row, panel = self._open_opencode_connection_panel()
        before = self.backend.m1.get_grants()["assistants"].get("opencode")
        self.cdp.eval(panel + ".querySelector('button.go').click()")
        self._wait_for(row + "?.querySelector('.harness-access[open] [data-assistant=opencode]') !== null && "
                       + row + "?.querySelector('.harness-access[open]')?.innerText.includes('OpenCode cannot read your memories or notes yet.')")
        self.assertEqual(self.backend.m1.get_grants()["assistants"].get("opencode"), before)
        self.assertEqual(self.cdp.eval("document.querySelectorAll('[data-assistant=opencode]').length"), 1)

    def test_05_connect_panel_scope_gives_exactly_that_access_in_one_click(self):
        row, panel = self._open_opencode_connection_panel()
        self.addCleanup(self.backend.disconnect_assistant, "opencode")
        self.cdp.eval(f"""[...{panel}.querySelectorAll('.check-inline')]
            .find(l => l.textContent === 'Work').querySelector('input').click()""")
        self.cdp.eval(panel + ".querySelector('button.go').click()")
        details = row + "?.querySelector('.harness-access')"
        self._wait_for(details + "?.querySelector('summary').textContent === 'What it may see: Read and suggest (Work)'")
        self.assertFalse(self.cdp.eval(details + ".open"))
        self.assertEqual(self.cdp.eval("document.querySelectorAll('[data-assistant=opencode]').length"), 1)
        grant = self.backend.m1.get_grants()["assistants"]["opencode"]
        self.assertEqual((grant["mode"], grant["domains"]), ("read-write", ["work"]))
        self.cdp.eval(f"""(() => {{
            const editor = {details};
            editor.open = true;
            [...editor.querySelectorAll('button')].find(b => b.textContent === 'Remove access').click();
        }})()""")
        self._wait_for(details + "?.dataset.noAccess === 'yes'")

    def _open_antigravity_connection_panel(self, reconnect=False):
        from aikb_app import always_line, harnesses, tool_permission
        computer = self.backend.computer
        h = harnesses.BY_ID["antigravity"]
        mcp = computer.file(h)
        permission = computer.file(tool_permission.SETTINGS[h.id][0])
        instructions = computer.file(always_line._place(h))
        for path in (mcp, permission, instructions):
            if path.exists():
                self.addCleanup(path.write_bytes, path.read_bytes())
                path.unlink()
            else:
                self.addCleanup(path.unlink, missing_ok=True)
        mcp.parent.mkdir(parents=True, exist_ok=True)
        mcp.write_text("{}", encoding="utf-8")
        old = self.backend.m1.get_grants()["assistants"].get(h.id)
        if old:
            self.addCleanup(self.backend.set_assistant_access, h.id, old["mode"], old["domains"], old.get("projects"))
        self.backend.disconnect_assistant(h.id)
        self.addCleanup(self.backend.disconnect_assistant, h.id)
        if reconnect:
            previous = [*computer.command(h.id), "--old-command"]
            mcp.write_text(harnesses.snippet(h, previous), encoding="utf-8")
            before = computer.before
            old_command = patch.object(computer, "before", side_effect=lambda aid: previous if aid == h.id else before(aid))
            old_command.start()
            self.addCleanup(old_command.stop)
            self.backend.set_assistant_access(h.id, "read-only", ["work"], None)

        program = computer.program
        def save_connection(app, _args):
            mcp.write_text(harnesses.snippet(app, computer.command(app.id)), encoding="utf-8")
        for mock in (patch.object(computer, "program", side_effect=lambda app: h.program if app == h else program(app)),
                     patch.object(computer, "run", side_effect=save_connection)):
            mock.start()
            self.addCleanup(mock.stop)
        self.cdp.call("Page.reload")  # the window has not heard of the access taken away above
        self._wait_for("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self._click_menu("Memories")
        self._click_menu("Assistants")
        row = "document.querySelector('[data-harness=antigravity]')"
        action = "Reconnect" if reconnect else "Connect"
        connect = row + f"?.querySelector('button[aria-label=\"{action} Antigravity\"]')"
        self._wait_for(f"Boolean({connect})")
        self.cdp.eval(connect + ".click()")
        panel = row + "?.querySelector('.harness-panel')"
        self._wait_for(f"Boolean({panel}?.querySelector('button.go'))")
        return row, panel, mcp, permission, instructions

    def test_05_reconnect_has_one_access_picker_and_can_revoke_after_a_retry(self):
        row, panel, mcp, _, _ = self._open_antigravity_connection_panel(reconnect=True)
        self.assertTrue(self.cdp.eval(row + ".querySelector('.harness-access') === null"))
        self.assertEqual(self.cdp.eval(panel + ".querySelector('select').value"), "read-only")
        self.assertEqual(self.cdp.eval(panel + ".querySelector('.check-inline input:checked').parentElement.textContent"), "Work")
        self.cdp.eval(f"""(() => {{
            window.stalePanel = {panel};
            const mode = stalePanel.querySelector('select');
            mode.value = 'none';
            mode.dispatchEvent(new Event('change'));
        }})()""")
        mcp.write_bytes(mcp.read_bytes() + b"\n")
        self.cdp.eval(panel + ".querySelector('button.go').click()")
        self._wait_for(f"!window.stalePanel.isConnected && Boolean({panel}?.contains(document.activeElement))")
        self.assertEqual(self.cdp.eval(panel + ".querySelector('select').value"), "none")
        self.cdp.eval(panel + ".querySelector('button.go').click()")
        self._wait_for(row + "?.querySelector('.harness-access')?.dataset.noAccess === 'yes'")
        self.assertEqual(self.backend.m1.get_grants()["assistants"]["antigravity"]["mode"], "none")

    def test_05_reconnect_with_every_scope_cleared_revokes_access(self):
        row, panel, _, _, _ = self._open_antigravity_connection_panel(reconnect=True)
        self.cdp.eval(panel + ".querySelector('.harness-access-choice input:checked').click()")
        self.cdp.eval(panel + ".querySelector('button.go').click()")
        self._wait_for(row + "?.querySelector('.harness-access')?.dataset.noAccess === 'yes'")
        grant = self.backend.m1.get_grants()["assistants"]["antigravity"]
        self.assertEqual((grant["mode"], grant["domains"]), ("none", []))

    def test_05_reconnect_reports_failed_access_removal(self):
        row, panel, _, _, _ = self._open_antigravity_connection_panel(reconnect=True)
        self.cdp.eval(panel + ".querySelector('.harness-access-choice input:checked').click()")
        with patch.object(self.backend, "disconnect_assistant", return_value={"status": "error"}) as revoke:
            self.cdp.eval(panel + ".querySelector('button.go').click()")
            self._wait_for(f"!{panel} && document.querySelector('#toast').textContent.includes('could not remove its access')")
            revoke.assert_called_once_with("antigravity")
        self.assertEqual(self.backend.m1.get_grants()["assistants"]["antigravity"]["mode"], "read-only")

    def test_05_antigravity_connects_with_everything_in_one_click(self):
        from aikb_app import always_line
        row, panel, _, permission, instructions = self._open_antigravity_connection_panel()
        self.assertEqual(self.cdp.eval(panel + ".querySelectorAll(':scope > label input:checked').length"), 2)
        self.assertTrue(self.cdp.eval(f"""[...{panel}.querySelectorAll('details:not([open]) pre')]
            .some(pre => pre.textContent === {json.dumps(always_line.LINE)})"""))
        self.cdp.eval(f"""(() => {{
            const mode = {panel}.querySelector('select');
            mode.value = 'read-write';
            mode.dispatchEvent(new Event('change'));
            [...{panel}.querySelectorAll('.check-inline')]
                .find(l => l.textContent === 'Work').querySelector('input').click();
        }})()""")
        self.cdp.eval(panel + ".querySelector('button.go').click()")
        self._wait_for(row + "?.querySelector('.harness-access summary')?.textContent.endsWith('(Work)')")
        self.assertEqual(json.loads(permission.read_bytes())["permissions"]["allow"], ["mcp(aikb/*)"])
        self.assertIn(always_line.LINE, instructions.read_text(encoding="utf-8").splitlines())
        self.assertEqual(self.backend.m1.get_grants()["assistants"]["antigravity"]["domains"], ["work"])
        self.assertIn("Antigravity is connected. Restart it to finish.", self.cdp.eval("document.querySelector('#toast').textContent"))
        self.cdp.call("Page.reload")  # the next test starts from the access given here
        self._wait_ready()

    def test_05_stale_connect_preview_keeps_all_choices(self):
        row, panel, mcp, permission, instructions = self._open_antigravity_connection_panel()
        self.cdp.eval(f"""(() => {{
            window.stalePanel = {panel};
            const mode = stalePanel.querySelector('select');
            mode.value = 'read-only';
            mode.dispatchEvent(new Event('change'));
            [...stalePanel.querySelectorAll(':scope > label input')].forEach(input => input.click());
            [...stalePanel.querySelectorAll('.check-inline')]
                .find(l => l.textContent === 'Work').querySelector('input').click();
        }})()""")
        mcp.write_text('{"changed": true}', encoding="utf-8")
        self.cdp.eval(panel + ".querySelector('button.go').click()")
        self._wait_for(f"Boolean({panel}?.querySelector('button.go')) && !window.stalePanel.isConnected")
        self.assertEqual(self.cdp.eval(panel + ".querySelector('select').value"), "read-only")
        self.assertEqual(self.cdp.eval(panel + ".querySelectorAll(':scope > label input:checked').length"), 0)
        self.assertEqual(self.cdp.eval(f"[...{panel}.querySelectorAll('.check-inline input:checked')].map(i => i.parentElement.textContent)"), ["Work"])
        grant = self.backend.m1.get_grants()["assistants"]["antigravity"]
        self.assertEqual((grant["mode"], grant["domains"]), ("none", []))
        self.assertFalse(permission.exists())
        self.assertFalse(instructions.exists())
        self.cdp.eval(panel + ".querySelector('button.go').click()")
        self._wait_for(row + "?.querySelector('.harness-access summary')?.textContent.endsWith('Read only (Work)')")
        self.assertFalse(permission.exists())
        finish = row + "?.querySelector('button[aria-label=\"Finish setup Antigravity\"]')"
        self._wait_for(f"Boolean({finish})")
        setup_text = self.cdp.eval(f"({finish}).nextElementSibling.innerText")
        self.assertIn("Lets Antigravity use AIKB without asking each time", setup_text)
        self.assertIn(str(instructions), setup_text)
        self.assertTrue(self.cdp.eval(row + ".querySelector('details:not([open]) .harness-line') !== null"))
        self.cdp.eval(finish + ".click()")
        self._wait_for(row + "?.textContent.includes('Told to look in AIKB when it matters')")
        self.assertEqual(json.loads(permission.read_bytes())["permissions"]["allow"], ["mcp(aikb/*)"])
        grant = self.backend.m1.get_grants()["assistants"]["antigravity"]
        self.assertEqual((grant["mode"], grant["domains"]), ("read-only", ["work"]))

    def _open_sync_fixture(self, groups, scenario="", first=False, refuse=False):
        source = """
        window.addEventListener("pywebviewready", () => {
          let groups = GROUPS, patterns = [], first = FIRST;
          const scenario = SCENARIO;
          const api = pywebview.api, get = api.get_overview, records = api.record_overview;
          const connected = result => Object.assign(result, {git_remote: {
            ...result.git_remote, has_repo: true, has_remote: true, git_available: true
          }});
          window.syncCalls = [];
          api.get_overview = async (...args) => {
            const result = await get(...args);
            connected(result.workspace.records);
            return result;
          };
          api.record_overview = async (...args) => connected(await records(...args));
          api.notes_look = async () => { syncCalls.push(["old popup"]); return {status: "ok", files: []}; };
          api.sync_overview = async () => {
            syncCalls.push(["overview"]);
            return {status: "ok", first, refuse: REFUSE, groups,
              seen: Object.fromEntries(groups.map(g => [g.id, "seen-" + g.id])),
              never_count: patterns.length ? 5095 : 0, never_rules: patterns.length, left_out: 0, left_out_sample: [], safe: groups.every(g => g.kind === "other")};
          };
          api.sync_group_files = async (id, offset, limit) => {
            syncCalls.push(["files", id, offset, limit]);
            return {status: "ok", total: 5095, files: Array.from({length: Math.min(limit, 5095-offset)},
              (_, i) => "tools/downloads/part-" + (offset+i))};
          };
          api.sync_never = async (paths, ids) => {
            syncCalls.push(["never", paths, ids]);
            groups = groups.filter(g => !ids.includes(g.id));
            patterns = ["/tools/downloads/"];
            return {status: "ok", patterns, skipped: []};
          };
          api.sync_never_list = async () => ({status: "ok", patterns});
          api.sync_again = async chosen => {
            syncCalls.push(["again", chosen]);
            groups = GROUPS;
            patterns = [];
            return {status: "ok", patterns: chosen};
          };
          api.sync_save_groups = async (ids, seen, sure) => {
            syncCalls.push(["save", ids, seen, sure]);
            if (scenario === "changed" && first) {
              first = false;
              return {status: "notes_changed", message: "A file changed. Look at the list again."};
            }
            const risky = ids.includes("other") && !sure;
            groups = groups.filter(g => !ids.includes(g.id) || (g.id === "other" && risky));
            return risky ? {status: "ok", saved: 1, skipped: [{path: "other/deploy.env", reason: "secret"}],
              retry_seen: {other: "seen-remainder"}} : {status: "ok", saved: ids.length, skipped: []};
          };
          api.repository_check = async () => ({status: "ok", message: "Read access checked."});
          api.share_with_organization = async (...args) => {
            syncCalls.push(["share", ...args]);
            return {status: "ok"};
          };
          let runs = 0;
          api.sync_committed = async (...args) => {
            syncCalls.push(["sync", ...args]);
            runs++;
            if (scenario === "questions" && runs === 1)
              return {status: "upload_blocked", organization: "Example Team", message: "Review who can read it."};
            if (scenario === "questions" && runs === 2)
              return {status: "notes_conflict", files: ["work/weekly.md"]};
            return {status: "ok", pushed: args[1], message: "Finished."};
          };
        }, {once: true});
        """
        for marker, value in (("GROUPS", groups), ("SCENARIO", scenario), ("FIRST", first), ("REFUSE", refuse)):
            source = source.replace(marker, json.dumps(value))
        script = self.cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": source})["identifier"]

        def restore():
            self.cdp.call("Page.removeScriptToEvaluateOnNewDocument", {"identifier": script})
            self.cdp.call("Page.reload")
            self._wait_ready()

        self.addCleanup(restore)
        self.cdp.call("Page.reload")
        self._wait_ready()
        self._click_menu("Sync and backup")
        self._wait_for("Boolean(document.querySelector('#btn-sync:not(:disabled)'))", timeout=8)

    def test_sync_groups_page_5095_files_and_never_sync_undo(self):
        from tests.window_demo import sync_group_fixture

        self._open_sync_fixture([sync_group_fixture(
            "tools", "tool_files", title="tools/downloads", kind="other", count=5095)])
        ev = self.cdp.eval
        self.assertEqual(ev("document.querySelectorAll('.sync-group').length"), 1)
        self.assertIn("5,095 files", ev("document.querySelector('.sync-group').textContent"))
        self.assertEqual(ev("syncCalls"), [["overview"]])
        self.cdp.call("Emulation.setDeviceMetricsOverride", {
            "width": 900, "height": 820, "deviceScaleFactor": 1, "mobile": False})
        self.addCleanup(self.cdp.call, "Emulation.clearDeviceMetricsOverride")
        self._press_bulk(".sync-group summary", "Show files")
        self._wait_for("document.querySelectorAll('.sync-files li').length === 200", timeout=8)
        self._press_bulk(".sync-files button", "Next files")
        self._wait_for("document.querySelector('.sync-files li')?.textContent.endsWith('part-200')", timeout=8)
        self._press_bulk(".sync-bulk button", "Select all")
        self._click_menu("Settings")
        self._click_menu("Sync and backup")
        self._wait_for("document.querySelector('.sync-files li')?.textContent.endsWith('part-200')", timeout=8)
        self.assertTrue(ev("document.querySelector('.sync-group input').checked"))
        self.assertTrue(ev("""[document.documentElement, document.querySelector('.body'),
            document.querySelector('.page')].every(node => node.scrollWidth <= node.clientWidth)"""))
        self._press_bulk(".sync-group button", "Never sync this folder")
        self._wait_for("document.querySelector('#sync-never-list')?.open === false", timeout=8)
        self._press_bulk("#sync-never-list summary", "Never synced on this computer")
        self._wait_for("document.querySelector('#sync-never-list button')?.textContent === 'Sync again'", timeout=8)
        self._press_bulk("#toast button", "Undo")
        self._wait_for("Boolean(document.querySelector('.sync-group')) && !document.querySelector('#sync-never-list')", timeout=8)
        self.assertIn(["again", ["/tools/downloads/"]], ev("syncCalls"))
        self._press_bulk(".sync-bulk button", "Select all")
        self._press_bulk(".sync-bulk button", "Never sync selected")
        self._wait_for("Boolean(document.querySelector('#sync-never-list'))", timeout=8)
        self._press_bulk("#sync-never-list button", "Sync again")
        self._wait_for("Boolean(document.querySelector('.sync-group'))", timeout=8)

    def test_sync_now_saves_selected_notes_and_keeps_existing_questions(self):
        from tests.window_demo import sync_group_fixture

        self._open_sync_fixture([
            sync_group_fixture("ready", "ready"), sync_group_fixture("removed", "removed"),
            sync_group_fixture("other", "unknown_folder", title="other", kind="other"),
        ], "questions")
        ev = self.cdp.eval
        self.assertTrue(ev("document.querySelector('[data-sync-group=ready]').checked"))
        self._press_bulk("[data-sync-group=removed]")
        self._press_bulk("#btn-sync")
        self._wait_for("document.querySelector('#record-dialog[open] #record-dialog-title')?.textContent.includes('Everyone at Example Team')", timeout=8)
        self._press_bulk("#record-dialog-confirm", "Our team shares this AIKB")
        self._wait_for("document.querySelector('#record-dialog[open] #record-dialog-title')?.textContent.includes('same note was changed')", timeout=8)
        self._press_bulk("#record-dialog-confirm", "Keep both")
        self._wait_for("document.querySelector('#sync-state-line')?.textContent.includes('safe in your private copy')", timeout=8)
        self.assertEqual([row[:2] for row in ev("syncCalls") if row[0] == "save"], [["save", ["ready", "removed"]]])
        self.assertIn(["sync", "origin", True, False, True], ev("syncCalls"))
        self.assertFalse(ev("syncCalls.some(([name]) => name === 'old popup') || Boolean(document.querySelector('#notes-ask'))"))
        self._press_bulk("#connect-card button", "Check who can read it")
        self._wait_for("document.querySelector('#connect-card .connect-note')?.textContent === 'Read access checked.'", timeout=8)

    def test_sync_selected_names_a_skipped_secret_and_confirms_retry(self):
        from tests.window_demo import sync_group_fixture

        self._open_sync_fixture([
            sync_group_fixture("ready", "ready"), sync_group_fixture("secret", "secret"),
            sync_group_fixture("other", "unknown_folder", title="other", kind="other", count=2),
        ], first=True)
        ev = self.cdp.eval
        self.assertFalse(ev("document.querySelector('[data-sync-group=ready]').checked"))
        self._press_bulk("[data-sync-group=ready]")
        self._press_bulk("[data-sync-group=other]")
        self._press_bulk(".sync-bulk button", "Sync selected")
        self._wait_for("document.querySelector('#record-dialog[open] #record-dialog-text')?.textContent.includes('other/deploy.env — May contain a password or key.')", timeout=8)
        self.assertFalse(ev("syncCalls.some(([name]) => name === 'sync')"))
        self._press_bulk("#record-dialog-confirm", "Sync anyway")
        self._wait_for("document.querySelector('#toast')?.textContent.includes('2 files saved for sync.')", timeout=8)
        self.assertIn(["save", ["other"], {"other": "seen-remainder"}, ["other/deploy.env"]], ev("syncCalls"))
        self._wait_for("document.querySelector('#sync-state-line').textContent.includes('1 note has changes that are only on this computer')", timeout=8)

    def test_sync_changed_groups_reload_without_upload(self):
        from tests.window_demo import sync_group_fixture

        self._open_sync_fixture([sync_group_fixture("ready", "ready")], "changed", first=True)
        self._press_bulk("[data-sync-group=ready]")
        self._press_bulk("#btn-sync")
        self._wait_for("document.querySelector('#btn-sync:not(:disabled)') && document.querySelector('#toast').textContent.includes('A file changed')", timeout=8)
        self.assertEqual(self.cdp.eval("syncCalls.map(([name]) => name)"), ["overview", "save", "overview"])
        self.assertTrue(self.cdp.eval("document.querySelector('[data-sync-group=ready]').checked"))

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
