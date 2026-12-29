"""AIKB asks Windows not to slow it down in the background, and not to open windows for its helpers."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

from aikb_app import main, platform_dirs


class FullSpeed(unittest.TestCase):
    def test_every_way_to_start_asks(self):
        for argv, target in ((["mcp"], "aikb_app.main.mcp"), (["cli"], "aikb_app.cli.main"),
                             ([], "aikb_app.main.gui"), (["--semantic-worker"], "aikb_app.semantic._cli")):
            asked = []
            with patch.object(platform_dirs, "full_speed", lambda: asked.append(1)), \
                    patch.object(platform_dirs, "quiet_children", lambda: asked.append(1)), patch(target, lambda *a: len(asked)):
                self.assertEqual(main.main(argv), 2, argv)

    @unittest.skipIf(sys.platform == "win32", "elsewhere than Windows")
    def test_nothing_to_ask_elsewhere(self):
        self.assertFalse(platform_dirs.full_speed())

    @unittest.skipUnless(sys.platform == "win32", "Windows")
    def test_windows_agrees_and_remembers(self):
        import ctypes
        from ctypes import wintypes as w
        self.assertTrue(platform_dirs.full_speed())
        kernel = ctypes.WinDLL("kernel32")
        kernel.GetCurrentProcess.restype = w.HANDLE
        kernel.GetProcessInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
        state = (w.ULONG * 3)(1, 0, 0)
        self.assertTrue(kernel.GetProcessInformation(kernel.GetCurrentProcess(), 4, state, 12))
        self.assertEqual(list(state), [1, 1, 0])

    @unittest.skipUnless(sys.platform == "win32", "Windows")
    def test_helpers_open_no_window(self):
        # A helper started from a program without a console, as AIKB's window is.
        helper = "import ctypes; print(ctypes.WinDLL('kernel32').GetConsoleWindow() or 0)"
        parent = ("import json, subprocess, sys\nfrom aikb_app import platform_dirs\n"
                  "def ask(): return int(subprocess.run([sys.executable, '-c', sys.argv[1]], stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout)\n"
                  "before = ask(); early = subprocess.Popen; platform_dirs.quiet_children(); platform_dirs.quiet_children()\n"
                  "by_place = early([sys.executable, '-c', sys.argv[1]], -1, None, -3, -1, None, None, True, False, None, None, None, None, 0)\n"
                  "print(json.dumps([before, ask(), int(by_place.communicate()[0]), isinstance(by_place, subprocess.Popen)]))")
        done = subprocess.run([sys.executable, "-c", parent, helper], capture_output=True, text=True, timeout=60,
                              env={**os.environ, "PYTHONPATH": os.pathsep.join(sys.path)}, creationflags=subprocess.DETACHED_PROCESS)
        before, after, by_place, same_class = json.loads(done.stdout)
        self.assertNotEqual(before, 0, "without the fix, Windows opens a console")
        self.assertEqual((after, by_place, same_class), (0, 0, True))


if __name__ == "__main__":
    unittest.main()
