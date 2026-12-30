"""AIKB's one line in an app's own instructions, always in a throwaway home folder."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import unittest
import unittest.mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_harnesses

from aikb_app import always_line as al, harnesses as hs, old_guides


class Line(test_harnesses.Base):
    def setUp(self):
        super().setUp()
        self.file = self.home / ".gemini/GEMINI.md"

    def on(self, *ids):
        """Connected, as the app's own command would leave it."""
        for i in ids:
            h = hs.BY_ID[i]
            path = self.owner.computer.file(h)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({h.key: {hs.NAME: hs._entry(h, self.owner.computer.command(i))}}), encoding="utf-8")

    def off(self, i):
        self.owner.computer.file(hs.BY_ID[i]).write_text("{}", encoding="utf-8")
        return al.after_disconnect(i, self.owner.computer)

    def row(self, i="antigravity"):
        return next(h for h in self.owner.harness_list()["harnesses"] if h["id"] == i)["line"]

    def have(self, raw):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_bytes(raw)

    def test_offered_only_where_it_is_needed_and_connected(self):
        self.on("cursor")
        self.assertIsNone(self.row("cursor"))
        self.assertIsNone(self.row())
        self.assertEqual(self.owner.harness_line("antigravity", True)["status"], "error")
        self.on("antigravity", "gemini-cli")
        self.assertEqual((self.row()["state"], self.row()["file"]), ("missing", str(self.file)))
        self.assertIsNone(self.row("gemini-cli"))  # not measured, so not offered
        self.assertFalse(self.file.exists())  # looking changes nothing

    def test_connect_preview_offers_only_a_missing_required_line(self):
        with unittest.mock.patch.object(self.owner.computer, "program", side_effect=lambda h: h.program):
            preview = self.owner.harness_preview("antigravity")
            self.assertEqual(preview["line"], dict(state="missing", text=al.LINE, file=str(self.file), also=[]))
            self.assertNotIn("line", self.owner.harness_preview("gemini-cli"))
            for text in (al.LINE, "- " + al.LINE):
                self.have(text.encode())
                self.assertNotIn("line", self.owner.harness_preview("antigravity"))

    def test_add_and_take_out_leave_the_rest_byte_for_byte(self):
        self.on("antigravity")
        for raw in (b"", b"# Mine\n\n- Be brief. \xc3\xa9\n", b"# Mine\r\n- Be brief.\r\n", b"# Mine\n\n\n", b"Mine", b"\xef\xbb\xbf", b"a\r\nb\r", "a\u2028".encode(), b"a\r\nb"):
            self.have(raw)
            self.assertEqual(self.owner.harness_line("antigravity", True)["status"], "ok")
            now = self.file.read_bytes()
            self.assertTrue(now.startswith(raw))
            self.assertEqual(now.decode().splitlines().count(al.LINE), 1)
            self.assertEqual(b"\r\n" in raw, b"\r\n" in now)
            self.owner.harness_line("antigravity", True)
            self.assertEqual(self.file.read_bytes(), now)  # twice is once
            self.assertEqual(self.row()["state"], "added")
            self.owner.harness_line("antigravity", False)
            back = self.file.read_bytes()  # nothing of theirs is gone. A last line without an end has one now
            self.assertTrue(back.startswith(raw))
            self.assertIn(back[len(raw):], (b"",) if raw.endswith(b"\n") or not raw else (b"\n", b"\r\n"))

    def test_restart_hints_follow_changes_to_shared_instructions(self):
        self.on("antigravity", "gemini-cli")
        self.owner.harness_line("antigravity", True)
        pending = self.owner.restart_hints()["waiting"]
        self.assertEqual({row["id"] for row in pending}, {"antigravity", "gemini-cli"})
        self.owner.restart_dismiss(pending)
        self.owner.harness_line("antigravity", True)
        self.assertEqual(self.owner.restart_hints()["waiting"], [])
        self.owner.harness_line("antigravity", False)
        pending = self.owner.restart_hints()["waiting"]
        self.assertEqual({row["id"] for row in pending}, {"antigravity", "gemini-cli"})
        self.owner.restart_dismiss(pending)
        self.owner.harness_line("antigravity", False)
        self.assertEqual(self.owner.restart_hints()["waiting"], [])

    def test_an_end_they_took_off(self):
        self.on("antigravity")
        self.have(b"Mine\n")
        self.owner.harness_line("antigravity", True)
        self.have(self.file.read_bytes()[:-1])
        self.owner.harness_line("antigravity", False)
        self.assertEqual(self.file.read_bytes(), b"Mine\n")

    def test_no_line_end_and_text_added_later(self):
        self.on("antigravity")
        self.have(b"Be brief.")
        self.owner.harness_line("antigravity", True)
        self.assertEqual(self.file.read_text(encoding="utf-8").splitlines(), ["Be brief.", "", al.LINE])
        self.have(self.file.read_bytes() + b"\nLater.\n")
        self.owner.harness_line("antigravity", False)
        self.assertEqual(self.file.read_bytes(), b"Be brief.\n\nLater.\n")

    def test_a_line_in_their_own_words_is_theirs(self):
        self.on("antigravity")
        own = ("- " + al.LINE.replace("money, ", "") + "\n").encode()
        self.have(own)
        self.assertEqual(self.row()["state"], "changed")
        self.assertEqual(self.owner.harness_line("antigravity", True)["status"], "error")
        self.owner.harness_line("antigravity", False)
        self.assertIn("still mention AIKB", self.off("antigravity"))
        self.assertEqual(self.file.read_bytes(), own)

    def test_it_goes_with_the_last_app_that_reads_it(self):
        self.on("antigravity", "gemini-cli")
        self.have(b"Mine.\n")
        self.owner.harness_line("antigravity", True)
        self.assertEqual(self.off("antigravity"), "")
        self.assertIn(al.LINE.encode(), self.file.read_bytes())
        self.assertIn("gone too", self.off("gemini-cli"))
        self.assertEqual(self.file.read_bytes(), b"Mine.\n")

    def test_disconnect_in_the_window(self):
        self.on("antigravity")
        self.owner.harness_line("antigravity", True)
        real, computer = hs.disconnect, self.owner.computer
        def gone(i, _):
            computer.file(hs.BY_ID[i]).write_text("{}", encoding="utf-8")
            return dict(status="ok", message="Removed.")
        hs.disconnect = gone
        self.addCleanup(setattr, hs, "disconnect", real)
        self.assertEqual(self.owner.harness_disconnect("antigravity")["message"], "Removed. Its line about AIKB is gone too.")

    def test_disconnect_keeps_only_connected_shared_reader_reminders(self):
        self.on("antigravity", "gemini-cli")
        self.owner.harness_line("antigravity", True)

        def removed(app, computer):
            computer.file(hs.BY_ID[app]).write_text("{}", encoding="utf-8")
            return dict(status="ok", message="Removed.")

        with unittest.mock.patch.object(hs, "disconnect", side_effect=removed):
            self.owner.harness_disconnect("antigravity")
            self.assertEqual([row["id"] for row in self.owner.restart_hints()["waiting"]], ["gemini-cli"])
            self.on("antigravity")
            removed("gemini-cli", self.owner.computer)  # the person disconnected it outside AIKB
            self.owner.harness_disconnect("antigravity")
            self.assertEqual(self.owner.restart_hints()["waiting"], [])

    def test_files_aikb_must_not_change(self):
        self.on("antigravity")
        for raw in (b"\xff\xfe\x00bad", b"x" * (al.LARGEST + 1)):
            self.have(raw)
            self.assertEqual(self.row()["state"], "unreadable")
            self.assertEqual(self.owner.harness_line("antigravity", True)["status"], "error")
            self.assertEqual(self.file.read_bytes(), raw)

    def test_only_the_exact_line_is_ours(self):
        self.on("antigravity")
        for own in ("    " + al.LINE + "\n", al.LINE + "  \n", "Mine\f" + al.LINE + "\vRest\n"):
            self.have(own.encode())
            self.assertEqual(self.row()["state"], "changed")
            self.owner.harness_line("antigravity", False)
            self.off("antigravity")
            self.assertEqual(self.file.read_bytes(), own.encode())
            self.on("antigravity")

    def test_unsure_means_it_stays(self):
        self.on("antigravity", "gemini-cli")
        self.owner.harness_line("antigravity", True)
        self.assertEqual(self.row()["also"], ["Gemini CLI"])
        self.owner.computer.file(hs.BY_ID["gemini-cli"]).write_text("{broken", encoding="utf-8")
        self.assertEqual(self.off("antigravity"), "")  # Gemini CLI may still use it
        self.assertIn(al.LINE.encode(), self.file.read_bytes())
        self.off("gemini-cli")
        self.have(b"\xff\xfe")
        self.assertEqual(self.off("antigravity"), "")  # nobody can tell what it says

    def test_not_so_large_that_it_cannot_come_out(self):
        self.on("antigravity")
        self.have(b"x" * (al.LARGEST - 5))
        self.assertEqual(self.owner.harness_line("antigravity", True)["status"], "error")

    def test_a_link_in_wsl_is_left_alone(self):
        class There:
            tag, file = "-wsl-Ubuntu", staticmethod(lambda h: "/home/me/.gemini/GEMINI.md")
            real = file
        h = hs.BY_ID["antigravity"]
        al._check(h, There, None)
        There.real = staticmethod(lambda h: "/data/AIKB/GEMINI.md")
        with self.assertRaises(hs.Refused):
            al._check(h, There, None)

    def test_a_failed_disconnect_keeps_the_line(self):
        self.on("antigravity")
        self.owner.harness_line("antigravity", True)
        with unittest.mock.patch.object(hs, "disconnect", lambda *a: dict(status="error", message="No.")):
            self.assertEqual(self.owner.harness_disconnect("antigravity")["message"], "No.")
        self.assertIn(al.LINE.encode(), self.file.read_bytes())

    def test_taking_it_out_names_the_other_app(self):
        self.on("antigravity", "gemini-cli")
        self.owner.harness_line("antigravity", True)
        self.assertIn("Gemini CLI", self.owner.harness_line("antigravity", False)["message"])

    @unittest.skipIf(os.name == "nt", "links need rights on Windows")
    def test_links(self):
        self.on("antigravity")
        self.owner.workspace_dir = self.home / "AIKB"
        for folder, status in (("AIKB/_agents", "error"), ("dotfiles", "ok")):
            real = self.home / folder / "GEMINI.md"
            real.parent.mkdir(parents=True)
            real.write_text("Mine.\n", encoding="utf-8")
            self.file.unlink(missing_ok=True)
            self.file.symlink_to(real)
            self.assertEqual(self.owner.harness_line("antigravity", True)["status"], status)
            self.assertTrue(self.file.is_symlink())
            self.assertEqual(al.LINE in real.read_text(encoding="utf-8"), status == "ok")
            real.write_text(al.LINE + "\n", encoding="utf-8")
            self.assertEqual(self.owner.harness_line("antigravity", False)["status"], status)
            self.assertEqual(al.LINE in real.read_text(encoding="utf-8"), status == "error")
        real.unlink()
        self.assertEqual(self.owner.harness_line("antigravity", True)["status"], "error")
        self.assertFalse(real.exists())

    def test_the_search_for_1x_lines_leaves_it_alone(self):
        text = "Mine.\n\n" + al.LINE + "\n"
        gone, others = old_guides.find(text)[:2]
        self.assertFalse(gone)
        self.assertFalse(others)


if __name__ == "__main__":
    unittest.main()
