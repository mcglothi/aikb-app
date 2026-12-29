"""The history of sessions as the window reads, searches and deletes it, with synthetic sessions only."""
import json
import os
from pathlib import Path
import threading
import time
import unittest
from unittest.mock import patch

import test_connect_window
import test_export_all
import test_session_history
import test_upgrade_window
import test_window
from aikb_app import app_settings, history_window, platform_dirs as pd, session_history as history
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend

ID, OLD = test_session_history.ID, test_session_history.OLD
WHEN = "2026-12-24T10:00:00Z"


class Owner(history_window.HistoryOwner, app_settings.SettingsOwner):
    pass


def lines(*rows):
    return b"".join(json.dumps(r).encode() + b"\n" for r in rows)


def said(role, content, **more):
    return dict(type=role, cwd="/work/demo", timestamp=WHEN, message=dict(role=role, content=content), **more)


def item(kind, **more):
    return dict(type="response_item", timestamp=WHEN, payload=dict(type=kind, **more))


class History(test_session_history.Kept):
    def setUp(self):
        super().setUp()
        self.owner = Owner()
        history_window._seen.clear()

    def read_all(self, key):
        at, items, pages = 0, [], 0
        while at is not None:
            page = self.owner.history_read(key, at)
            self.assertEqual(page["status"], "ok", page)
            items, at, pages = items + page["items"], page["next"], pages + 1
        return items, pages

    def one(self):
        row, = self.owner.history_overview()["sessions"]
        return row

    def test_claude_shows_everything_that_happened(self):
        self.claude(lines(
            said("user", "<system-reminder>hidden rule</system-reminder>Fix the dates"),
            said("user", "<command-name>/x</command-name>"), said("user", "a summary", isCompactSummary=True),
            said("assistant", [dict(type="thinking", thinking="It is the zone"), dict(type="text", text="I will look."),
                               dict(type="tool_use", name="Bash", input=dict(command="ls -la", description="List")),
                               dict(type="tool_use", name="Edit", input=dict(file_path="/w/a.py", old_string="1", new_string="2"))]),
            said("user", [dict(type="tool_result", content=[dict(type="text", text="a.py"), dict(type="image", source={})]), dict(type="tool_result", content="done")]),
            dict(type="file-history-snapshot", snapshot={})) + b"not json\n")
        self.run_()
        items, _ = self.read_all(self.one()["parts"][0]["key"])
        self.assertEqual([(i["kind"], i["tool"], i["text"]) for i in items], [
            ("person", "", "Fix the dates"), ("app", "", "<command-name>/x</command-name>"), ("app", "", "a summary"), ("thinking", "", "It is the zone"),
            ("assistant", "", "I will look."), ("tool", "Bash", "ls -la"), ("tool", "Edit", "file_path: /w/a.py\nold_string: 1\nnew_string: 2"),
            ("output", "", "a.py\n[picture]"), ("output", "", "done")])
        self.assertEqual(items[0]["when"], WHEN)

    def test_codex_shows_each_thing_once(self):
        self.codex(lines(
            dict(type="session_meta", payload=dict(id="x", cwd="/work/demo")),
            item("message", role="developer", content=[dict(type="input_text", text="rules")]),
            item("message", role="user", content=[dict(type="input_text", text="Fix the dates")]),
            dict(type="event_msg", payload=dict(type="user_message", message="Fix the dates")),
            item("reasoning", summary=[dict(type="summary_text", text="Zones")]),
            item("function_call", name="exec_command", arguments='{"cmd": "ls", "yield": 1}'), item("function_call_output", output="a.py"),
            item("local_shell_call", action=dict(type="exec", command=["git", "status"])),
            item("custom_tool_call", name="apply_patch", input="*** Begin Patch"), item("custom_tool_call_output", output=[dict(type="input_text", text="ok")]),
            dict(type="event_msg", payload=dict(type="item_completed", item=dict(type="FileChange", changes={"/w/a.py": {}}))),
            item("message", role="assistant", content=[dict(type="output_text", text="Done")])))
        self.run_()
        self.assertEqual([(i["kind"], i["tool"], i["text"]) for i in self.read_all(self.one()["parts"][0]["key"])[0]], [
            ("app", "", "rules"), ("person", "", "Fix the dates"), ("thinking", "", "Zones"), ("tool", "exec_command", "ls"), ("output", "", "a.py"),
            ("tool", "shell", "git status"), ("tool", "apply_patch", "*** Begin Patch"), ("output", "", "ok"), ("files", "", "/w/a.py"), ("assistant", "", "Done")])

    def test_pages_and_pieces_lose_and_repeat_nothing(self):
        self.claude(lines(*(said("user", f"number {n} " + "é" * (n % 50)) for n in range(500))))
        with patch.object(history, "PIECE", 1000):
            self.run_()
        for limit in (history_window.READ, 700):
            with patch.object(history_window, "READ", limit):
                items, pages = self.read_all(self.one()["parts"][0]["key"])
            self.assertEqual([i["text"].split(" ")[1] for i in items], [str(n) for n in range(500)])
            self.assertGreater(pages, 5)

    def test_long_things_are_cut_and_said_so(self):
        self.claude(lines(said("user", "x" * 30_000), said("user", "y" * 5000), said("user", "after")))
        self.run_()
        items, _ = self.read_all(self.one()["parts"][0]["key"])
        self.assertEqual([(len(i["text"]), i["left"]) for i in items], [(20_000, 10_000), (5000, 0), (5, 0)])
        with patch.object(history_window, "LONGEST", 10_000), patch.object(history, "PIECE", 1000):
            self.owner.history_delete_all()
            self.switch(True)
            self.run_()
            self.assertEqual([i["text"][:5] for i in self.read_all(self.one()["parts"][0]["key"])[0]], ["yyyyy", "after"])
        self.assertEqual(self.owner.history_delete_all()["status"], "ok")
        self.switch(True)
        self.claude(lines(said("user", "z" * 5000))[:-1])  # one line that never ends
        with patch.object(history_window, "LONGEST", 1500), patch.object(history_window, "READ", 1000), patch.object(history, "PIECE", 1000):
            self.run_()
            self.assertEqual(self.read_all(self.one()["parts"][0]["key"])[0], [])

    def test_helpers_and_long_answers_belong_to_their_session(self):
        self.claude(lines(said("user", "Main request")))
        self.claude(lines(said("user", "Helper work", isSidechain=True)), name=f"{ID}/subagents/agent-1.jsonl", when=OLD + 5)
        self.claude("a needle in a long answer\nsecond".encode(), name=f"{ID}/tool-results/r.txt")
        self.run_()
        row = self.one()
        self.assertEqual((row["title"], row["place"], row["changed"]), ("Main request", "demo", OLD + 5))
        self.assertEqual([p["label"] for p in row["parts"]], ["", "subagents/agent-1.jsonl", "tool-results/r.txt"])
        self.assertEqual([i["text"] for i in self.read_all(row["parts"][2]["key"])[0]], ["a needle in a long answer", "second"])
        hit, = self.owner.history_search("NEEDLE")["matches"]
        self.assertEqual((hit["session"]["id"], hit["key"]), (row["id"], row["parts"][2]["key"]))
        self.assertEqual(self.owner.history_delete(row["id"])["status"], "ok")
        self.assertEqual(self.owner.history_overview()["total"], 0)
        self.assertEqual(self.run_()["added"], 0)

    def test_search_finds_words_however_they_are_written(self):
        self.claude(lines(said("user", 'Say "Zoë" and C:\\Temp\nnow'), said("assistant", [dict(type="text", text="ÉCOLE")]), said("user", "İSTANBUL and \u212aIſS a/b"))
                    + lines(said("user", "\u212aOALA")).replace(b"\\u212a", b"\\u212A"))
        self.codex(json.dumps(item("message", role="user", content=[dict(type="input_text", text="Zoë again")]), ensure_ascii=False).encode() + b"\n")
        self.run_()
        for text, count in (("zoë", 2), ('"zoë" AND', 1), ("c:\\temp", 1), ("école", 1), ("temp now", 0), ("istanbul", 1), ("kiss", 1), ("koala", 1), ("a/b", 1), ("isSidechain", 0), ("timestamp", 0), (".*", 0)):
            with self.subTest(text=text):
                self.assertEqual(len(self.owner.history_search(text)["matches"]), count)
        hit = self.owner.history_search("école")["matches"][0]
        self.assertEqual(self.owner.history_read(hit["key"], hit["at"])["items"][0]["text"], "ÉCOLE")
        self.assertEqual(self.owner.history_search(" z ")["status"], "error")

    def test_a_search_goes_on_where_its_time_ran_out(self):
        for n in range(6):
            self.claude(lines(*(said("user", f"row {i}") for i in range(20)), said("user", "the needle")), name=f"{ID[:-1]}{n}.jsonl", when=OLD + n)
        self.run_()
        after, found, rounds = None, [], 0
        with patch.object(history_window, "LOOK", -1):
            while rounds < 1000:
                got = self.owner.history_search("needle", after)
                found, after, rounds = found + got["matches"], got["next"], rounds + 1
                if after is None:
                    break
        self.assertGreater(rounds, 6)
        self.assertEqual([f["session"]["changed"] for f in found], [OLD + n for n in reversed(range(6))])
        with patch.object(history_window, "FOUND", 4):
            first = self.owner.history_search("needle")
            rest = self.owner.history_search("needle", first["next"])
        self.assertEqual((len(first["matches"]), len(rest["matches"]), rest["next"]), (4, 2, None))
        self.assertEqual(self.owner.history_search("needle", [0, "gone", "gone", 0, 0])["matches"], [])

    def test_a_search_goes_on_when_its_place_is_gone(self):
        for n in range(4):
            self.claude(lines(said("user", "the needle")), name=f"{ID[:-1]}{n}.jsonl", when=OLD + n)
        self.run_()
        with patch.object(history_window, "FOUND", 2):
            first = self.owner.history_search("needle")
        self.assertEqual(self.owner.history_delete(first["next"][1])["status"], "ok")
        self.claude(lines(said("user", "a newer needle")), name=f"{ID[:-1]}9.jsonl", when=OLD + 9)
        self.run_()
        rest = self.owner.history_search("needle", first["next"])
        self.assertEqual([m["session"]["changed"] for m in first["matches"] + rest["matches"]], [OLD + 3, OLD + 2, OLD])

    def test_what_an_app_rewrote_can_still_be_read_and_a_page_stays_in_its_copy(self):
        self.claude(lines(*(said("user", f"old {n}") for n in range(100))))
        self.run_()
        page = self.owner.history_read(self.one()["parts"][0]["key"])
        self.claude(lines(*(said("user", f"new {n}") for n in range(100))), when=OLD + 5)
        self.run_()
        now, before = self.one()["parts"]
        self.assertEqual((now["earlier"], before["earlier"]), (False, True))
        rest = self.owner.history_read(now["key"], page["next"], page["version"])
        self.assertEqual([i["text"] for i in page["items"] + rest["items"]], [f"old {n}" for n in range(100)])
        self.assertEqual(self.owner.history_read(now["key"])["items"][0]["text"], "new 0")
        self.assertEqual(self.owner.history_read(now["key"], page["next"], 7)["status"], "gone")
        hit, = self.owner.history_search("old 7")["matches"]
        self.assertEqual(self.owner.history_read(hit["key"], hit["at"], hit["version"])["items"][0]["text"], "old 7")

    def test_off_is_off_when_the_answer_comes(self):
        for n in range(20):
            self.claude(lines(said("user", f"session {n}")), name=f"{ID[:-2]}{n:02}.jsonl", when=OLD + n)
        real = history._write

        def slow(*args):
            time.sleep(0.03)
            real(*args)
        with patch.object(history, "_write", slow):
            self.owner.start_history()
            self.addCleanup(self.owner.close_history)
            deadline = time.time() + 5
            while not self.owner.history_overview()["total"] and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(self.owner.history_switch(False)["status"], "ok")
            before = sorted((str(p), p.stat().st_mtime_ns) for p in history.root().rglob("*") if p.is_file())
            time.sleep(0.3)
            self.assertEqual(sorted((str(p), p.stat().st_mtime_ns) for p in history.root().rglob("*") if p.is_file()), before)
        self.assertLess(self.owner.history_overview()["total"], 20)

    def test_off_waits_for_the_very_first_copy_and_says_when_it_cannot(self):
        self.claude(lines(said("user", "first")))
        opened, go = threading.Event(), threading.Event()
        real = history._open

        def slow(path):
            opened.set()
            go.wait(5)
            return real(path)
        with patch.object(history, "_open", slow):
            copy = threading.Thread(target=history.run)
            copy.start()
            self.assertTrue(opened.wait(5))
            threading.Timer(0.4, go.set).start()
            began = time.time()
            self.assertEqual(self.owner.history_switch(False)["status"], "ok")
            self.assertGreater(time.time() - began, 0.3)
            copy.join(5)
        self.assertEqual(list(history.root().rglob("*.xz")), [])
        with patch.object(self.owner, "_quietly", return_value=None):
            self.assertEqual(self.owner.history_switch(False)["status"], "error")
        self.assertFalse(app_settings.read()["keep_history"])

    def test_a_long_line_stays_hidden_when_a_page_begins_inside_it(self):
        self.claude(b"x" * 50 + b"\nshort\n")
        self.run_()
        key = self.one()["parts"][0]["key"]
        self.assertEqual([line for _, _, line in history_window._lines(key, 0, 20)], [b"", b"short"])
        self.assertEqual([line for _, _, line in history_window._lines(key, 0, 51)], [b"short"])
        self.assertEqual(self.owner.history_delete_all()["status"], "ok")
        self.switch(True)
        self.claude(b"y" * 50 + b"\nshort\n")
        with patch.object(history, "PIECE", 10):
            self.run_()
            for at in range(1, 57):  # also where a piece begins: every step goes on
                steps = [(start, end) for start, end, _ in history_window._lines(key, 0, at)]
                self.assertTrue(steps and all(end > start for start, end in steps), at)

    def test_a_history_that_may_not_be_read_makes_nobody_wait_for_each_session(self):
        for n in range(20):
            self.claude(lines(said("user", f"session {n}")), name=f"{ID[:-2]}{n:02}.jsonl", when=OLD + n)
        self.run_()
        history_window._seen.clear()
        with patch.object(history, "TRIES", 5), patch.object(history, "_refused", 0.0), patch.object(Path, "read_text", side_effect=PermissionError("no")):
            began = time.time()
            self.assertEqual(self.owner.history_overview()["total"], 0)
            self.assertLess(time.time() - began, 1)
        self.assertEqual(self.owner.history_overview()["total"], 20)

    def test_an_index_that_could_not_be_read_once_is_read_again(self):
        self.claude(lines(said("user", "one")))
        self.run_()
        with patch.object(history, "_index", return_value=None):
            self.assertEqual(self.owner.history_overview()["total"], 0)
        self.assertEqual(self.owner.history_overview()["total"], 1)

    def test_settings_changed_at_the_same_time_all_stay(self):
        real = app_settings.read

        def slow():
            found = real()
            time.sleep(0.05)
            return found
        with patch.object(app_settings, "read", slow):
            both = [threading.Thread(target=self.owner.set_app_setting, args=a) for a in (("keep_history", False), ("advanced", True), ("update_check", "weekly"))]
            [t.start() for t in both], [t.join() for t in both]
        self.assertEqual({k: app_settings.read()[k] for k in ("keep_history", "advanced", "update_check")}, dict(keep_history=False, advanced=True, update_check="weekly"))

    def test_filters_pages_and_a_compressed_session(self):
        self.claude(lines(said("user", "one")))
        self.codex(b"\x28\xb5\x2f\xfd", name="rollout-z.jsonl.zst")
        self.run_()
        got = self.owner.history_overview(app="codex")
        self.assertEqual((got["total"], got["matching"], got["apps"], got["folders"]), (2, 1, ["claude-code", "codex"], ["/work/demo"]))
        self.assertEqual(self.owner.history_read(got["sessions"][0]["parts"][0]["key"])["status"], "packed")
        self.assertEqual(self.owner.history_overview(folder="/work/demo")["matching"], 1)
        with patch.object(history_window, "PAGE", 1):
            first = self.owner.history_overview()
            second = self.owner.history_overview(start=first["next"])
        self.assertEqual((first["next"], second["next"], len({first["sessions"][0]["id"], second["sessions"][0]["id"]})), (1, None, 2))

    def test_damage_and_nonsense_do_not_break_the_window(self):
        self.claude(lines(said("user", "first"), said("user", "second " * 100)))
        with patch.object(history, "PIECE", 200):
            self.run_()
        key = self.one()["parts"][0]["key"]
        sorted((history.root() / key).glob("*.xz"))[1].write_bytes(b"broken")
        page = self.owner.history_read(key)
        self.assertEqual((page["status"], [i["text"] for i in page["items"]]), ("error", ["first"]))
        got = self.owner.history_search("second")
        self.assertEqual((got["matches"], got["problems"], got["next"]), ([], 1, None))
        for bad in ("../../etc", None, "0" * 24, 5):
            self.assertEqual(self.owner.history_read(bad)["status"], "gone")
        self.assertEqual(self.owner.history_read(key, "x")["status"], "error")

    def test_deleting_all_stops_and_leaves_nothing_but_the_sessions_of_the_apps(self):
        path = self.claude(lines(said("user", "one")))
        self.run_()
        self.assertTrue(history.any_kept())
        self.assertEqual(self.owner.history_delete_all()["status"], "ok")
        self.assertEqual([p.name for p in history.root().iterdir()], ["lock"])
        self.assertFalse(history.on())
        self.assertFalse(history.any_kept())
        self.assertTrue(path.exists())
        self.switch(True)
        self.assertGreater(self.run_()["added"], 0)

    def test_a_deletion_does_not_wait_for_a_long_copy_which_then_goes_on(self):
        for n in range(3):
            self.claude(lines(said("user", f"session {n}")), name=f"{ID[:-1]}{n}.jsonl", when=OLD + n)
        self.run_()
        many = [self.claude(lines(said("user", "more")), name=f"{ID[:-2]}{n:02}.jsonl", when=OLD + 100 + n) for n in range(10, 40)]
        real = history._copy

        def slow(*args):
            time.sleep(0.05)
            return real(*args)
        with patch.object(history, "_copy", slow):
            self.owner.start_history()
            self.addCleanup(self.owner.close_history)
            deadline = time.time() + 5
            while not self.owner.history_overview()["copying"] and time.time() < deadline:
                time.sleep(0.01)
            victim = next(s for s in self.owner.history_overview()["sessions"] if s["title"] == "session 1")
            begun = time.time()
            self.assertEqual(self.owner.history_delete(victim["id"])["status"], "ok")
            self.assertLess(time.time() - begun, 1.2)
            deadline = time.time() + 20
            while self.owner.history_overview()["total"] < 2 + len(many) and time.time() < deadline:
                time.sleep(0.05)
        rows = self.owner.history_overview()["sessions"]
        self.assertEqual(len(rows), 2 + len(many))
        self.assertNotIn("session 1", [r["title"] for r in rows])

    def test_the_switch_starts_a_copy_at_once_and_closing_is_quick(self):
        self.switch(False)
        self.claude(lines(said("user", "one")))
        self.owner.start_history()
        time.sleep(0.1)
        self.assertEqual(self.owner.history_overview()["total"], 0)
        self.assertEqual(self.owner.history_switch(True)["status"], "ok")
        deadline = time.time() + 5
        while not self.owner.history_overview()["total"] and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.owner.history_overview()["total"], 1)
        begun = time.time()
        self.owner.close_history()
        self.assertLess(time.time() - begun, 1)
        self.assertFalse(self.owner._history.thread.is_alive())

    def test_no_assistant_can_ask_for_it(self):
        app = Path(history_window.__file__).parent
        for path in app.rglob("*.py"):
            if path.name not in ("session_history.py", "history_window.py", "app.py", "backend.py", "main.py", "record_owner.py", "backup_window.py"):
                self.assertNotRegex(path.read_text(encoding="utf-8"), r"session_history(?!\.py)|history_window|history_(?:read|search|overview)", path)


