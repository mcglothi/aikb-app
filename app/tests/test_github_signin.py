"""The sign-in runs a tool that talks to GitHub. Here the tool is a small program; nothing reaches GitHub."""
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app import filelock, github_signin as gi


class SignIn(unittest.TestCase):
    def run_tool(self, program, by_code=False):
        self.opened = []
        for one in (patch.object(gi, "command", lambda: ([sys.executable, "-c", program], by_code)),
                    patch.object(gi.webbrowser, "open", self.opened.append)):
            one.start()
            self.addCleanup(one.stop)
        signin = gi.SignIn()
        self.addCleanup(signin.cancel)
        return signin, signin.start()

    def until(self, signin, done):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            found = signin.look()
            if done(found):
                return found
            time.sleep(0.02)
        self.fail(found)

    def test_browser(self):
        signin, first = self.run_tool("import time; time.sleep(.3)")
        self.assertEqual((first["status"], first["code"]), ("waiting", None))
        self.assertEqual(self.until(signin, lambda f: f["status"] != "waiting")["status"], "signed_in")
        self.assertEqual(self.opened, [])  # the tool opens the browser itself

    def test_code(self):
        signin, _ = self.run_tool("import sys, time; print('! One-time code (AB12-CD34) copied\\nOpen https://evil.example', file=sys.stderr, flush=True); time.sleep(1)", True)
        self.assertIn("AB12-CD34", self.until(signin, lambda f: f.get("code"))["message"])
        self.assertEqual(self.until(signin, lambda f: f["status"] != "waiting")["status"], "signed_in")
        self.assertEqual(self.opened, [gi.DEVICE])

    def test_refused_cancelled_and_too_late(self):
        signin, _ = self.run_tool("raise SystemExit(1)")
        self.assertEqual(self.until(signin, lambda f: f["status"] != "waiting")["status"], "failed")
        signin, _ = self.run_tool("import time; time.sleep(60)")
        self.assertEqual(signin.start()["status"], "waiting")  # a second click does not start another
        signin.cancel()
        self.assertEqual(signin.look()["status"], "cancelled")
        signin.start()
        with patch.object(gi, "LIMIT", 0):
            self.assertEqual(signin.look()["status"], "failed")
        self.assertIsNotNone(signin._process.poll())

    def test_the_browser_is_not_ours_to_stop(self):
        rows = [(10, 1, "git.exe"), (11, 10, "git.exe"), (12, 11, "git-credential-manager.exe"), (13, 12, "msedge.exe"), (14, 13, "msedge.exe"),
                (20, 1, "git-credential-manager.exe"), (10, 10, "git.exe")]
        self.assertEqual(gi._tools_under(rows, 10), {11: 10, 12: 11})

    def test_a_fault_while_stopping_never_reaches_the_window(self):
        signin, _ = self.run_tool("import time; time.sleep(60)")
        with patch.object(gi, "_stop_tools", side_effect=OSError), patch.object(gi.os, "name", "nt"):
            self.assertEqual(signin.cancel()["status"], "cancelled")
        self.assertIsNotNone(signin._process.poll())

    @unittest.skipUnless(os.name == "nt", "Windows leaves a program running when the one that started it ends")
    def test_cancel_stops_only_what_belongs_to_git(self):
        import shutil, subprocess, tempfile
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
            ping = os.path.join(os.environ["SystemRoot"], "System32", "ping.exe")
            shutil.copy(ping, Path(folder, "git-lab.exe"))
            shutil.copy(ping, Path(folder, "browser-lab.exe"))
            both = [str(Path(folder, name)) for name in ("git-lab.exe", "browser-lab.exe")]
            # Python itself, not the launcher of a virtual environment: that would put a python.exe between this and "Git".
            whole = patch.object(sys, "executable", getattr(sys, "_base_executable", sys.executable))
            whole.start()
            self.addCleanup(whole.stop)
            signin, _ = self.run_tool(f"import subprocess; [subprocess.Popen([one, '-n', '60', '127.0.0.1'], stdout=subprocess.DEVNULL) for one in {both!r}][0].wait()")
            running = lambda name: name in subprocess.run(["tasklist", "/FI", f"IMAGENAME eq {name}"], capture_output=True, text=True).stdout
            self.addCleanup(subprocess.run, ["taskkill", "/F", "/IM", "browser-lab.exe"], capture_output=True)
            end = time.monotonic() + 20
            while not (running("git-lab.exe") and running("browser-lab.exe")) and time.monotonic() < end:
                time.sleep(0.1)
            self.assertTrue(running("git-lab.exe") and running("browser-lab.exe"))  # else the rest proves nothing
            signin.cancel()
            time.sleep(0.5)
            self.assertFalse(running("git-lab.exe"))
            self.assertTrue(running("browser-lab.exe"))

    def test_no_tool(self):
        with patch.object(gi, "manager", lambda: None), patch.object(gi.remote_privacy, "_tool", lambda name: None):
            self.assertEqual(gi.SignIn().start()["status"], "no_tool")

    def test_git_inside_the_windows_app(self):
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            app = Path(folder).resolve()
            with patch.object(sys, "platform", "win32"), patch.object(sys, "executable", str(app / "AIKB.exe")), patch.object(sys, "frozen", True, create=True):
                self.assertIsNone(filelock.bundled_git())
                (app / "git/cmd").mkdir(parents=True)
                (app / "git/cmd/git.exe").write_bytes(b"")
                self.assertEqual(filelock.bundled_git(), str(app / "git/cmd/git.exe"))
            self.assertIsNone(filelock.bundled_git())


if __name__ == "__main__":
    unittest.main()
