import contextlib
import io
import subprocess
import unittest
from unittest import mock

from aikb_app import linux_runtime as lr
from aikb_app import main as app


class LinuxPackages(unittest.TestCase):
    def test_the_command_fits_the_system(self):
        for program, word in (("dnf", "webkit2gtk4.1"), ("apt-get", "gir1.2-webkit2-4.1"), ("pacman", "webkit2gtk-4.1")):
            self.assertIn(word, lr.packages_command(lambda p: p == program))
        self.assertEqual(lr.packages_command(lambda p: None), "")

    def test_no_screen_is_not_a_missing_package(self):
        gone = {"gi": True, "gtk3": True, "webkit2_version": None, "missing": ["webkit2gtk4.1"]}
        there = dict(gone, webkit2_version="4.1", missing=[])
        for probe, missing in ((there, False), (gone, True)):
            report = lr.check_linux_runtime(system_name="Linux", env={}, os_release_text="ID=fedora\nVERSION_ID=44\n", gtk_probe=lambda: probe)
            self.assertEqual(lr.packages_missing(report), missing)

    def test_the_reason_is_shown_on_kde_and_gnome(self):
        for program in ("kdialog", "zenity", "notify-send"):
            calls = []
            run = lambda args, check: calls.append(args) or subprocess.CompletedProcess(args, 0)
            self.assertTrue(lr.tell_missing("sudo dnf install x", run, lambda p: p == program))
            self.assertEqual(calls[0][0], program)
            self.assertIn("sudo dnf install x", calls[0][-1])
        self.assertFalse(lr.tell_missing("", lambda *a, **k: self.fail("ran"), lambda p: None))

    def test_starting_without_the_packages_says_so_on_screen(self):
        gone = {"gi": True, "gtk3": True, "webkit2_version": None, "missing": ["webkit2gtk4.1"]}
        for env, shown in (({"WAYLAND_DISPLAY": "wayland-0"}, 1), ({}, 0)):
            report = lr.check_linux_runtime(system_name="Linux", env=env, os_release_text="ID=fedora\nVERSION_ID=44\n", gtk_probe=lambda: gone)
            with mock.patch.object(app.platform, "system", return_value="Linux"), mock.patch.object(lr, "check_linux_runtime", return_value=report), \
                    mock.patch.object(lr, "tell_missing") as tell, contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(app.main([]), 3)
            self.assertEqual(tell.call_count, shown)


if __name__ == "__main__":
    unittest.main()
