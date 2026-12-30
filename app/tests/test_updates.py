"""Hearing about a newer version, when asked or as often as the person chose."""
from http.client import BadStatusLine
import io
import json
from pathlib import Path
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib import error

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import app_settings, updates, platform_dirs as pd
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
import test_connect_window
import test_export_all
import test_upgrade_window
import test_window


def answers(*tags, **more):
    rows = [dict(tag_name=t, draft=False, html_url="https://evil.invalid") for t in tags] + more.get("rows", [])
    return patch.object(updates.request, "urlopen", lambda ask, timeout: io.BytesIO(json.dumps(rows).encode()))


class Look(unittest.TestCase):
    def test_which_is_newer(self):
        for current, tags, wanted in (
                ("2.0.0-rc.1", ["v1.9.0", "v2.0.0-rc.1"], ("current", None)),
                ("2.0.0-rc.1", ["v2.0.0-rc.2", "v2.0.0-rc.10", "v1.9.9"], ("new", "v2.0.0-rc.10")),
                ("2.0.0-rc.3", ["v2.0.0-rc.4", "v2.0.0"], ("new", "v2.0.0")),
                ("2.0.0", ["v2.1.0-rc.1", "v2.0.0"], ("current", None)),
                ("2.0.0", ["2.0.1", "nightly", "v9"], ("new", "2.0.1")),
                ("2.0.0", [], ("current", None))):
            with self.subTest(current=current, tags=tags), answers(*tags):
                self.assertEqual(updates.look(current), wanted)
        with answers(rows=[dict(tag_name="v9.0.0", draft=True), "x", dict()]):
            self.assertEqual(updates.look("2.0.0"), ("current", None))
        with answers(rows=[dict(tag_name="v2.0.1", draft=False, prerelease=True)]):
            self.assertEqual(updates.look("2.0.0"), ("current", None))
            self.assertEqual(updates.look("2.0.0-rc.1"), ("new", "v2.0.1"))

    def test_no_answer_or_a_strange_one(self):
        for fail in (error.URLError("x"), error.HTTPError("u", 403, "limit", None, None), TimeoutError(), BadStatusLine("x")):
            with patch.object(updates.request, "urlopen", side_effect=fail):
                self.assertEqual(updates.look("2.0.0")[0], "offline")
        for strange in (b"<html>", b'{"message": "sign in to the network"}'):
            with patch.object(updates.request, "urlopen", lambda *a, **k: io.BytesIO(strange)):
                self.assertEqual(updates.look("2.0.0")[0], "offline")


