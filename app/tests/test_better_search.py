"""Search by meaning, offered during setup: only when it was left ticked, in the background, and again after a cut."""
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import better_search, inbox, main, platform_dirs, semantic
import test_connect_window
import test_first_steps
import test_upgrade_window
import test_window

MISSING = {"status": "missing", "message": ""}


class Base(test_first_steps.FirstSteps):
    def setUp(self):
        super().setUp()
        self.here, self.answer, self.calls = False, {"status": "installed", "message": ""}, 0
        self.hold = threading.Event()
        self.hold.set()

        def download():
            self.calls += 1
            self.hold.wait(120)  # a slow computer needs a while to open a browser
            self.here = self.answer["status"] == "installed"
            return self.answer

        for target, name, value in ((main, "candidate_workspaces", lambda: []), (semantic, "download_status", lambda: {"status": "installed", "message": ""} if self.here else MISSING),
                                    (semantic, "download_model", download), (better_search, "_running", None), (better_search, "_result", None)):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(self.finish)

    def finish(self):
        self.hold.set()
        if better_search._running:
            better_search._running.join(20)

    def welcome(self):
        opened = []
        return main.WelcomeBridge(opened.append), opened


for name in [n for n in dir(test_first_steps.FirstSteps) if n.startswith("test_")]:
    setattr(Base, name, None)


class BetterSearch(Base):
    def test_ticked_downloads_once_and_unticked_never(self):
        for ticked in (False, True):
            bridge, opened = self.welcome()
            self.assertEqual(bridge.info()["search_mb"], better_search.MEGABYTES)
            bridge.better_search(ticked)
            self.assertEqual(bridge.use_workspace(str(self.base / f"new-{ticked}"), True)["status"], "ok")
            better_search.begin()
            self.finish()
            self.assertEqual(self.calls, int(ticked))
        better_search.begin()
        self.finish()
        self.assertEqual((self.calls, better_search.status()["status"], better_search.offer()), (1, "installed", None))

    def test_a_refused_folder_keeps_nothing(self):
        bridge, opened = self.welcome()
        bridge.better_search(True)
        self.assertEqual(bridge.use_workspace(str(self.base / "nowhere"))["status"], "error")
        self.assertNotIn("search_model", platform_dirs.load_config())

    def test_failure_is_said_and_tried_again_at_the_next_start(self):
        self.answer = {"status": "error", "message": "no"}
        better_search.want(True)
        better_search.begin()
        self.finish()
        self.assertEqual(better_search.status(), {"status": "error", "message": "no", "asked": "yes"})
        self.answer = {"status": "installed", "message": ""}
        better_search.begin()  # AIKB opens again
        self.finish()
        self.assertEqual((self.calls, better_search.status()["status"]), (2, "installed"))

    def test_files_that_came_but_do_not_load_are_no_success(self):
        self.answer = {"status": "error", "message": "could not load"}
        better_search.want(True)
        with mock.patch.object(semantic, "download_status", lambda: {"status": "installed", "message": ""} if self.calls else MISSING):
            better_search.begin()
            self.finish()
            self.assertEqual(better_search.status()["message"], "could not load")
            self.answer = {"status": "installed", "message": ""}
            better_search.begin()
            self.finish()
        self.assertEqual((self.calls, better_search.status()["status"]), (2, "installed"))

    def test_not_now_stops_it(self):
        self.answer = {"status": "error", "message": "no"}
        better_search.want(True)
        better_search.begin()
        self.finish()
        self.assertEqual(better_search.BetterSearchOwner().search_model_choice("later"), MISSING)
        better_search.begin()
        self.finish()
        self.assertEqual(self.calls, 1)

    def test_two_starts_share_one_download(self):
        self.hold.clear()
        better_search.want(True)
        better_search.begin()
        better_search.begin()
        self.assertEqual(better_search.status()["status"], "downloading")
        self.finish()
        self.assertEqual(self.calls, 1)


class LeftOver(unittest.TestCase):
    def test_a_download_that_was_cut_short_leaves_no_files(self):
        with tempfile.TemporaryDirectory() as folder:
            name = semantic.model_name()
            old, other = Path(folder) / f"{name}-abc123", Path(folder) / "another"
            for one in (old, other):
                one.mkdir()
                (one / "model.onnx").write_bytes(b"x")
            with mock.patch.object(semantic, "model_dir", lambda n: Path(folder) / n), mock.patch.object(semantic, "install"), \
                 mock.patch.object(semantic, "download_status", lambda: MISSING), mock.patch.object(semantic, "embedder", return_value=object()), \
                 mock.patch.object(semantic, "_embedder", (None, None)):
                self.assertEqual(semantic.download_model()["status"], "installed")
            self.assertEqual((old.exists(), other.exists()), (False, True))


