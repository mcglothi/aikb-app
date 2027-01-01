"""Connecting a new AIKB to GitHub, clicked through in a real browser. GitHub is simulated; the repositories are local."""
import json
from pathlib import Path
import sys
import time
import unittest
import unittest.mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import auto_sync, memory_store as ms, remote_privacy as rp
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from test_record_sync import git
import test_github_setup
import test_upgrade_window
import test_window


class Base(test_upgrade_window.Browser, test_github_setup.Setup):
    __test__ = False


for name in [n for n in dir(Base) if n.startswith("test_")]:
    setattr(Base, name, None)


class Tool:
    """Stands in for the sign-in tool: the person needs a moment on GitHub's page."""

    def __init__(self, done, result="signed_in"):
        self.asked, self.done, self.result, self.cancelled = 0, done, result, False

    def start(self):
        return {"status": "waiting", "code": "AB12-CD34", "message": "Enter this code: AB12-CD34"}

    def look(self):
        self.asked += 1
        if self.cancelled:
            return {"status": "cancelled", "message": "Sign-in cancelled."}
        if self.asked < 2 or self.result == "wait":
            return self.start()
        self.done()
        return {"status": self.result, "message": "The sign-in did not finish."}

    def cancel(self):
        self.cancelled = True
        return {"status": "cancelled"}


