import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aikb_app import platform_dirs, wsl_importer
from aikb_app.main import WelcomeBridge


class WslWelcomeBridge(unittest.TestCase):
    def test_import_modes_are_explicit_and_reset_device_grants(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            imported = root / "windows-copy"
            source = r"\\wsl.localhost\Ubuntu\home\tester\AIKB"
            opened = []
            bridge = WelcomeBridge(opened.append)
            def copy(*args, **kwargs):
                (imported / ".aikb").mkdir(parents=True)
                (imported / ".aikb" / "grants.json").write_text("{}")
                (imported / "_index.md").write_text("# Index")  # as every 1.x folder has
                return {"status": "ok", "destination": str(imported), "byte_verified": True}
            with patch.dict("os.environ", {"AIKB_APP_HOME": str(root / "appdata")}), \
                 patch("aikb_app.main.platform.system", return_value="Windows"), \
                 patch.object(platform_dirs, "git_setup", return_value={"available": True, "executable": "git"}), \
                 patch.object(wsl_importer, "preflight", return_value={"status": "ok", "git_available": True}), \
                 patch.object(wsl_importer, "run_import", side_effect=copy) as run:
                self.assertEqual(bridge.import_wsl(source, str(imported), "single", False)["status"], "error")
                run.assert_not_called()
                self.assertEqual(bridge.import_wsl(source, str(imported), "single", True)["status"], "ok")
                self.assertFalse((imported / ".aikb" / "grants.json").exists())
                self.assertEqual(opened, [imported.resolve()])
                self.assertEqual(platform_dirs.load_config()["wsl_setup"]["mode"], "single")
                self.assertTrue(run.call_args.kwargs["require_git"])

    def test_shared_boundary_and_native_platform_gate(self):
        bridge = WelcomeBridge(lambda _: None)
        with patch("aikb_app.main.platform.system", return_value="Darwin"):
            self.assertEqual(bridge.find_wsl_workspaces()["status"], "error")
        self.assertIsNotNone(platform_dirs.workspace_problem(Path(r"\\?\UNC\wsl.localhost\Ubuntu\AIKB")))
