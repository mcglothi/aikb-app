"""The person's own words in each app's instructions, always in a throwaway home folder."""
from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_always_line

from aikb_app import always_line as al, harnesses as hs, old_guides, own_words as ow


class Words(test_always_line.Line):
    """Inherits the helpers; its tests run once, in their own file."""

    def setUp(self):
        super().setUp()
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CODEX_HOME")
        class Owner(hs.HarnessOwner, ow.OwnWordsOwner):
            pass
        self.owner, computer = Owner(), self.owner.computer
        self.owner.computer = computer

    def path(self, i):
        return self.owner.computer.file(ow._place(hs.BY_ID[i]))

    def wrote(self, i, text):
        self.path(i).parent.mkdir(parents=True, exist_ok=True)
        self.path(i).write_bytes(text)

    def states(self):
        return {a["id"]: a["state"] for a in self.owner.told_apps()["apps"]}

    def test_words_for_all_and_for_one(self):
        self.on("antigravity", "opencode")
        self.wrote("opencode", b"Mine.\n")
        self.assertEqual(self.owner.told_save("", "Be brief.\nIn English.")["status"], "ok")
        self.owner.told_save("opencode", "Only you.")
        one, other = self.path("opencode").read_text(encoding="utf-8"), self.path("antigravity").read_text(encoding="utf-8")
        self.assertEqual(one, f"Mine.\n\n{ow.BEGIN}\nBe brief.\nIn English.\n\nOnly you.\n{ow.END}\n")
        self.assertNotIn("Only you", other)
        self.assertIn("Be brief.\nIn English.", other)
        self.assertEqual(set(self.states().values()), {"same"})
        self.owner.told_save("", "")
        self.owner.told_save("opencode", "")
        self.assertEqual(self.path("opencode").read_bytes(), b"Mine.\n")
        self.assertEqual(self.path("antigravity").read_bytes(), b"")

    def test_restart_hints_only_for_apps_whose_words_changed(self):
        self.on("antigravity", "opencode")
        self.owner.told_save("opencode", "For you.")
        pending = self.owner.restart_hints()["waiting"]
        self.assertEqual([row["id"] for row in pending], ["opencode"])
        self.owner.restart_dismiss(pending)
        self.owner.told_save("opencode", "For you.")
        self.assertEqual(self.owner.restart_hints()["waiting"], [])
        self.owner.told_save("", "For all.")
        self.assertEqual({row["id"] for row in self.owner.restart_hints()["waiting"]}, {"opencode", "antigravity"})

    def test_the_rest_stays_where_it_is(self):
        self.on("opencode")
        self.wrote("opencode", b"A\r\nB\r\n")
        self.owner.told_save("", "One")
        self.wrote("opencode", self.path("opencode").read_bytes() + b"\r\nC\r\n")
        self.owner.told_save("", "Two\nThree")
        now = self.path("opencode").read_bytes()
        self.assertTrue(now.startswith(b"A\r\nB\r\n\r\n") and now.endswith(b"\r\n\r\nC\r\n"))
        self.assertNotIn(b"\n", now.replace(b"\r\n", b""))
        self.assertNotIn(b"One", now)
        self.owner.told_save("", "")
        self.assertEqual(self.path("opencode").read_bytes(), b"A\r\nB\r\n\r\nC\r\n")

    def test_marks_that_were_changed(self):
        self.on("opencode")
        self.owner.told_save("", "One")
        broken = self.path("opencode").read_bytes().replace(ow.END.encode(), b"")
        self.wrote("opencode", broken)
        self.assertEqual(self.states(), {"opencode": "unreadable"})
        res = self.owner.told_save("", "Two")
        self.assertTrue(res["part"])
        self.assertIn("OpenCode", res["message"])
        self.assertEqual(self.path("opencode").read_bytes(), broken)

    def test_changed_or_taken_out_in_the_file(self):
        self.on("opencode")
        self.owner.told_save("", "One")
        text = self.path("opencode").read_bytes()
        self.wrote("opencode", text.replace(b"One", b"Uno"))
        self.assertEqual(self.states(), {"opencode": "different"})
        self.wrote("opencode", b"")
        self.assertEqual(self.states(), {"opencode": "missing"})

    def test_what_is_refused(self):
        self.on("opencode")
        for text in ("x" * (ow.MOST + 1), ow.BEGIN, "a\0b", None):
            self.assertEqual(self.owner.told_save("", text)["status"], "error")
        self.assertEqual(self.owner.told_save("claude-desktop", "Hi")["status"], "error")
        self.assertEqual((ow.words(), self.path("opencode").exists()), ({}, False))

    def test_an_app_connected_later_and_disconnected(self):
        self.owner.told_save("", "Be brief.")
        self.connect("opencode")
        self.assertIn("Be brief.", self.path("opencode").read_text(encoding="utf-8"))
        self.assertIn("out of its instructions", self.owner.harness_disconnect("opencode")["message"])
        self.assertEqual(self.path("opencode").read_bytes(), b"")
        self.assertEqual(ow.words(), {"": "Be brief."})  # for the next time

    def test_no_word_about_words_that_never_were(self):
        self.on("opencode")
        self.wrote("opencode", b"\xff\xfe")
        self.assertEqual(ow.after_disconnect("opencode", self.owner.computer, None), "")
        self.owner.told_save("", "Hi")
        self.assertIn("may still be", ow.after_disconnect("opencode", self.owner.computer, None))

    def test_shared_file_reader_is_listed_even_when_disconnected(self):
        self.on("antigravity")
        self.assertEqual(self.owner.told_save("antigravity", "For Antigravity.")["status"], "ok")
        self.assertEqual([app["id"] for app in self.owner.told_apps()["apps"]], ["antigravity"])
        self.assertEqual(self.owner.told_apps()["apps"][0]["also"], ["Gemini CLI"])

    def test_save_drops_only_outer_blank_lines(self):
        self.on("antigravity")
        expected = "  indented  \n\t \nsecond  "
        self.owner.told_save("", " \r\n" + expected + "\r\n\t")
        self.assertEqual(ow.words()[""], expected)
        self.assertIn(f"{ow.BEGIN}\n{expected}\n{ow.END}", self.path("antigravity").read_text())

    def test_two_apps_with_one_file(self):
        self.on("antigravity", "gemini-cli")
        self.owner.told_save("", "Both.")
        self.owner.told_save("gemini-cli", "Mostly you.")
        self.assertEqual(self.states(), {"antigravity": "same", "gemini-cli": "same"})
        self.owner.computer.file(hs.BY_ID["gemini-cli"]).write_text("{}", encoding="utf-8")
        self.assertEqual(ow.after_disconnect("gemini-cli", self.owner.computer, None), "")
        text = self.path("antigravity").read_text(encoding="utf-8")
        self.assertIn("Both.", text)
        self.assertNotIn("Mostly", text)

    def test_next_to_aikbs_line(self):
        self.on("antigravity")
        self.wrote("antigravity", b"Mine.\n")
        self.owner.told_save("", "Be brief.")
        self.owner.harness_line("antigravity", True)
        self.owner.told_save("", "")
        self.assertEqual(self.file.read_text(encoding="utf-8"), f"Mine.\n\n{al.LINE}\n")
        self.assertFalse(old_guides.find(f"{ow.BEGIN}\nBe brief.\n{ow.END}\n")[0])

    @unittest.skipIf(os.name == "nt", "links need rights on Windows")
    def test_a_file_in_the_aikb(self):
        self.on("opencode")
        self.owner.workspace_dir = self.home / "AIKB"
        real = self.home / "AIKB/AGENTS.md"
        real.parent.mkdir()
        real.write_text("Shared.\n", encoding="utf-8")
        self.path("opencode").symlink_to(real)
        self.assertIn("part of your AIKB", self.owner.told_save("", "Hi")["message"])
        self.assertEqual(real.read_text(encoding="utf-8"), "Shared.\n")


for name in [n for n in dir(test_always_line.Line) if n.startswith("test_") and n not in vars(Words)]:
    setattr(Words, name, None)
del name

if __name__ == "__main__":
    unittest.main()
