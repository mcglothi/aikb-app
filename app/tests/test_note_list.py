"""The notes in the window: the same files as in search, whole, and nothing outside the AIKB."""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import github_setup, memory_store as ms, note_list
from aikb_app.app import Aikb2JsBridge
import test_connect_window
import test_first_steps
import test_upgrade_window
import test_window


class Base(test_first_steps.FirstSteps):
    def note(self, path, text):
        file = self.a / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        return file

    def paths(self, answer):
        self.assertEqual(answer["status"], "ok")
        return [n["path"] for n in answer["notes"]]


for name in [n for n in dir(test_first_steps.FirstSteps) if n.startswith("test_")]:
    setattr(Base, name, None)


class Notes(Base):
    def test_sorts_before_paging_with_equal_keys_and_no_date(self):
        dates = {"a": "file dated 2026-01-01", "b": "changed 2026-02-05",
                 "c": "changed before 2026-02-05", "d": "file dated 2026-03-02", "e": ""}
        for name in dates:
            self.note(f"personal/{name}.md", name)
        back = self.backend()

        def labels(root, rows):
            return [dict(row, changed=dates[Path(row["target_file"]).stem]) for row in rows]

        with mock.patch.object(note_list, "PAGE", 2), mock.patch.object(note_list.note_dates, "label", side_effect=labels):
            for sort, expected in [("name", "abcde"), ("oldest", "abcde"), ("newest", "dbcae")]:
                with self.subTest(sort=sort):
                    rows, cursor = [], None
                    for length in (2, 2, 1):
                        result = back.note_list(sort=sort, after=cursor)
                        page = self.paths(result)
                        self.assertEqual(len(page), length)
                        rows.extend(Path(path).stem for path in page)
                        cursor = result["next"]
                    self.assertIsNone(cursor)
                    self.assertEqual("".join(rows), expected)

    def test_lists_searches_and_reads(self):
        self.note("personal/tea.md", "---\ntitle: x\n---\n# Tea time\nRygel drinks OOLONG.\n")
        self.note("work/apollo/plan.md", "no heading, launch in May")
        self.note("loose.md", "# Loose\nx")
        self.note("docs/setup.md", "# Setup\noolong")
        for guide in ("README.md", "personal/README.md", "AGENTS.md", "_index.md"):
            self.note(guide, "# Guide\noolong")
        self.note("personal/.hidden/x.md", "oolong")
        self.note("_agents/x.md", "oolong")
        self.note("personal/x.txt", "oolong")
        back = self.backend()
        got = back.note_list()
        self.assertEqual(self.paths(got), ["loose.md", "personal/tea.md", "work/apollo/plan.md"])
        self.assertEqual([n["title"] for n in got["notes"]], ["Loose", "Tea time", "plan"])
        self.assertEqual((got["total"], got["found"], got["next"], got["guides"]), (3, 3, None, 5))
        self.assertEqual(got["folders"], [{"name": name, "count": 1, "closed": False} for name in ("", "personal", "work")])
        self.assertRegex(got["notes"][1]["changed"], r"^file dated \d{4}-")
        self.assertEqual(self.paths(back.note_list("oolong rygel")), ["personal/tea.md"])
        self.assertEqual(self.paths(back.note_list("APOLLO may")), ["work/apollo/plan.md"])
        self.assertEqual(self.paths(back.note_list("", "")), ["loose.md"])
        self.assertEqual(self.paths(back.note_list("", "work")), ["work/apollo/plan.md"])
        self.assertEqual(len(self.paths(back.note_list("", None, True))), 5)
        self.note("personal/tea.md", "# Coffee\nnow longer than before, so that every system sees it")
        self.assertEqual(self.paths(back.note_list("rygel")), [])
        self.assertEqual(back.note_read("personal/tea.md")["title"], "Coffee")

    def test_the_person_sees_all_and_is_told_what_assistants_do_not(self):
        secret = "password: " + "hunter2-correct-horse"
        self.note("personal/wifi.md", "# Wifi\n" + secret + "\n")
        self.note("personal/plain.md", "# Plain\nfine\n")
        back = self.backend()
        got = back.note_read("personal/wifi.md")
        self.assertIn(secret, got["text"])
        self.assertTrue(got["hidden"])
        self.assertFalse(back.note_read("personal/plain.md")["hidden"])

    def test_only_notes_can_be_read_or_shown(self):
        outside = self.base / "outside.md"
        outside.write_text("private")
        self.note("personal/a.md", "a")
        self.note("_agents/x.md", "x")
        bad = ["../outside.md", str(outside), "personal/../../outside.md", "personal\\a.md", "_agents/x.md", ".aikb/workspace.json", "personal", "", None, 3, ["personal/a.md"], "personal/none.md", "a\0.md"]
        try:
            (self.a / "personal/link.md").symlink_to(outside)
            (self.a / "linked").symlink_to(self.base, target_is_directory=True)
            bad += ["personal/link.md", "linked/outside.md"]
        except OSError:
            pass  # Windows without the right to make links
        back, shown = self.backend(), []
        with mock.patch.object(note_list, "reveal", shown.append):
            for path in bad:
                self.assertEqual(back.note_read(path)["status"], "error", path)
                self.assertEqual(back.note_show_file(path)["status"], "error", path)
            self.assertEqual(shown, [])
            self.assertEqual(back.note_show_file("personal/a.md")["status"], "ok")
        self.assertEqual(shown, [self.a / "personal/a.md"])
        self.assertEqual(self.paths(back.note_list()), ["personal/a.md"])

    def test_large_and_odd_files(self):
        self.note("personal/big.md", "# Big\n" + "x" * (note_list.notes.MAX_FILE_BYTES + 1))
        (self.a / "personal/odd.md").write_bytes(b"\xef\xbb\xbf# Odd\n\xff\xfe tail")
        back = self.backend()
        self.assertEqual([n["title"] for n in back.note_list()["notes"]], ["big", "Odd"])
        self.assertEqual(back.note_read("personal/big.md")["message"], note_list.WORDS["large"])
        self.assertIn("tail", back.note_read("personal/odd.md")["text"])

    def test_two_thousand_notes_come_in_pages(self):
        for i in range(2100):
            self.note(f"projects/p{i % 40:02}/n{i:04}.md", f"# Note {i}\n" + "some words here\n" * 40 + f"needle{i}\n")
        back = self.backend()
        times, seen, after = [], [], None
        while after is not None or not seen:
            start = time.perf_counter()
            got = back.note_list(after=after)
            times.append(time.perf_counter() - start)
            seen += self.paths(got)
            after = got["next"]
        self.assertEqual((len(seen), len(set(seen)), got["total"]), (2100, 2100, 2100))
        start = time.perf_counter()
        self.assertEqual(len(self.paths(back.note_list("needle2099"))), 1)
        first = time.perf_counter() - start
        start = time.perf_counter()
        back.note_list("needle2098")
        print(f"\nnote list: first page {times[0]:.2f}s, others up to {max(times[1:]):.2f}s, first search {first:.2f}s, next {time.perf_counter() - start:.2f}s", file=sys.stderr)
        self.assertLess(times[0], 10)

    def test_pages_stay_right_while_files_change(self):
        for i in range(101):
            self.note(f"work/{i:03}.md", "x")
        back = self.backend()
        first = back.note_list()
        self.note("work/000-new.md", "x")
        (self.a / "work/001.md").unlink()
        self.assertEqual(self.paths(back.note_list(after=first["next"])), ["work/100.md"])

    def test_a_folder_that_assistants_cannot_have_is_still_shown(self):
        self.note("My Notes/plan.md", "# Plan")
        self.note("node_modules/x/readme2.md", "x")
        back = self.backend()
        got = back.note_list()
        self.assertEqual(self.paths(got), ["My Notes/plan.md"])
        self.assertEqual(got["folders"], [{"name": "My Notes", "count": 1, "closed": True}])
        self.assertEqual(back.note_read("My Notes/plan.md")["title"], "Plan")
        self.assertEqual(back.note_read("my notes/plan.md")["status"], "error")

    def test_dates_never_start_git_that_is_not_there(self):
        self.note("personal/a.md", "a")
        back = self.backend()
        with mock.patch.object(note_list.note_dates.filelock, "git_executable", lambda: None), mock.patch.object(note_list.note_dates.subprocess, "run") as run:
            self.assertEqual(note_list.note_dates._git(self.a, "log"), None)
            self.assertEqual(self.paths(back.note_list()), ["personal/a.md"])
            run.assert_not_called()

    def test_git_ready_never_opens_the_installer(self):
        with mock.patch.object(github_setup.filelock, "git_executable", lambda: None), mock.patch.object(github_setup.subprocess, "run") as run:
            self.assertFalse(github_setup.git_ready())
            run.assert_not_called()
        self.assertTrue(github_setup.git_ready())
        with mock.patch.object(github_setup.subprocess, "run", return_value=mock.Mock(returncode=69)):  # the license was not agreed to
            self.assertFalse(github_setup.git_ready())


