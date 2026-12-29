"""The upgrade page, clicked through in a real browser on a real 1.x folder, and the window's upgrade actions."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
import urllib.request

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import github_setup, memory_store as ms, record_sync, sync_frontend, upgrade
from aikb_app.app import Aikb2JsBridge, _ui_path
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.legacy_guard import install as guard
from test_record_sync import PRIVATE, git
import test_upgrade
import test_window
import window_demo

TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css"}


class Folder(test_upgrade.Upgrade):
    """The folders of test_upgrade, without running its tests again."""
    __test__ = False

    def backend(self, root):
        backend = Aikb2PreviewBackend(root, self.base / "staging", self.base / "state")
        backend._upgrade_safety = lambda: {"allowed": self.private and not self.group, **({"organization": self.group, "message": "Everyone at acme may read it."} if self.group else {})}
        Aikb2JsBridge(backend)
        self.addCleanup(lambda: backend.m1.note_warmup.close())
        return backend

    def setUp(self):
        self.private, self.group = True, None
        super().setUp()


for name in [n for n in dir(Folder) if n.startswith("test_")]:
    setattr(Folder, name, None)


class Actions(Folder):
    __test__ = True

    def test_which_page_opens(self):
        self.assertEqual(_ui_path(self.a).name, "upgrade.html")
        before = self.snapshot(self.a)
        backend = self.backend(self.a)
        self.assertEqual(backend.upgrade_look()["status"], "ready")
        self.assertEqual(self.snapshot(self.a), before)
        (self.a / ".git" / upgrade.JOURNAL).write_text("{}")
        self.assertEqual(backend.upgrade_look()["status"], "unfinished")
        (self.a / ".git" / upgrade.JOURNAL).unlink()
        self.assertEqual(backend.upgrade_start(backend.upgrade_look()["confirmation"])["status"], "upgraded")
        self.assertEqual(_ui_path(self.a).name, "window.html")
        self.assertTrue(backend.get_overview()["workspace"]["from_1x"])
        self.assertEqual(backend.record_add("Tea", "personal")["status"], "ok")
        fresh = self.base / "fresh"
        ms.create_workspace(fresh)
        self.assertEqual(_ui_path(fresh).name, "window.html")
        self.assertFalse(self.backend(fresh).get_overview()["workspace"]["from_1x"])

    def test_closing_the_window_is_finished_next_time(self):
        backend = self.backend(self.a)
        state = backend._backup_state()
        state["step_hook"] = lambda step: state["closing"].set() if step == "uploaded" else None
        self.assertEqual(backend.upgrade_start(backend.upgrade_look()["confirmation"])["status"], "error")
        self.assertEqual(_ui_path(self.a).name, "upgrade.html")
        again = self.backend(self.a)
        self.assertEqual(again.upgrade_look()["status"], "unfinished")
        self.assertEqual(again.upgrade_finish()["status"], "upgraded")
        self.on_2(self.a)

    def test_two_looks_at_once(self):
        backend = self.backend(self.a)
        for _ in range(3):
            found = []
            looks = [threading.Thread(target=lambda: found.append(backend.upgrade_look()["status"])) for _ in range(2)]
            for look in looks:
                look.start()
            for look in looks:
                look.join()
            self.assertEqual(found, ["ready", "ready"])

    def test_only_the_window_can_upgrade(self):
        tools = (Path(upgrade.__file__).parent / "m1/mcp_adapter.py").read_text(encoding="utf-8") + (Path(upgrade.__file__).parent / "main.py").read_text(encoding="utf-8")
        self.assertNotIn("upgrade_", tools)
        self.assertEqual(self.backend(self.a).upgrade_start(None)["status"], "changed")


class Browser:
    """Opens a page of the window in a real browser, answered by a real bridge."""

    def browse(self, bridge, page):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, raw, kind):
                self.send_response(200)
                self.send_header("Content-Type", kind + "; charset=utf-8")
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                file = test_window.UI_DIR / self.path.split("?")[0].lstrip("/")
                if not file.is_file():
                    return self.send_error(404)
                raw = file.read_bytes()
                if file.suffix == ".html":
                    raw = raw.replace(b"</body>", window_demo.BRIDGE.encode() + b"</body>")
                self.answer(raw, TYPES[file.suffix])

            def do_POST(self):
                ask = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if ask["method"] == "search_model_status":
                    result = getattr(bridge, "model_status", lambda: {"status": "unavailable", "message": ""})()
                else:
                    result = getattr(bridge, ask["method"])(*ask["args"])
                self.answer(json.dumps(result).encode(), "application/json")

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.at = f"http://127.0.0.1:{server.server_port}/"
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        browser = subprocess.Popen([test_window._find_chrome(), "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run",
                                    f"--remote-debugging-port={port}", f"--user-data-dir={self.base / 'browser'}", "--window-size=1280,820",
                                    self.at + page], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

        def stop():
            browser.terminate()
            try:
                browser.wait(5)
            except subprocess.TimeoutExpired:
                browser.kill()
                browser.wait(5)
        self.addCleanup(stop)
        for _ in range(200):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1) as found:
                    pages = [t for t in json.load(found) if t["type"] == "page"]
                if pages:
                    break
            except OSError:
                pass
            time.sleep(0.1)
        self.cdp = test_window._CDPClient(pages[0]["webSocketDebuggerUrl"])
        self.addCleanup(self.cdp.close)
        self.cdp.call("Runtime.enable")
        self.cdp.call("Page.enable")

    def title(self, text):
        for _ in range(600):
            try:
                now = self.cdp.eval("(document.querySelector('h1') || {}).textContent")
            except (AssertionError, RuntimeError):
                now = None  # the page is changing
            if now == text:
                return self.cdp.eval("document.body.innerText")
            time.sleep(0.1)
        self.fail(f"waited for {text!r}, saw {now!r}: {self.cdp.eval('document.body.innerText')}")

    def click(self, text):
        self.assertTrue(self.cdp.eval(f"(() => {{ const b = [...document.querySelectorAll('button')].find(b => b.textContent === {json.dumps(text)}); if (b) b.click(); return !!b }})()"), text)

    def picture(self, name):
        folder = os.environ.get("AIKB_TEST_PICTURES")
        if folder:
            import base64
            Path(folder, name + ".png").write_bytes(base64.b64decode(self.cdp.call("Page.captureScreenshot")["data"]))


@unittest.skipUnless(test_window._find_chrome(), "no browser")
class Page(Browser, Folder):
    __test__ = True

    def setUp(self):
        super().setUp()
        self.bridge = Aikb2JsBridge(self.backend(self.a))
        self.browse(self.bridge, "upgrade.html")

    def test_without_git_there_is_a_button(self):
        opened = []
        self.title("Upgrade your AIKB")
        with patch.object(upgrade.filelock, "git_executable", lambda: None), patch.object(upgrade.sys, "platform", "darwin"), \
                patch.object(github_setup.subprocess, "Popen", lambda line, **more: opened.append(line)), patch.object(github_setup, "_to_front"):
            self.cdp.eval("location.reload()")
            self.assertIn("Install Git first", self.title("AIKB cannot upgrade yet"))
            self.picture("0-no-git")
            self.click("Install Git")
            for _ in range(50):
                if opened and "Git is one of them" in self.cdp.eval("document.body.innerText"):
                    break
                time.sleep(0.1)
            self.assertIn("Git is one of them", self.cdp.eval("document.body.innerText"))
        self.assertEqual(opened, [["/usr/bin/xcode-select", "--install"]])
        self.title("Upgrade your AIKB")  # by itself, once Git is there

    def test_upgrade_and_go_back(self):
        (self.a / "loose.md").write_text("loose")
        old = self.a / "_runtime/candidates/2026-01-02.yaml"
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_text("candidates:\n- id: a\n  status: queued\n- id: b\n  status: 'queued'\n- id: c\n  status: queued-for-review\n  proposed_change: |\n    status: queued\n")
        (old.parent / "0.yaml").mkdir()
        self.cdp.eval("location.reload()")
        time.sleep(1)
        text = self.title("Upgrade your AIKB")
        self.assertIn("2 suggestions from 1.x were never reviewed", text)
        self.assertIn("2 files have changes that are not saved in Git", text)
        self.assertIn("can no longer change notes", text)
        self.picture("1-upgrade")
        self.click("Upgrade")
        text = self.title("Your AIKB is upgraded")
        self.assertIn(".bundle", text)
        self.picture("2-upgraded")
        self.on_2_but_loose()
        self.click("Open AIKB")
        for _ in range(100):
            if self.cdp.eval("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))"):
                break
            time.sleep(0.1)
        self.assertIn("window.html", self.cdp.eval("location.href"))
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Sync')).click()")
        for _ in range(50):
            if self.cdp.eval("Boolean(document.getElementById('go-back'))"):
                break
            time.sleep(0.1)
        self.assertEqual(self.cdp.eval("document.getElementById('last-1x').textContent"), git(self.a, "rev-parse", "HEAD~1").strip())
        self.cdp.eval("(document.getElementById('go-back').closest('details').open = true, document.getElementById('last-1x').scrollIntoView())")
        self.picture("2b-last-1x")
        self.cdp.eval("document.getElementById('go-back').click()")
        self.assertIn("1.x cannot show them", self.title("Go back to AIKB 1.x"))
        self.picture("3-go-back")
        self.click("Go back to 1.x")
        self.title("You are back on AIKB 1.x")
        self.picture("4-back")
        self.on_1(self.a)

    def on_2_but_loose(self):
        self.assertTrue(ms.is_format3(self.a))
        self.assertEqual((self.a / "loose.md").read_text(), "loose")
        self.notes(self.a)

    def test_a_problem_can_be_fixed_and_checked_again(self):
        self.title("Upgrade your AIKB")
        (self.a / guard.RUNTIME).write_text("edited")
        self.click("Upgrade")  # it changed since the preview
        text = self.title("AIKB cannot upgrade yet")
        self.assertIn(guard.RUNTIME, text)
        self.picture("5-problem")
        git(self.a, "checkout", "-q", "--", guard.RUNTIME)
        self.private = False
        self.click("Check again")
        time.sleep(1)
        self.assertIn("could not confirm that the remote is private", self.title("AIKB cannot upgrade yet"))
        self.private = True
        self.click("Check again")
        self.title("Upgrade your AIKB")

    def test_offline_offers_to_check_again(self):
        self.title("Upgrade your AIKB")
        git(self.a, "remote", "set-url", "origin", str(self.base / "gone.git"))
        self.cdp.call("Page.reload")
        self.title("AIKB cannot upgrade yet")
        git(self.a, "remote", "set-url", "origin", str(self.remote))
        self.click("Check again")
        self.title("Upgrade your AIKB")

    def test_an_organization_repository_is_pointed_out(self):
        self.title("Upgrade your AIKB")
        self.group, before = "acme", self.snapshot(self.a)
        self.cdp.call("Page.reload")
        self.assertIn("Everyone at acme may read it.", self.title("Everyone at acme may be able to read this"))
        self.picture("7-organization")
        shared = "[...document.querySelectorAll('button')].find(b => b.textContent === 'Use this shared repository')"
        self.assertTrue(self.cdp.eval(shared + ".disabled"))
        self.assertEqual(self.snapshot(self.a), before)
        asked = []

        def agree(root, organization, remote):
            asked.append(organization)
            self.group = None
            return {"status": "ok"}
        with patch.object(sync_frontend, "agree_to_share", agree):
            self.cdp.eval("document.getElementById('agree').click()")
            self.assertFalse(self.cdp.eval(shared + ".disabled"))
            self.click("Use this shared repository")
            self.title("Upgrade your AIKB")
        self.assertEqual(asked, ["acme"])

    def test_second_computer(self):
        b = self.clone("b")
        self.go(b)
        ms.add(b, "personal", "Tea")
        record_sync.sync(b, safety=PRIVATE)
        self.cdp.call("Page.navigate", {"url": self.at + "upgrade.html"})
        self.title("Join your upgraded AIKB")
        self.picture("6-join")
        self.click("Join")
        self.title("This computer has joined")
        self.on_2(self.a)


if __name__ == "__main__":
    unittest.main()