@unittest.skipUnless(test_window._find_chrome(), "no browser")
class InTheWindow(Base):
    until, see = test_connect_window.Connect.until, test_connect_window.Connect.see

    def test_the_box_on_the_first_screen(self):
        bridge, opened = self.welcome()
        real = bridge.info
        bridge.info = lambda: {**real(), "default": str(self.base / "fresh")}
        self.browse(bridge, "welcome.html")
        self.until("Boolean(window.__aikbWelcomeReady)")
        self.picture("better-1")
        self.assertTrue(self.cdp.eval("document.getElementById('better-search').checked"))
        self.assertTrue(self.cdp.eval("document.getElementById('better-search').getBoundingClientRect().bottom < document.getElementById('create').getBoundingClientRect().top"))
        self.assertEqual(self.cdp.eval("document.activeElement.id"), "create")
        self.cdp.eval("document.getElementById('better-search').click()")
        self.click("Create my AIKB")
        for _ in range(200):
            if opened:
                break
            time.sleep(0.05)
        self.assertTrue(opened)
        self.assertNotIn("search_model", platform_dirs.load_config())

    def test_nothing_is_offered_when_it_is_here(self):
        self.here = True
        self.browse(self.welcome()[0], "welcome.html")
        self.until("Boolean(window.__aikbWelcomeReady) && !document.getElementById('better-search')")

    def test_news_in_the_window(self):
        self.hold.clear()
        self.answer = {"status": "error", "message": "no"}
        better_search.want(True)
        better_search.begin()
        window = test_first_steps.Aikb2JsBridge(self.backend())
        window.model_status = better_search.status
        self.browse(window, "window.html")
        self.see("Better search is on its way", "search-note")
        self.picture("better-2")
        self.hold.set()
        self.see("did not finish downloading", "search-note")
        self.picture("better-3")
        self.answer = {"status": "installed", "message": ""}
        self.hold.clear()
        self.click("Try again")
        self.see("Better search is on its way", "search-note")
        self.hold.set()
        self.see("Better search is ready.", "search-note")  # the line stays, so nothing moves under the mouse
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Inbox')).click()")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Memories')).click()")
        self.until("!document.getElementById('search-note')")
        self.assertEqual(self.calls, 2)



@unittest.skipUnless(test_window._find_chrome(), "no browser")
class Topic(test_first_steps.FirstSteps):
    def test_from_a_suggestion_to_an_answer(self):
        back = self.backend()
        back.set_assistant_access("codex", "read-write", ["personal"])
        said = inbox.propose(back.m1, "codex", "personal", "I live at Kastanjelaan 31 in Ghent.", "home adress")
        self.assertFalse(said[1], said)
        ask = lambda: [(m["predicate"], m["value"]) for m in back.assistant_retrieve("codex", "home address")["matches"]]
        self.browse(test_first_steps.Aikb2JsBridge(back), "window.html")
        self.until("Boolean(document.body) && document.body.innerText.includes('home adress')")
        self.picture("topic-1")
        self.cdp.eval("[...document.querySelectorAll('button')].find(b => b.textContent.startsWith('Edit')).click()")
        self.until("Boolean(document.getElementById('editor-topic'))")
        self.cdp.eval("(t => { t.value = 'home address'; t.dispatchEvent(new Event('input', {bubbles: true})); })(document.getElementById('editor-topic'))")
        self.assertTrue(self.cdp.eval("document.getElementById('editor-topic').getBoundingClientRect().bottom < innerHeight / 2"))  # next to the text
        self.picture("topic-2")
        self.cdp.eval("[...document.querySelectorAll('button')].find(b => /^(Save|Approve)/.test(b.textContent) && !b.disabled).click()")
        for _ in range(100):
            if ask():
                break
            time.sleep(0.05)
        self.assertEqual(ask(), [("home address", "I live at Kastanjelaan 31 in Ghent.")])
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Memories')).click()")
        self.until("Boolean(document.querySelector('.row'))")
        self.cdp.eval("document.querySelector('.row').click()")
        self.until("document.querySelector('[data-reading-area]') ? document.body.innerText.includes('home address') : false")
        self.picture("topic-3")
        self.cdp.eval("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true}))")
        self.until("Boolean(document.querySelector('[data-focus=add-btn]'))")
        self.cdp.eval("document.querySelector('[data-focus=add-btn]').click()")
        self.until("Boolean(document.getElementById('add-topic'))")
        self.picture("topic-4")
        self.click("Several")
        self.until("document.getElementById('add-topic').getClientRects().length === 0")


for name in [n for n in dir(test_first_steps.FirstSteps) if n.startswith("test_")]:
    setattr(Topic, name, None)


if __name__ == "__main__":
    unittest.main()