@unittest.skipUnless(test_window._find_chrome(), "no browser")
class Window(Base):
    def open(self):
        self.bridge = Aikb2JsBridge(self.backend())
        self.browse(self.bridge, "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")

    def key(self, key):
        self.cdp.eval(f"(document.activeElement || document.body).dispatchEvent(new KeyboardEvent('keydown', {{key: {json.dumps(key)}, bubbles: true}}))")

    def upgraded(self):
        from aikb_app import first_steps
        back = self.backend()
        back.first_steps("close")
        self.note("personal/tea.md", "# Tea\nRygel drinks <b>oolong</b>.\n\n## Why\nCoffee keeps him up.\n```\n# not a heading\n```\n")
        self.note("personal/bicycle.md", "# Bicycle\nA slow puncture.\n")
        self.note("work/plan.md", "# Plan\nLaunch in May.\n")
        self.note("README.md", "# Guide\n")

    def test_opens_on_the_notes_when_there_are_no_memories(self):
        self.upgraded()
        self.open()
        self.title("Notes")
        text = self.cdp.eval("document.querySelector('#menu').textContent")
        self.assertIn("Notes3", text)
        self.assertEqual(self.cdp.eval("document.querySelectorAll('.row').length"), 3)
        self.picture("notes-1")
        self.cdp.eval("[...document.querySelectorAll('.row')].find(r => r.textContent.startsWith('Tea')).click()")
        self.until("Boolean(document.querySelector('.note-read h2'))")
        self.picture("notes-2")
        self.assertEqual(self.cdp.eval("[...document.querySelectorAll('.note-read h2, .note-read h3')].map(h => h.textContent).join()"), "Tea,Why")
        self.assertIn("<b>oolong</b>", self.cdp.eval("document.querySelector('.note-read').innerText"))
        self.key("k")
        self.until("document.querySelector('.note-read h2').textContent === 'Bicycle'")
        self.key("Escape")
        self.until("document.activeElement.classList.contains('row') && document.activeElement.textContent.startsWith('Bicycle')")
        self.cdp.eval("(() => { const q = document.getElementById('note-q'); q.focus(); q.value = 'may'; q.dispatchEvent(new Event('input')) })()")
        self.until("document.querySelectorAll('.row').length === 1 && document.activeElement.id === 'note-q'")
        self.cdp.eval("(() => { const q = document.getElementById('note-q'); q.value = 'zzz'; q.dispatchEvent(new Event('input')) })()")
        self.see("No note matches.", "main")
        self.cdp.eval("(() => { const q = document.getElementById('note-q'); q.value = ''; q.dispatchEvent(new Event('input')) })()")
        self.until("Boolean(document.querySelector('details.note-guides'))")
        self.cdp.eval("document.querySelector('details.note-guides').open = true")
        self.until("document.querySelectorAll('details.note-guides .row').length === 1")
        self.cdp.eval("(() => { const f = document.getElementById('note-folder'); f.value = '/work'; f.dispatchEvent(new Event('change')) })()")
        self.until("document.querySelectorAll('.row').length === 1")

    def test_memories_points_to_the_notes(self):
        self.upgraded()
        self.open()
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.title === 'Memories').click()")
        self.until("Boolean(document.getElementById('notes-are-here'))")
        self.assertIn("Your 3 notes are here", self.cdp.eval("document.getElementById('notes-are-here').innerText"))
        self.assertTrue(self.cdp.eval("Boolean(document.getElementById('update-question'))"))  # both at once
        self.picture("notes-3")
        self.click("Open Notes")
        self.title("Notes")

    def test_opens_on_the_memories_when_there_are_some(self):
        self.upgraded()
        ms.add(self.a, "personal", "likes tea")
        self.open()
        self.title("Memories")
        self.until("document.querySelector('#menu').textContent.includes('Notes3')")

    def test_a_screen_the_person_chose_stays(self):
        self.upgraded()
        self.bridge = Aikb2JsBridge(back := self.backend())
        real, go = back.note_list, threading.Event()
        self.bridge.note_list = lambda *a: (go.wait(20), real(*a))[1]
        self.browse(self.bridge, "window.html")
        self.until("document.querySelectorAll('#menu button.mi').length > 5")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.title === 'Settings').click()")
        self.title("Settings")
        go.set()
        self.until("window.__aikbPreviewReady")
        self.title("Settings")

    def test_a_computer_without_assistants_says_so_once(self):
        from aikb_app import harnesses
        self.upgraded()
        self.bridge = Aikb2JsBridge(back := self.backend())
        home = self.base / "home"
        home.mkdir()
        back.computer = harnesses.Computer(home)
        self.browse(self.bridge, "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        with mock.patch.object(harnesses.shutil, "which", lambda *a, **k: None) if hasattr(harnesses, "shutil") else mock.MagicMock():
            self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.title === 'Assistants').click()")
            self.until("Boolean(document.getElementById('harness-again'))")
            self.picture("no-assistants")
            seen = "[...document.querySelectorAll('.item-box')].filter(b => b.checkVisibility()).length"
            self.assertEqual(self.cdp.eval(seen), 0)
            self.assertEqual(self.cdp.eval("document.body.innerText.split('AIKB found no assistant apps').length"), 2)
            self.assertFalse(self.cdp.eval("document.getElementById('assistant-test').checkVisibility()"))
            self.click("Look again")
            self.until("document.getElementById('toast').textContent.includes('Still no app')")

    def test_a_new_aikb_opens_on_the_first_steps(self):
        self.open()
        self.title("Memories")
        self.assertTrue(self.cdp.eval("Boolean(document.getElementById('first-steps'))"))


if __name__ == "__main__":
    unittest.main()