@unittest.skipUnless(test_window._find_chrome(), "no browser")
class Connect(Base):
    __test__ = True

    def setUp(self):
        super().setUp()
        ms.add(self.a, "personal", "Tea")
        self.back = Aikb2PreviewBackend(self.a, self.base / "staging", self.base / "state")
        self.addCleanup(lambda: self.back.m1.note_warmup.close())
        self.browse(Aikb2JsBridge(self.back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Sync')).click()")
        self.until("Boolean(document.getElementById('connect-card'))")

    def until(self, what):
        for _ in range(1200):  # a slow computer needs a while for a commit and an upload
            if self.cdp.eval(what):
                return
            time.sleep(0.05)
        self.fail(what + "\n" + self.cdp.eval("document.body.innerText"))

    def see(self, text, where="connect-card"):
        self.until(f"((document.getElementById({json.dumps(where)}) || {{}}).innerText || '').includes({json.dumps(text)})")

    def fill(self, field, value):
        self.cdp.eval(f"(() => {{ const f = document.getElementById({json.dumps(field)}); f.value = {json.dumps(value)}; f.dispatchEvent(new Event('input')) }})()")

    def test_sign_in_and_create(self):
        self.see("Only on this computer")
        self.picture("connect-1")
        self.assertEqual(self.asked, [])  # nothing is asked of GitHub before a click
        tokens = []
        with unittest.mock.patch.object(rp, "_tokens", lambda *a: tokens):
            self.back.__dict__["_github_signin"] = Tool(lambda: tokens.append("good"))
            self.click("Connect to GitHub")
            self.see("AIKB never sees your password")
            self.picture("connect-2")
            self.click("Sign in to GitHub")
            self.see("AB12-CD34")
            self.see("Creates me/aikb")
            self.names = ["aikb"]
            self.click("Create a private repository")
            self.see("already have a repository with that name")
            self.fill("connect-name", "my-memory")
            self.see("Creates me/my-memory")
            self.picture("connect-3")
            self.click("Create a private repository")
            self.see("Your private copy")
        self.picture("connect-4")
        self.assertIn("aikb", git(self.base / "hub/my-memory.git", "log", "--format=%an%s", "main").lower())
        self.click("Check who can read it")
        self.see("Only you, and people you invite")

    def test_changed_notes_are_shown_before_a_sync(self):
        self.repository("kb")
        self.click("Connect to GitHub")
        self.see("Creates me/aikb")
        self.fill("connect-url", "https://github.com/me/kb")
        self.click("Connect")
        self.see("Your private copy")
        (self.a / "plan.md").write_text("The why and the how")
        (self.a / "keys.md").write_text("AKIAIOSFODNN7EXAMPLE")
        self.come_back()
        self.see("plan.md", "sync-groups")
        self.see("May contain a password", "sync-groups")
        self.picture("connect-6")
        (self.a / "plan.md").write_text("changed meanwhile")
        self.click("Sync now")
        self.see("changed after AIKB listed it", "toast")
        self.until("!document.getElementById('btn-sync').disabled")
        self.click("Sync now")
        for _ in range(200):
            if "plan.md" in git(self.base / "hub/kb.git", "ls-tree", "--name-only", "main"):
                break
            time.sleep(0.05)
        self.assertEqual(git(self.base / "hub/kb.git", "show", "main:plan.md"), "changed meanwhile")
        self.assertNotIn("keys.md", git(self.base / "hub/kb.git", "ls-tree", "--name-only", "main"))
        self.see("1 note has changes that are only on this computer", "sync-state-line")

    def come_back(self):
        """The window gets the focus again, as after writing a note in another program."""
        self.until("!document.getElementById('btn-sync').disabled")
        self.cdp.eval("window.dispatchEvent(new Event('focus'))")

    def test_many_old_files_at_the_first_sync_are_not_selected(self):
        self.repository("kb")
        self.click("Connect to GitHub")
        self.see("Creates me/aikb")
        self.fill("connect-url", "https://github.com/me/kb")
        self.click("Connect")
        self.see("Your private copy")
        for n in range(12):
            (self.a / f"plan {n}.md").write_text("waited here")
        self.come_back()
        self.see("Select the groups you want to sync", "sync-groups")
        self.assertFalse(self.cdp.eval("document.querySelector('[data-sync-group]').checked"))
        self.click("Select all")
        self.assertTrue(self.cdp.eval("document.querySelector('[data-sync-group]').checked"))
        self.picture("connect-many")

    def test_the_selection_survives_another_screen(self):
        self.repository("kb")
        self.click("Connect to GitHub")
        self.see("Creates me/aikb")
        self.fill("connect-url", "https://github.com/me/kb")
        self.click("Connect")
        self.see("Your private copy")
        (self.a / "plan.md").write_text("one")
        self.come_back()
        self.see("plan.md", "sync-groups")
        self.cdp.eval("document.querySelector('[data-sync-group]').click()")
        self.assertFalse(self.cdp.eval("document.querySelector('[data-sync-group]').checked"))
        for name in ("Memories", "Sync and backup"):
            self.cdp.eval("[...document.querySelectorAll('button')].find(b => b.innerText.trim().startsWith(%s)).click()" % json.dumps(name))
            time.sleep(0.3)
        self.see("plan.md", "sync-groups")
        self.assertFalse(self.cdp.eval("document.querySelector('[data-sync-group]').checked"))
        self.cdp.eval("document.querySelector('[data-sync-group]:not(:checked)')?.click()")
        self.until("!document.getElementById('btn-sync').disabled")
        self.click("Sync now")
        self.until("!document.getElementById('btn-sync').disabled && !document.querySelector('[data-sync-group]')")
        self.assertEqual(git(self.base / "hub/kb.git", "show", "main:plan.md"), "one")

    def test_automatic_sync_is_on_for_a_new_connection_and_asked_for_an_older_one(self):
        self.repository("kb")
        self.click("Connect to GitHub")
        self.see("AIKB then syncs by itself every 15 minutes")
        self.see("Creates me/aikb")
        self.fill("connect-url", "https://github.com/me/kb")
        self.assertFalse(self.back.auto_sync_state()["consent"])
        self.click("Connect")
        self.see("Next:", "auto-sync")
        self.assertEqual([self.back.auto_sync_state()[k] for k in ("consent", "schedule", "notes")], [True, "15min", "send"])
        choose = "(() => { const f = document.getElementById('auto-sync-when'); f.value = '%s'; f.dispatchEvent(new Event('change')) })()"
        self.cdp.eval(choose % "hour")
        self.until("document.getElementById('toast').innerText.includes('Automatic sync is on')")
        self.assertEqual(self.back.auto_sync_state()["schedule"], "hour")
        self.cdp.eval(choose % "off")
        self.until("document.getElementById('toast').innerText.includes('only when you select Sync now')")
        self.assertEqual(self.back.auto_sync_state()["schedule"], "off")
        auto_sync._state_file(self.a.resolve()).unlink()  # as after an update from a version without automatic sync
        self.cdp.eval("window.dispatchEvent(new Event('focus'))")
        self.see("Turn on automatic sync", "auto-sync")
        (self.a / "plan.md").write_text("waited here")
        self.picture("auto-sync-offer")
        self.click("Turn on automatic sync")
        self.see("Next:", "auto-sync")
        self.assertIn("plan.md", auto_sync._settings(auto_sync._state_file(self.a.resolve()))["backlog"])
        self.cdp.eval("document.getElementById('auto-sync').scrollIntoView({block: 'center'})")
        self.picture("auto-sync-on")

    def test_put_a_missing_memory_back(self):
        file = next(p for p in (self.a / "_records").iterdir() if p.suffix == ".aikb-record")
        good = file.read_bytes()
        file.unlink()
        self.cdp.eval("location.reload()")
        time.sleep(1)
        self.until("Boolean(window.__aikbPreviewReady) && [...document.querySelectorAll('button')].some(b => b.innerText.trim().startsWith('Memories'))")
        self.cdp.eval("[...document.querySelectorAll('button')].find(b => b.innerText.trim().startsWith('Memories')).click()")
        found = "[...document.querySelectorAll('button')].find(b => b.textContent.includes('Needs review'))"
        self.until('!!' + found)
        self.cdp.eval(found + ".click()")
        self.until("[...document.querySelectorAll('button')].some(b => b.innerText === 'Put it back')")
        self.picture("connect-8")
        self.cdp.eval("[...document.querySelectorAll('button')].find(b => b.innerText === 'Put it back').click()")
        self.until("![...document.querySelectorAll('button')].some(b => b.innerText === 'Put it back')")
        self.assertEqual(file.read_bytes(), good)

    def test_a_note_changed_on_two_computers(self):
        self.repository("kb")
        self.click("Connect to GitHub")
        self.see("Creates me/aikb")
        self.fill("connect-url", "https://github.com/me/kb")
        self.click("Connect")
        self.see("Your private copy")
        git(self.base, "clone", "-q", self.base / "hub/kb.git", "b")
        for root, text in ((self.a, "mine"), (self.base / "b", "theirs")):
            (root / "plan.md").write_text(text)
            git(root, "add", "plan.md")
            git(root, "commit", "-qm", "plan")
        git(self.base / "b", "push", "-q", "origin", "HEAD:main")
        self.click("Sync now")
        self.until("document.getElementById('record-dialog').open")
        self.assertIn("plan.md", self.cdp.eval("document.getElementById('record-dialog').innerText"))
        self.picture("connect-7")
        self.cdp.eval("document.getElementById('record-dialog-confirm').click()")
        self.until("document.getElementById('sync-output').textContent.includes('Kept both versions of plan.md')")
        self.assertEqual((self.a / "plan.md").read_text(), "mine")
        self.assertEqual([p.read_text() for p in self.a.glob("plan (other version*).md")], ["theirs"])

    def test_cancel_and_failure(self):
        with unittest.mock.patch.object(rp, "_tokens", lambda *a: []):
            tool = self.back.__dict__["_github_signin"] = Tool(lambda: None, "wait")
            self.click("Connect to GitHub")
            self.see("AIKB never sees your password")
            self.click("Sign in to GitHub")
            self.see("AB12-CD34")
            self.click("Cancel")
            self.see("Sign-in cancelled")
            self.assertTrue(tool.cancelled)
            tool = self.back.__dict__["_github_signin"] = Tool(lambda: None, "wait")
            self.click("Sign in to GitHub")
            self.see("AB12-CD34")
            self.back.cancel_backup_work()  # the window closes
            self.assertTrue(tool.cancelled)
            self.see("Sign in to GitHub")
            self.back.__dict__["_github_signin"] = Tool(lambda: None, "failed")
            self.click("Sign in to GitHub")
            self.see("did not finish")
            self.see("Sign in to GitHub")

    def test_repository_of_an_organization(self):
        self.repository("team")
        self.group = "acme"
        self.click("Connect to GitHub")
        self.see("Creates me/aikb")
        self.fill("connect-url", "https://github.com/acme/team")
        self.click("Connect")
        self.until("document.getElementById('record-dialog').open")
        self.assertEqual(git(self.base / "hub/team.git", "for-each-ref"), "")
        self.picture("connect-5")
        self.cdp.eval("document.getElementById('record-dialog').close('cancel')")
        self.see("Not connected. Nothing was uploaded.")
        self.assertEqual((self.remote(), git(self.base / "hub/team.git", "for-each-ref")), ("", ""))
        self.click("Connect")
        self.until("document.getElementById('record-dialog').open")
        self.cdp.eval("document.getElementById('record-dialog-confirm').click()")
        self.see("Your private copy")
        self.until("document.body.innerText.includes('is shared with acme')")
        self.assertNotEqual(git(self.base / "hub/team.git", "for-each-ref"), "")


if __name__ == "__main__":
    unittest.main()