class ByItself(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        for p in (patch.object(pd, "state_dir", lambda: Path(self.temp.name)), patch.object(updates, "VERSION", "2.0.0-rc.1")):
            p.start()
            self.addCleanup(p.stop)
        self.now = 1_800_000_000.0
        clock = patch.object(updates.time, "time", lambda: self.now)
        clock.start()
        self.addCleanup(clock.stop)
        self.owner, self.asked, self.answer = updates.UpdateOwner(), 0, ("current", None)
        asks = patch.object(updates, "look", self.look)
        asks.start()
        self.addCleanup(asks.stop)

    def look(self, *a):
        self.asked += 1
        return self.answer

    def choose(self, often):
        self.assertEqual(app_settings.SettingsOwner().set_app_setting("update_check", often)["status"], "ok")

    def test_nobody_chose_or_said_no(self):
        self.assertEqual(self.owner.updates_due(), {"status": "off", "can_install": False})
        self.choose("off")
        self.assertEqual(self.owner.updates_due(), {"status": "off", "can_install": False})
        self.assertEqual(self.asked, 0)

    def test_as_often_as_chosen(self):
        for often, days in (("daily", 1), ("weekly", 7), ("monthly", 30)):
            with self.subTest(often=often):
                self.choose(often)
                updates._file().unlink(missing_ok=True)
                self.asked = 0
                self.owner.updates_due()
                self.now += days * 86_400 - 1
                updates.UpdateOwner().updates_due()  # also after a restart
                self.assertEqual(self.asked, 1)
                self.now += 1
                self.owner.updates_due()
                self.assertEqual(self.asked, 2)

    def test_what_it_says(self):
        self.choose("daily")
        self.answer = ("new", "v2.0.0-rc.2")
        self.assertEqual(self.owner.updates_due(), {"status": "new", "version": "2.0.0-rc.2", "can_install": False})
        self.assertEqual(updates.UpdateOwner().updates_due()["status"], "new")  # remembered, not asked again
        self.assertEqual(self.asked, 1)
        with patch.object(updates, "VERSION", "2.0.0-rc.2"):
            self.assertEqual(updates.UpdateOwner().updates_due(), {"status": "current", "can_install": False})

    def test_offline_keeps_what_it_knew_and_tries_again(self):
        self.choose("daily")
        self.answer = ("new", "v2.0.0-rc.2")
        self.owner.updates_due()
        self.now += 90_000
        self.answer = ("offline", None)
        self.assertEqual(self.owner.updates_due()["status"], "new")
        self.owner.updates_due()
        self.assertEqual(self.asked, 3)

    def test_a_clock_set_back_or_a_damaged_file(self):
        self.choose("weekly")
        self.owner.updates_due()
        self.now -= 40 * 86_400
        self.owner.updates_due()
        self.assertEqual(self.asked, 2)
        for raw in ("", "[]", '{"at": true, "tag": null}', '{"at": "x", "tag": 3}', '{"at": 1e400, "tag": "v9.9.9"}', '{"at": %f, "tag": 7}' % self.now):
            with self.subTest(raw=raw):
                updates._file().write_text(raw, encoding="utf-8")
                self.assertEqual(self.owner.updates_due(), {"status": "current", "can_install": False})

    def test_a_finished_version_hears_nothing_of_betas_found_before(self):
        self.choose("monthly")
        self.answer = ("new", "v2.1.0-rc.1")
        self.assertEqual(self.owner.updates_due()["status"], "new")
        with patch.object(updates, "VERSION", "2.0.0"):
            self.assertEqual(updates.UpdateOwner().updates_due(), {"status": "current", "can_install": False})

    def test_a_damaged_time_offline(self):
        self.choose("daily")
        self.answer = ("offline", None)
        for at in ("1e400", "NaN", "-Infinity", "9" * 400):
            updates._file().write_text('{"at": %s, "tag": "v9.9.9"}' % at, encoding="utf-8")
            self.assertEqual(self.owner.updates_due(), {"status": "current", "can_install": False})

    def test_two_at_once_ask_one_time(self):
        self.choose("daily")
        plain = self.look

        def slow(*a):
            threading.Event().wait(.2)
            return plain(*a)
        with patch.object(updates, "look", slow):
            both = [threading.Thread(target=updates.UpdateOwner().updates_due) for _ in range(2)]
            [t.start() for t in both]
            [t.join() for t in both]
        self.assertEqual(self.asked, 1)

    def test_offline_after_a_find_still_opens_its_page(self):
        self.choose("daily")
        self.answer = ("new", "v2.0.0-rc.2")
        self.owner.updates_due()
        self.answer = ("offline", None)
        self.owner.updates_look()
        with patch.object(updates.webbrowser, "open", return_value=True) as opened:
            self.assertEqual(self.owner.updates_open()["status"], "ok")
        self.assertTrue(opened.call_args[0][0].endswith("v2.0.0-rc.2"))

    def test_feedback_carries_only_the_version_and_the_computer(self):
        with patch.object(updates.webbrowser, "open", return_value=True) as opened, patch.object(updates.platform, "system", return_value="Windows"), \
                patch.object(updates.platform, "release", return_value="11"), patch.object(updates.platform, "machine", return_value="AMD64"):
            for kind in ("problem", "idea", "&title=x"):
                self.assertEqual(self.owner.feedback_open(kind)["status"], "ok")
        start = f"https://github.com/{updates.PROJECT}/issues/new?template="
        problem = start + "problem.yml&setup=" + updates.parse.quote_plus(f"AIKB {updates.VERSION}, Windows 11, AMD64")
        self.assertEqual([c.args[0] for c in opened.call_args_list], [problem, start + "idea.yml", problem])
        with patch.object(updates.webbrowser, "open", return_value=False):
            self.assertIn("/issues", self.owner.feedback_open("idea")["message"])

    def test_a_click_counts(self):
        self.choose("daily")
        self.owner.updates_look()
        self.owner.updates_due()
        self.assertEqual(self.asked, 1)


@unittest.skipUnless(test_window._find_chrome(), "no browser")
class Screen(test_upgrade_window.Browser, test_export_all.Base):
    until, see, click = test_connect_window.Connect.until, test_connect_window.Connect.see, test_connect_window.Connect.click

    def test_from_the_window(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        with patch.object(updates, "look", return_value=("new", "v9.0.0")) as looked, patch.object(updates.webbrowser, "open", return_value=True) as opened:
            self.browse(Aikb2JsBridge(back), "window.html")
            self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
            self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Help')).click()")
            self.until("Boolean(document.getElementById('updates-look'))")
            looked.assert_not_called()
            self.click("Check for a newer version")
            self.see("9.0.0 is out", "updates-answer")
            self.picture("updates")
            self.click("Open the download page")
            for _ in range(50):
                if opened.called:
                    break
                self.until("true")
        opened.assert_called_once_with("https://github.com/mcglothi/ai-knowledge-base/releases/tag/v9.0.0")

    def test_choosing_how_often(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        back.first_steps("close")
        with patch.object(updates, "look", return_value=("new", "v9.0.0")) as looked:
            self.browse(Aikb2JsBridge(back), "window.html")
            self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
            self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Memories')).click()")
            self.until("Boolean(document.getElementById('update-question'))")
            self.assertEqual(self.cdp.eval("document.getElementById('update-often').value"), "daily")
            looked.assert_not_called()
            self.picture("update-question")
            self.cdp.eval("document.getElementById('update-save').click()")
            self.until("Boolean(document.getElementById('menu-update')) && !document.getElementById('update-question')")
            self.assertEqual(app_settings.read()["update_check"], "daily")
            self.cdp.eval("document.getElementById('menu-update').click()")
            self.see("9.0.0 is out", "updates-answer")
            self.assertFalse(self.cdp.eval("document.getElementById('updates-open').hidden"))
            self.picture("update-ready")
            self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Settings')).click()")
            self.until("document.getElementById('setting-update_check')?.value === 'daily'")
            self.picture("update-setting")
            self.cdp.eval("(() => { const s = document.getElementById('setting-update_check'); s.value = 'off'; s.dispatchEvent(new Event('change')); })()")
            self.until("!document.getElementById('menu-update')")
            self.assertEqual(app_settings.read()["update_check"], "off")

    def test_answers_that_come_late_or_change(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        back.first_steps("close")
        gate, answer = threading.Event(), [("new", "v9.0.0")]
        self.addCleanup(gate.set)

        def look(*a):
            gate.wait(20)
            return answer[0]
        menu = "[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('%s'))"
        with patch.object(updates, "look", look):
            self.browse(Aikb2JsBridge(back), "window.html")
            self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
            self.cdp.eval(menu % "Settings" + ".click()")
            self.until("document.getElementById('setting-update_check')?.value === 'ask'")  # says so, and "off" can be chosen
            change = "(() => { const s = document.getElementById('setting-update_check'); s.value = '%s'; s.dispatchEvent(new Event('change')); })()"
            # The first look answers only after the person switched it off.
            self.cdp.eval("(window.realApi = pywebview.api, window.late = null, window.asks = 0, pywebview.api = new Proxy({}, {get: (_, m) => (...a) => m === 'updates_due' && !window.asks++"
                          " ? new Promise(r => { window.late = () => r({status: 'new', version: '9.0.0'}); }) : window.realApi[m](...a)}), 1)")
            self.cdp.eval(change % "daily")
            self.until("Boolean(window.late)")
            # On a slow computer the answer comes while the choice is still being saved.
            self.cdp.eval("(window.flashed = false, new MutationObserver(() => { window.flashed ||= Boolean(document.getElementById('menu-update')); }).observe(document.body, {childList: true, subtree: true}), 1)")
            self.cdp.eval("((save) => { window.realApi = new Proxy(save, {get: (t, m) => m === 'set_app_setting' ? async (...a) => { window.late(); await new Promise(r => setTimeout(r, 300)); return t[m](...a); } : t[m].bind(t)}); })(window.realApi), 1")
            self.cdp.eval(change % "off")
            for _ in range(400):
                if app_settings.read()["update_check"] == "off":
                    break
                time.sleep(0.05)
            self.assertEqual(app_settings.read()["update_check"], "off")
            self.until("document.activeElement?.id === 'setting-update_check' && window.asks > 1")  # saved, drawn again, and asked anew
            self.cdp.eval("new Promise(r => setTimeout(r, 200))")
            self.assertFalse(self.cdp.eval("window.flashed || Boolean(document.getElementById('menu-update'))"))
            gate.set()
            updates._file().unlink(missing_ok=True)
            self.cdp.eval(menu % "Help" + ".click()")
            self.click("Check for a newer version")
            self.until("Boolean(document.getElementById('menu-update'))")
            answer[0] = ("current", None)
            self.click("Check for a newer version")
            self.until("!document.getElementById('menu-update') && document.getElementById('updates-open').hidden")

    def test_the_keyboard_stays_where_it_was(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        back.first_steps("close")
        gate = threading.Event()
        self.addCleanup(gate.set)

        def look(*a):
            gate.wait(20)
            return "new", "v9.0.0"
        with patch.object(updates, "look", look):
            self.browse(Aikb2JsBridge(back), "window.html")
            self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
            self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Memories')).click()")
            self.until("Boolean(document.getElementById('update-save'))")
            self.cdp.eval("document.getElementById('update-save').focus(), document.getElementById('update-save').click()")
            self.until("!document.getElementById('update-question') && document.activeElement?.dataset.focus === 'add-btn'")
            self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.title === 'Assistants').focus()")
            gate.set()
            self.until("Boolean(document.getElementById('menu-update'))")
            self.assertEqual(self.cdp.eval("document.activeElement.title"), "Assistants")


if __name__ == "__main__":
    unittest.main()
