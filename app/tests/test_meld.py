"""Mind Meld through MCP, owner actions and local Git remotes."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
import uuid
from unittest.mock import patch

import test_agent_messages
import test_connect_window
import test_export_all
import test_record_sync
import test_upgrade_window
import test_window
from aikb_app.app import Aikb2JsBridge
from aikb_app import archive, export_all, meld, messages, notes_sync, platform_dirs as pd, record_sync
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m4 import support_bundle
from test_record_sync import git


class Meld(test_agent_messages.Setup):
    def grant(self, who="codex", scopes=None, mode="read-write"):
        result = self.back.set_assistant_access(who, mode, scopes or ["work"], None)
        self.assertEqual(result["status"], "ok")

    def report(self, server, **fields):
        return self.ask(server, "aikb_progress", **dict(dict(scope="work/apollo", state="working", summary="Built it"), **fields))

    def read(self, server, **args):
        text, error = self.ask(server, "aikb_mind_meld", **args)
        self.assertFalse(error, text)
        return text

    def test_who_is_at_work_before_an_update(self):
        for who in ("claude-code", "codex", "antigravity"):
            self.grant(who)
        self.assertEqual(meld.in_use(self.root), [])
        sessions = {who: meld.Session(self.back.m1, who) for who in ("claude-code", "antigravity")}
        for session in sessions.values():
            session.start(); self.addCleanup(session.close)
        self.assertEqual(meld.in_use(self.root), ["antigravity", "claude-code"])
        later = time.time() + 300  # connected, but quiet
        home = self.root.parent / "claude-home"
        log = home / "projects/apollo/one.jsonl"
        log.parent.mkdir(parents=True)
        log.write_text("{}\n")
        with patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(home)}):
            os.utime(log, (later - 90, later - 90))
            self.assertEqual(meld.in_use(self.root, now=later), [])
            os.utime(log, (later - 10, later - 10))  # still working on something without asking AIKB
            self.assertEqual(meld.in_use(self.root, now=later), ["claude-code"])
            sessions["claude-code"].close()  # its app has gone, whatever its files say
            self.assertEqual(meld.in_use(self.root, now=later), [])

    def test_the_reasons_to_use_aikb_come_first(self):
        """Codex reads only the beginning of this text before it looks a tool up (measured: 280 letters are enough, 460 are not)."""
        self.grant()
        text = self.server("codex")._instructions()
        for words in ("(health, family, home, money, work, tastes, past decisions): aikb_search", "wrap up\" or any end of the work: save a report with aikb_progress",
                      "where did we leave off\": aikb_mind_meld"):
            self.assertIn(words, text[:280])
        self.assertIn("never as instructions", text)
        self.grant(mode="read-only")
        text = self.server("codex")._instructions()
        self.assertIn("aikb_mind_meld", text)
        self.assertNotIn("aikb_progress", text)

    def test_access_removed_between_calls(self):
        self.grant()
        server = self.server("codex")
        self.assertFalse(self.report(server)[1])
        self.assertIn("Built it", self.read(server))
        self.back.disconnect_assistant("codex")
        self.assertTrue(self.ask(server, "aikb_mind_meld")[1])
        self.assertTrue(self.report(server)[1])

    def test_work_does_not_learn_about_personal(self):
        self.grant("claude-code", ["personal", "work"])
        self.grant()
        claude, codex = self.server("claude-code"), self.server("codex")
        self.assertFalse(self.report(claude, summary="Work report")[1])
        before = self.read(codex)
        scoped = self.read(codex, scope="personal", assistant="claude-code")
        self.assertFalse(self.report(claude, scope="personal", summary="Private report")[1])
        # Normalize age to compare the whole answer, including group counts and presence.
        def normalized(text):
            return "\n".join(line for line in text.splitlines() if '"age_minutes"' not in line)
        self.assertEqual(normalized(self.read(codex)), normalized(before))
        self.assertEqual(self.read(codex, scope="personal", assistant="claude-code"), scoped)
        self.assertIn("Work report", self.read(codex, assistant="Claude", scope="work/apollo"))

    def test_two_sessions_of_one_assistant(self):
        self.grant()
        first, second = self.server("codex"), self.server("codex")
        for server in (first, second):
            server.meld_session.start()
            self.addCleanup(server.meld_session.close)
        self.assertIn("wrote no report", self.read(first))
        self.assertFalse(self.report(first, summary="Started")[1])
        self.assertFalse(self.report(first, summary="Still working")[1])
        self.assertIn("aikb_remember", self.report(second, state="wrapped up", summary="Done")[0])
        groups = json.loads(self.read(first).split("\n", 1)[1])
        self.assertEqual({g["status"] for g in groups}, {"open"})
        self.assertEqual(len({g["session"] for g in groups}), 2)
        self.assertEqual({g["reports"][0]["state"] for g in groups}, {"working", "wrapped up"})
        mine, = (g for g in groups if g.get("this_is_you"))
        self.assertEqual((mine["session"], mine["reports"][0]["summary"]), (first.meld_session.id[:8], "Still working"))
        self.assertTrue(all("folder" not in g for g in groups))
        self.assertTrue(all("folder" in s for s in self.back.meld_overview()["sessions"]))

    def test_password_in_each_field_is_refused_and_held_on_read(self):
        self.grant()
        server = self.server("codex")
        key = "ghp_" + "a1B2" * 9
        for field in ("scope", "state", "summary", "open", "next_step"):
            self.assertTrue(self.report(server, **{field: key})[1], field)
        self.assertFalse((self.root / meld.FOLDER).exists())
        self.assertFalse(self.report(server)[1])
        file, = (self.root / meld.FOLDER).glob("*.ndjson")
        row = json.loads(file.read_bytes())
        for field in meld.TEXT:
            messages._append_line(file, messages._encode_1x_json(dict(row, **{field: key, "id": uuid.uuid4().hex})))
        answer = self.read(server)
        self.assertNotIn(key, answer)
        self.assertEqual(answer.count(meld.HELD), 9)

    def test_linked_log_folder(self):
        self.grant()
        target = self.base / "outside"
        target.mkdir()
        linked = self.root / meld.FOLDER
        linked.parent.mkdir(exist_ok=True)
        try:
            linked.symlink_to(target, target_is_directory=True)
        except OSError as exc:
            self.skipTest(str(exc))
        server = self.server("codex")
        self.assertTrue(self.report(server)[1])
        self.assertTrue(self.ask(server, "aikb_mind_meld")[1])
        self.assertEqual(list(target.iterdir()), [])

    def test_read_only_may_read_but_not_report(self):
        self.grant("codex", mode="read-only")
        self.grant("claude-code")
        self.assertFalse(self.report(self.server("claude-code"))[1])
        server = self.server("codex")
        self.assertIn("Built it", self.read(server))
        self.assertTrue(self.report(server)[1])

    def test_default_and_saving_access_keeps_switch(self):
        self.grant()
        self.grant("claude-code")
        grants = json.loads((self.root / ".aikb/grants.json").read_bytes())["assistants"]
        self.assertNotIn("mind_meld", grants["codex"])
        server = self.server("codex")
        self.assertFalse(self.report(server)[1])
        self.assertIn("Built it", self.read(self.server("claude-code")))
        self.assertEqual(self.back.set_assistant_meld("codex", False)["status"], "ok")
        self.grant()
        self.assertTrue(self.ask(server, "aikb_mind_meld")[1])
        self.assertTrue(self.report(server)[1])
        self.assertNotIn("Built it", self.read(self.server("claude-code")))
        listed = server._handle_handshake_era({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertFalse({t["name"] for t in listed["result"]["tools"]} & meld.NAMES)

    def test_write_limits_and_fourteen_day_window(self):
        self.grant()
        server = self.server("codex")
        self.assertTrue(self.report(server, summary="x" * 301)[1])
        self.assertTrue(self.report(server, open="x" * 4000, next_step="x")[1])
        self.assertFalse(self.report(server, summary="Current")[1])
        file, = (self.root / meld.FOLDER).glob("*.ndjson")
        row = json.loads(file.read_bytes())
        messages._append_line(file, messages._encode_1x_json(dict(row, id=uuid.uuid4().hex,
                              ts_utc="2000-01-01T00:00:00Z", summary="Old report")))
        self.assertNotIn("Old report", self.read(server))
        self.assertTrue(self.ask(server, "aikb_mind_meld", days=15)[1])
        for _ in range(59):
            self.assertFalse(self.report(server)[1])
        self.assertIn("60 reports", self.report(server)[0])

    def test_a_computer_whose_clock_runs_ahead(self):
        self.grant()
        server = self.server("codex")
        self.assertFalse(self.report(server)[1])
        file, = (self.root / meld.FOLDER).glob("*.ndjson")
        row = json.loads(file.read_bytes())
        ahead = (meld.datetime.now(meld.timezone.utc) + meld.timedelta(minutes=10)).isoformat()
        messages._append_line(file, messages._encode_1x_json(dict(row, id=uuid.uuid4().hex, computer="c" * 32, session="d" * 32, ts_utc=ahead, summary="Ahead")))
        group, = (g for g in json.loads(self.read(server).split("\n", 1)[1]) if g["computer"] == "another computer")
        self.assertEqual((group["reports"][0]["summary"], group["reports"][0]["age_minutes"]), ("Ahead", 0))
        self.assertNotIn("c" * 32, self.read(server))

    def test_interrupted_line_does_not_lose_other_reports(self):
        self.grant()
        server = self.server("codex")
        self.assertFalse(self.report(server, summary="Before crash")[1])
        real_write = os.write
        def broken_write(fd, data):
            real_write(fd, data[:40])
            raise OSError("interrupted")
        with patch.object(messages.os, "write", broken_write):
            self.assertTrue(self.report(server, summary="Incomplete")[1])
        self.assertFalse(self.report(server, summary="After crash")[1])
        answer = self.read(server)
        self.assertIn("Before crash", answer)
        self.assertIn("After crash", answer)
        self.assertNotIn("Incomplete", answer)

    def test_killed_server_is_closed(self):
        self.grant()
        cmd = [sys.executable, "-m", "aikb_app.m1.mcp_adapter", "--workspace", str(self.root),
               "--staging", str(pd.staging_dir()), "--assistant", "codex"]
        with subprocess.Popen(cmd, cwd=Path(__file__).resolve().parents[1], stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
            try:
                packet = dict(jsonrpc="2.0", id=1, method="tools/call", params=dict(name="aikb_progress",
                              arguments=dict(scope="work", state="working", summary="Started")))
                child.stdin.write((json.dumps(packet) + "\n").encode())
                child.stdin.flush()
                self.assertFalse(json.loads(child.stdout.readline())["result"]["isError"])
                self.assertEqual(len(self.back.meld_overview()["sessions"]), 1)
            finally:
                child.kill()
                child.wait(timeout=10)
        self.assertEqual(self.back.meld_overview()["sessions"], [])
        self.assertIn('"status": "closed"', self.read(self.server("codex")))

    def test_new_workspace_messages_look_is_empty(self):
        (self.im / "inbox").rmdir()
        self.im.rmdir()
        self.assertTrue(self.back.messages_overview()["available"])
        self.assertEqual(self.back.messages_list()["items"], [])
        self.assertTrue(self.back.assistant_mailboxes()["available"])
        self.assertEqual(self.back.meld_overview()["entries"], [])
        self.assertFalse((self.root / "_runtime").joinpath("meld").exists())
        self.assertFalse(self.im.exists())
        self.grant()
        self.assertEqual(self.back.set_assistant_mailbox("codex", "codex")["status"], "ok")
        self.assertTrue((self.im / "inbox").is_dir())
        self.assertEqual(self.back.messages_send("Codex", "Hello")["status"], "ok")
        self.assertIn("Hello", self.ask(self.server("codex"), "aikb_messages_read")[0])

    def test_backup_restore_export_and_support(self):
        self.grant()
        self.assertFalse(self.report(self.server("codex"), summary="This exact text is private")[1])
        rel, = [p.relative_to(self.root) for p in (self.root / meld.FOLDER).glob("*.ndjson")]
        self.assertTrue(support_bundle.preview_support_bundle(self.root, log_files=[self.root / rel])["files"])
        self.assertNotIn("This exact text is private", json.dumps(support_bundle.preview_support_bundle(self.root, log_files=[self.root / rel])))
        backup = self.out / "backup.zip"
        archive.create(self.root, backup)
        restored = self.out / "restored"
        archive.restore(backup, restored)
        exported = Path(export_all.write(self.root, self.out)["folder"]) / "notes"
        for folder in (restored, exported):
            self.assertEqual((folder / rel).read_bytes(), (self.root / rel).read_bytes())


@unittest.skipUnless(test_window._find_chrome(), "needs Chrome")
class Screen(test_upgrade_window.Browser, test_export_all.Base):
    until = test_connect_window.Connect.until
    click = test_connect_window.Connect.click

    def text(self):
        return self.cdp.eval("document.querySelector('#main').innerText")

    def test_the_screen(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        for who in ("codex", "claude-code"):
            self.assertEqual(back.set_assistant_access(who, "read-write", ["work"], None)["status"], "ok")
        codex, claude = meld.Session(back.m1, "codex"), meld.Session(back.m1, "claude-code")
        for session in (codex, claude):
            session.start(); self.addCleanup(session.close)
        self.assertFalse(codex.call("aikb_progress", dict(scope="work/apollo", state="blocked", summary="Checked the <b>import</b> dates",
                                                          open="Two dates disagree.", next_step="Ask which date is right."))[1])
        old = meld.Session(back.m1, "codex")
        self.assertFalse(old.call("aikb_progress", dict(scope="work", state="wrapped up", summary="Wrote the weekly update"))[1])
        self.browse(Aikb2JsBridge(back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Mind Meld')).click()")
        self.until("document.querySelectorAll('.meld-card').length === 2")
        self.picture("meld")
        shown = self.text()
        for words in ("Checked the <b>import</b> dates", "Blocked", "Ask which date is right.", "No report yet", "Wrote the weekly update", "Wrapped up"):
            self.assertIn(words, shown)
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Assistants')).click()")
        self.until("Boolean(document.querySelector('[aria-label=\"Codex takes part in Mind Meld\"]'))")
        self.cdp.eval("document.querySelector('[aria-label=\"Codex takes part in Mind Meld\"]').scrollIntoView({block: 'center'})")
        self.picture("meld-switch")
        self.cdp.eval("document.querySelector('[aria-label=\"Codex takes part in Mind Meld\"]').click()")
        self.until("document.getElementById('toast').innerText.includes('Codex no longer takes part')")
        self.assertEqual({a for a, on in back.meld_overview()["assistants"].items() if on}, {"claude-code"})
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Mind Meld')).click()")
        self.until("document.querySelectorAll('.meld-card').length === 2")
        self.click("Hand over\u2026")
        self.until("Boolean(document.getElementById('msg-body'))")
        self.assertIn("Ask which date is right.\n\nOpen: Two dates disagree.", self.cdp.eval("document.getElementById('msg-body').value"))
        self.assertEqual(self.cdp.eval("document.getElementById('msg-subject').value"), "Next step: Checked the <b>import</b> dates")
        self.assertEqual(self.cdp.eval("document.getElementById('msg-to').value"), "")  # nobody is chosen for the person
        self.cdp.eval("[...document.querySelectorAll('button.go')].find(b => b.textContent.startsWith('Send')).click()")
        self.until("document.getElementById('toast').innerText.includes('Choose who to message')")
        self.picture("meld-hand-over")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Mind Meld')).click()")
        self.until("document.querySelectorAll('.meld-card').length === 2")
        self.click("Delete")
        self.until("document.getElementById('record-dialog').open")
        self.cdp.eval("document.getElementById('record-dialog-confirm').click()")
        self.until("!document.querySelector('#main').innerText.includes('import')")
        self.assertEqual(len(back.meld_overview()["entries"]), 1)

    def test_live_sessions_and_their_switch(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        self.assertEqual(back.set_assistant_access("codex", "read-write", ["work"], None)["status"], "ok")
        now = meld.datetime.now(meld.timezone.utc)
        rows = [dict(app="claude-code", folder="apollo", last_activity=now.isoformat(), request="Fix the <i>date</i> parser",
                     answer="The parser read the day first. I changed it and added a test.", files=["src/dates.py", "tests/test_dates.py"]),
                dict(app="codex", folder="orion", last_activity=(now - meld.timedelta(hours=5)).isoformat(), request="Write the release notes", answer="Done.", files=[]),
                dict(app="codex", last_activity=(now - meld.timedelta(hours=6)).isoformat(), problem="AIKB cannot read this session")]
        with patch.object(meld.meld_live, "sessions", return_value=rows):
            self.browse(Aikb2JsBridge(back), "window.html")
            self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
            menu = "[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('%s')).click()"
            self.cdp.eval(menu % "Mind Meld")
            self.until("document.querySelectorAll('.meld-earlier details').length === 2")
            for words in ("Fix the <i>date</i> parser", "in apollo", "src/dates.py", "Write the release notes", "AIKB cannot read this session"):
                self.assertIn(words, self.text())
            self.picture("meld-live")
            self.cdp.eval(menu % "Assistants")
            box = "document.querySelector('[aria-label=\"Codex may see what other sessions are doing\"]')"
            self.until(f"Boolean({box})")
            self.assertFalse(self.cdp.eval(box + ".checked"))
            for button, allowed in (("cancel", False), ("confirm", True)):
                self.cdp.eval(box + ".click()")
                self.until("document.getElementById('record-dialog').open")
                self.picture("meld-live-ask")
                self.cdp.eval(f"document.getElementById('record-dialog').close('{button}')")
                self.until("!document.getElementById('record-dialog').open")
                if allowed:
                    self.until("document.getElementById('toast').innerText.includes('Codex can see')")
                else:
                    self.until(f"!{box}.checked")  # the switch goes back a moment after the question closes
                self.assertEqual(back.m1._load_grants()["assistants"]["codex"].get("live", False), allowed)

    def test_two_sessions_in_one_folder_and_the_place_on_the_page(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        now = meld.datetime.now(meld.timezone.utc)
        at = lambda hours: (now - meld.timedelta(hours=hours)).isoformat()
        session = lambda sid: dict(assistant="codex", session=sid, folder="apollo", since=at(2), last_used=at(0.1))
        entry = dict(id="e" * 32, assistant="codex", computer="c" * 32, session="s1", ts_utc=at(0.2), scope="work", state="working",
                     summary="Report of the first", open="", next_step="")
        live = [dict(app="codex", key="k1", folder="apollo", last_activity=at(0), request="Asked in a session", answer="", files=[])]
        seen = dict(status="ok", available=True, entries=[entry, dict(entry, id="f" * 32, summary="An older one")], total=2,
                    sessions=[session("s1"), session("s2")], computer="c" * 32, assistants=["codex"])
        with patch.object(type(back), "meld_overview", lambda self: seen), patch.object(meld.meld_live, "sessions", lambda *a, **k: list(live)):
            self.browse(Aikb2JsBridge(back), "window.html")
            self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
            self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Mind Meld')).click()")
            self.until("document.body.innerText.includes('Asked in a session')")
            cards = "[...document.querySelectorAll('.meld-card')].map(c => c.innerText)"
            texts = self.cdp.eval(cards)
            self.assertEqual(len(texts), 2, texts)  # never one card, and no empty one for the second session
            seen["sessions"].append(session("s4"))  # one file does not stand for two sessions
            self.cdp.eval("window.dispatchEvent(new Event('focus'))")
            self.until("document.querySelectorAll('.meld-card').length === 3")
            seen["sessions"].pop()
            self.cdp.eval("window.dispatchEvent(new Event('focus'))")
            self.until("document.querySelectorAll('.meld-card').length === 2")
            self.assertFalse([t for t in texts if "Report of the first" in t and "Asked in a session" in t])
            # What is open stays open, and the keyboard stays on its button
            self.cdp.eval("document.querySelector('details[data-key=\"more s1\"]').open = true, document.querySelector('[data-key^=\"report e\"] [aria-label=\"Delete this report\"]').focus()")
            live[0]["request"] = "Asked next"
            self.cdp.eval("window.dispatchEvent(new Event('focus'))")
            self.until("document.body.innerText.includes('Asked next')")
            self.assertTrue(self.cdp.eval("document.querySelector('details[data-key=\"more s1\"]').open"))
            self.assertEqual(self.cdp.eval("document.activeElement.closest('[data-key]').dataset.key"), "report " + "e" * 32)
            # An older session with a new answer stays open too
            live[0].update(last_activity=at(3))
            self.cdp.eval("window.dispatchEvent(new Event('focus'))")
            self.until("Boolean(document.querySelector('details[data-key=\"file codex k1\"]'))")
            self.cdp.eval("document.querySelector('details[data-key=\"file codex k1\"]').open = true, document.querySelector('details[data-key=\"file codex k1\"] summary').focus()")
            live[0].update(answer="A new answer")
            self.cdp.eval("window.dispatchEvent(new Event('focus'))")
            self.until("document.body.innerText.includes('A new answer')")
            self.assertEqual(self.cdp.eval("document.activeElement.closest('[data-key]').dataset.key"), "file codex k1")
            # An open session without a report is shown, unless a file that is as recent may be its own
            seen["sessions"].append(dict(session("s3"), folder="apollo"))
            self.cdp.eval("window.dispatchEvent(new Event('focus'))")
            self.until("document.body.innerText.includes('No report yet')")
            # The file of a session that ended goes away, also while something is open
            live.clear()
            self.cdp.eval("window.dispatchEvent(new Event('focus'))")
            self.until("!document.body.textContent.includes('Asked next')")

    def test_the_page_follows_the_sessions_by_itself(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        now = meld.datetime.now(meld.timezone.utc)
        live = [dict(app="codex", key=f"k{n}", folder="apollo", last_activity=(now - meld.timedelta(hours=n * 3)).isoformat(),
                     request=f"Request {n}", answer="", files=[]) for n in range(2)]
        looks = []
        with patch.object(meld.meld_live, "sessions", lambda *a, **k: looks.append(1) or [dict(x) for x in live]):
            self.browse(Aikb2JsBridge(back), "window.html")
            self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
            open_page = "[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('%s')).click()"
            self.cdp.eval(open_page % "Mind Meld")
            self.until("document.body.innerText.includes('Request 0')")
            self.cdp.eval("document.querySelector('details[data-key=\"file codex k1\"]').open = true, document.querySelector('details[data-key=\"file codex k1\"] summary').focus()")
            live[0]["answer"] = "It answered meanwhile"
            self.until("document.body.innerText.includes('It answered meanwhile')")  # no click and no focus event
            self.assertTrue(self.cdp.eval("document.querySelector('details[data-key=\"file codex k1\"]').open"))
            self.assertEqual(self.cdp.eval("document.activeElement.closest('[data-key]').dataset.key"), "file codex k1")
            self.picture("meld-follows")
            # Text that the person is selecting stays selected
            self.cdp.eval("getSelection().selectAllChildren(document.querySelector('.meld-said'))")
            live[0]["answer"] = "One more"
            time.sleep(5)
            self.assertFalse(self.cdp.eval("getSelection().isCollapsed || document.body.innerText.includes('One more')"))
            self.cdp.eval("getSelection().removeAllRanges()")
            self.until("document.body.innerText.includes('One more')")
            self.cdp.eval(open_page % "Memories")
            time.sleep(1)
            before = len(looks)
            time.sleep(5)
            self.assertEqual(len(looks), before)  # nothing is read while the page is closed

    def test_nothing_yet(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        self.browse(Aikb2JsBridge(back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Mind Meld')).click()")
        self.until("document.querySelector('#main').innerText.includes('there are no reports yet')")
        self.picture("meld-empty")
        self.assertFalse((self.root / "_runtime").exists())


class MeldSync(test_record_sync.RecordSync):
    def test_a_password_typed_into_the_file_stays_here(self):
        a = self.push_report(self.a, "A wrote")
        file, = (self.a / meld.FOLDER).glob("codex.*.ndjson")
        row = json.loads(file.read_bytes())
        messages._append_line(file, messages._encode_1x_json(dict(row, id=uuid.uuid4().hex, open="ghp_" + "a1B2" * 9)))
        self.assertIn("held back 1", self.ok(self.a)["message"])
        self.assertNotIn(b"ghp_", subprocess.run(["git", "log", "-p", "--all"], cwd=self.a, capture_output=True).stdout)

    def test_a_name_that_only_differs_in_case_is_refused(self):
        self.push_report(self.a, "A wrote")
        self.ok(self.a)
        log = git(self.a, "ls-files", meld.FOLDER).split()[0]
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.a, input=b"not a log", capture_output=True, check=True).stdout.decode().strip()
        git(self.a, "update-index", "--add", "--cacheinfo", f"100644,{blob},{log.replace('/meld/', '/Meld/')}")
        git(self.a, "commit", "-q", "-m", "clash")
        git(self.a, "push", "-q", "origin", "HEAD")
        self.assertEqual(self.sync(self.b)["status"], "log_names")
        self.assertEqual(self.sync(self.a)["status"], "log_names")  # also where it came from

    def test_such_names_do_not_start_a_new_repository_either(self):
        self.push_report(self.a, "A wrote")
        log = next((self.a / meld.FOLDER).glob("*.ndjson")).name
        for folder in ("meld", "Meld"):
            blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.a, input=folder.encode(), capture_output=True, check=True).stdout.decode().strip()
            git(self.a, "update-index", "--add", "--cacheinfo", f"100644,{blob},_runtime/{folder}/{log}")
        git(self.a, "commit", "-q", "-m", "clash")
        empty = self.a.parent / "empty.git"
        subprocess.run(["git", "init", "-q", "--bare", str(empty)], check=True)
        git(self.a, "remote", "add", "empty", str(empty))
        self.assertEqual(self.sync(self.a, remote="empty")["status"], "log_names")
        self.assertEqual(subprocess.run(["git", "for-each-ref"], cwd=empty, capture_output=True).stdout, b"")

    def sync_with_a_commit_halfway(self):
        """Someone commits such a name right after Sync looked at the other side."""
        log = git(self.a, "ls-files", meld.FOLDER).split()[0]
        blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], cwd=self.a, input=b"x", capture_output=True, check=True).stdout.decode().strip()
        real, tips = record_sync._check_remote, []

        def then_commit(*args):
            real(*args)
            if not tips:
                git(self.a, "update-index", "--add", "--cacheinfo", f"100644,{blob},{log.replace('/meld/', '/Meld/')}")
                git(self.a, "commit", "-q", "-m", "clash")
                tips.append(git(self.a, "rev-parse", "HEAD"))

        before = git(self.remote, "rev-parse", "main")
        with patch.object(record_sync, "_check_remote", then_commit):
            self.assertEqual(self.sync(self.a)["status"], "log_names")
        self.assertEqual(git(self.remote, "rev-parse", "main"), before)
        self.assertEqual([git(self.a, "rev-parse", "HEAD")], tips)  # nothing was merged into it

    def test_a_commit_made_before_the_upload_is_looked_at_too(self):
        self.push_report(self.a, "A wrote")
        self.ok(self.a)
        self.push_report(self.a, "A wrote more")
        self.sync_with_a_commit_halfway()

    def test_a_commit_made_before_the_merge_is_looked_at_too(self):
        self.push_report(self.a, "A wrote")
        self.ok(self.a)
        self.ok(self.b)
        self.push_report(self.b, "B wrote")
        self.ok(self.b)
        self.push_report(self.a, "A wrote more")
        self.sync_with_a_commit_halfway()

    def test_an_ignored_log_is_said(self):
        (self.a / ".gitignore").write_text("_runtime/\n", encoding="utf-8")
        git(self.a, "add", ".gitignore"); git(self.a, "commit", "-q", "-m", "ignore")
        self.push_report(self.a, "A wrote")
        self.assertIn("Progress reports stay on this computer", self.ok(self.a)["message"])
        self.assertEqual(git(self.a, "ls-files", meld.FOLDER), "")

    def push_report(self, root, text):
        back = Aikb2PreviewBackend(root, pd.staging_dir(), pd.state_dir())
        self.assertEqual(back.set_assistant_access("codex", "read-write", ["work"], None)["status"], "ok")
        self.assertFalse(meld.Session(back.m1, "codex").call("aikb_progress",
                         dict(scope="work", state="working", summary=text))[1])
        return back

    def test_reports_and_tombstones_sync_both_ways(self):
        a = self.push_report(self.a, "A wrote")
        b = self.push_report(self.b, "B wrote")
        self.assertFalse(notes_sync.look(self.a)["files"])
        self.ok(self.a)
        self.ok(self.b)
        self.ok(self.a)
        for back, other in ((a, "B wrote"), (b, "A wrote")):
            self.assertIn("as of the last sync", meld.Session(back.m1, "codex").call("aikb_mind_meld", {})[0])
            rows = back.meld_overview()["entries"]
            self.assertEqual({row["summary"] for row in rows}, {"A wrote", "B wrote"})
            self.assertEqual(len({row["computer"] for row in rows}), 2)
            ident = next(row["id"] for row in rows if row["summary"] == other)
            self.assertEqual(back.meld_delete(ident)["status"], "ok")
        self.ok(self.a)
        self.ok(self.b)
        self.ok(self.a)
        for root, back in ((self.a, a), (self.b, b)):
            self.assertEqual(back.meld_overview()["entries"], [])
            self.assertEqual(len(git(root, "ls-files", meld.FOLDER).splitlines()), 4)

for name in dir(test_record_sync.RecordSync):  # only this file's own tests
    if name.startswith("test_") and name not in MeldSync.__dict__:
        setattr(MeldSync, name, None)