@unittest.skipUnless(test_window._find_chrome(), "needs Chrome")
class Screen(test_upgrade_window.Browser, test_export_all.Base):
    until = test_connect_window.Connect.until
    menu = "[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('%s'))"

    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ, CLAUDE_CONFIG_DIR=str(self.base / "claude"), CODEX_HOME=str(self.base / "codex"))
        env.start()
        self.addCleanup(env.stop)

    def put(self, name, data, when):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (when, when))

    def text(self):
        return self.cdp.eval("document.querySelector('#main').innerText")

    def click(self, what):
        self.cdp.eval(f"document.querySelector({json.dumps(what)}).click()")

    def test_the_screen(self):
        now = time.time() - 3600
        rows = [said("user", "Fix the <b>dates</b> in the import"), said("assistant", [dict(type="text", text="I will look at the parser."), dict(type="tool_use", name="Bash", input=dict(command="grep -rn parse src"))]),
                said("user", [dict(type="tool_result", content="src/a.py:4: parse()\n" * 30)]), said("assistant", [dict(type="text", text="The zone was missing.")])]
        self.put(f"claude/projects/demo/{ID}.jsonl", lines(*rows, *(said("user", f"Step {n}") for n in range(90)), said("user", "The hidden needle")), now)
        self.put(f"claude/projects/demo/{ID}/subagents/agent-7.jsonl", lines(said("user", "Helper work", isSidechain=True)), now)
        self.put("codex/sessions/2026/12/24/rollout-b.jsonl", lines(dict(type="session_meta", payload=dict(id="x", cwd="/work/other")),
                 item("message", role="user", content=[dict(type="input_text", text="Write the weekly update")])), now - 90_000)
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        back.start_history()
        self.addCleanup(back.close_history)
        self.browse(Aikb2JsBridge(back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.assertFalse(self.cdp.eval("Boolean(" + self.menu % "History" + ")"))
        self.cdp.eval(self.menu % "Settings" + ".click()")
        self.until("Boolean(document.getElementById('setting-keep_history'))")
        self.picture("past-settings")
        self.assertFalse(history.root().exists())
        self.click("#setting-keep_history")
        self.until("Boolean(" + self.menu % "History" + ") && document.getElementById('setting-keep_history').checked")
        self.cdp.eval(self.menu % "History" + ".click()")
        self.until("document.querySelectorAll('#main .row').length === 2 && document.getElementById('past-state').innerText.includes('last copied')", )
        shown = self.text()
        for words in ("Fix the <b>dates</b> in the import", "Write the weekly update", "Claude Code", "Codex", "demo", "2 sessions"):
            self.assertIn(words, shown)
        self.picture("past-list")

        self.click("#main .row")
        self.until("Boolean(document.getElementById('past-items'))")
        self.assertIn("I will look at the parser.", self.text())
        self.assertIn("grep -rn parse src", self.text())
        self.assertNotIn("src/a.py:4: parse()\nsrc/a.py", self.text())  # a result stays folded
        self.assertEqual(self.cdp.eval("document.activeElement.dataset.focus"), "back")
        self.picture("past-open")
        self.assertNotIn("The hidden needle", self.text())
        self.click("#past-more")
        self.until("document.querySelector('#main').innerText.includes('The hidden needle')")
        self.assertIn("End of the session", self.text())
        self.assertEqual(self.cdp.eval("document.querySelectorAll('.past-said').length"), 94)
        self.cdp.eval("(() => { const s = document.getElementById('past-part'); s.selectedIndex = 1; s.dispatchEvent(new Event('change')) })()")
        self.until("document.querySelector('#main').innerText.includes('Helper work')")
        self.cdp.eval("window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
        self.until("document.querySelectorAll('#main .row').length === 2")

        typing = "(() => { const q = document.getElementById('past-q'); q.focus(); q.value = %s; q.dispatchEvent(new Event('input')) })()"
        self.cdp.eval(typing % "'NEEDLE'")
        self.until("document.querySelectorAll('#main .row').length === 1 && document.querySelector('#main .row').innerText.includes('hidden needle')")
        self.assertEqual(self.cdp.eval("document.activeElement.id"), "past-q")
        self.picture("past-search")
        self.click("#main .row")
        self.until("Boolean(document.getElementById('past-begin'))")
        self.assertEqual(self.cdp.eval("document.querySelectorAll('.past-said').length"), 1)
        self.click("#past-begin")
        self.until("document.querySelector('#main').innerText.includes('I will look at the parser.')")
        self.click(".top [data-focus=back]")
        self.until("Boolean(document.getElementById('past-q'))")
        self.cdp.eval(typing % "'nowhere at all'")
        self.until("document.querySelector('#main').innerText.includes('No session has these words')")
        self.cdp.eval(typing % "''")
        self.until("document.querySelectorAll('#main .row').length === 2")

        self.cdp.eval("[...document.querySelectorAll('#main .row')].find(r => r.innerText.includes('weekly')).click()")
        self.until("Boolean(document.getElementById('past-delete'))")
        self.click("#past-delete")
        self.until("document.getElementById('record-dialog').open")
        self.click("#record-dialog-confirm")
        self.until("document.querySelectorAll('#main .row').length === 1")
        self.assertNotIn("weekly", self.text())
        self.cdp.eval("document.querySelector('.past-all').open = true")
        self.click("#past-delete-all")
        self.until("document.getElementById('record-dialog').open")
        self.click("#record-dialog-confirm")
        self.until("Boolean(document.getElementById('past-on')) && !document.querySelector('#main .row')")
        self.assertFalse(history.any_kept() or history.on())
        self.assertTrue((self.base / f"claude/projects/demo/{ID}.jsonl").exists())
        self.picture("past-off")
