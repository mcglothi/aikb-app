"""Regression tests for Linux desktop compatibility, D-Bus readiness,
accessibility invariants, and spaces/Unicode launcher/desktop integration.

Compatible with stdlib `unittest` and `pytest` (offline, zero external deps).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.linux_runtime import check_linux_runtime

CTL_SCRIPT = ROOT_DIR / "scripts" / "linux" / "aikb-linux-ctl.sh"
MEASURE_SCRIPT = ROOT_DIR / "scripts" / "linux" / "measure_ready.sh"
UI_HTML = ROOT_DIR / "src" / "ui" / "index.html"

UBUNTU_2404_OS_RELEASE = 'ID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04.5 LTS"\n'


def _make_stub_bundle(dest_tar: Path, version: str = "0.2.0-m0") -> Path:
    with tempfile.TemporaryDirectory(prefix="aikb-compat-bundle-") as td:
        bdir = Path(td) / "AIKB"
        bdir.mkdir(parents=True)
        exe = bdir / "AIKB"
        exe.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'printf "DATA=%s ARGS=%s\\n" "${AIKB_DATA_DIR:-}" "$*"\n',
            encoding="utf-8",
        )
        exe.chmod(0o755)
        files = {"AIKB": hashlib.sha256(exe.read_bytes()).hexdigest()}
        manifest = {
            "app_name": "AIKB",
            "app_version": version,
            "format_version": "2.0-pilot",
            "gui_backend": "gtk",
            "files": files,
        }
        (bdir / "aikb-manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
        with tarfile.open(dest_tar, "w:gz") as tf:
            tf.add(bdir, arcname="AIKB")
    return dest_tar


class TestDesktopEntryAndLauncherIntegration(unittest.TestCase):
    def _run_ctl(self, *args: str, expect_rc: int = 0) -> dict:
        env = dict(os.environ, PYTHON_BIN=sys.executable)
        res = subprocess.run(
            ["bash", str(CTL_SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(res.returncode, expect_rc, f"STDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}")
        return json.loads(res.stdout)

    def test_spaces_unicode_and_metacharacters_in_launcher_and_desktop_entry(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-desktop-compat-") as td:
            base = Path(td) / "Morgan Lee" / "Notes – café $100"
            base.mkdir(parents=True)
            prefix = base / "app dir"
            bin_dir = base / "bin dir"
            apps_dir = base / "xdg apps"
            data_dir = base / "data $USER dir"
            bundle = _make_stub_bundle(base / "bundle.tar.gz")

            r_inst = self._run_ctl(
                "install",
                "--bundle", str(bundle),
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(r_inst["status"], "ok")

            launcher = bin_dir / "aikb"
            desktop = apps_dir / "aikb.desktop"
            self.assertTrue(launcher.is_file())
            self.assertTrue(desktop.is_file())

            # Execute launcher and confirm $USER was NOT expanded and spaces/Unicode survived
            run_env = {k: v for k, v in os.environ.items() if k != "AIKB_DATA_DIR"}
            run_env["USER"] = "SHOULD_NOT_EXPAND"
            out = subprocess.run(
                [str(launcher), "--smoke"],
                capture_output=True,
                text=True,
                env=run_env,
                check=True,
            )
            self.assertIn(f"DATA={data_dir.resolve()}", out.stdout)
            self.assertIn("ARGS=--smoke", out.stdout)

            # Verify .desktop quoting, single main category, and WMClass
            desktop_text = desktop.read_text(encoding="utf-8")
            self.assertIn("Version=1.0\n", desktop_text)
            self.assertIn("Categories=Utility;\n", desktop_text)
            self.assertNotIn("Categories=Utility;Office;", desktop_text)
            self.assertIn("StartupWMClass=AIKB\n", desktop_text)
            exec_line = next(ln for ln in desktop_text.splitlines() if ln.startswith("Exec="))
            self.assertTrue(exec_line.startswith('Exec="') and exec_line.endswith('"'), exec_line)
            # '$' inside Exec="..." must be double-escaped for .desktop string + Exec layers (\\$)
            self.assertIn(r"\\$100", exec_line)

            # Status reports launcher_exists/desktop_exists even when only --prefix/--data-dir passed
            r_status = self._run_ctl("status", "--prefix", str(prefix), "--data-dir", str(data_dir))
            self.assertEqual(r_status["status"], "ok")
            self.assertTrue(r_status["launcher_exists"])
            self.assertTrue(r_status["desktop_exists"])


class TestDbusReadinessAndPreflight(unittest.TestCase):
    def test_preflight_warns_on_headless_systemd_user_bus_risk(self) -> None:
        report = check_linux_runtime(
            "gtk",
            system_name="Linux",
            env={
                "DISPLAY": ":99",
                "XDG_SESSION_TYPE": "tty",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/501/bus",
            },
            os_release_text=UBUNTU_2404_OS_RELEASE,
            gtk_probe=lambda: {"gi": True, "gtk3": True, "webkit2_version": "4.1", "missing": []},
            qt_probe=lambda: {"available": False, "missing": []},
        )
        self.assertTrue(report["ready"])
        self.assertTrue(report["dbus"]["headless_user_bus_risk"])
        self.assertTrue(any("dbus-run-session" in w for w in report["warnings"]))

    def test_preflight_clean_under_wayland_desktop_session(self) -> None:
        report = check_linux_runtime(
            "gtk",
            system_name="Linux",
            env={
                "WAYLAND_DISPLAY": "wayland-0",
                "XDG_SESSION_TYPE": "wayland",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/501/bus",
            },
            os_release_text=UBUNTU_2404_OS_RELEASE,
            gtk_probe=lambda: {"gi": True, "gtk3": True, "webkit2_version": "4.1", "missing": []},
            qt_probe=lambda: {"available": False, "missing": []},
        )
        self.assertTrue(report["ready"])
        self.assertFalse(report["dbus"]["headless_user_bus_risk"])
        self.assertEqual(report["warnings"], [])

    def test_measure_ready_auto_isolates_headless_user_bus_when_dbus_run_session_missing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-dbus-ready-") as td:
            td_path = Path(td)
            # Fake restricted PATH without dbus-run-session
            fake_bin = td_path / "bin"
            fake_bin.mkdir()
            for cmd in ("bash", "env", "timeout", "mktemp", "chmod", "rm"):
                found = subprocess.run(["which", cmd], capture_output=True, text=True, check=False).stdout.strip()
                if found:
                    (fake_bin / cmd).symlink_to(found)
            if not (fake_bin / "timeout").exists():
                self.skipTest("GNU timeout not on PATH")

            app = td_path / "mock-app"
            app.write_text(
                "#!/usr/bin/env bash\n"
                'if [[ -n "${DBUS_SESSION_BUS_ADDRESS:-}" ]]; then exit 99; fi\n'
                'echo \'{"first_interactive_ms": 42.5}\'\n',
                encoding="utf-8",
            )
            app.chmod(0o755)
            env = {
                "PATH": str(fake_bin),
                "AIKB_READY_SECONDS": "3",
                "AIKB_DBUS_MODE": "auto",
                "XDG_SESSION_TYPE": "tty",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/501/bus",
            }
            res = subprocess.run([str(MEASURE_SCRIPT), str(app), "fresh"], capture_output=True, text=True, env=env)
            self.assertEqual(res.returncode, 0, f"STDOUT={res.stdout} STDERR={res.stderr}")
            self.assertEqual(res.stdout.strip(), '{"first_interactive_ms": 42.5}')


class TestUiAccessibilityInvariants(unittest.TestCase):
    def setUp(self) -> None:
        self.html = UI_HTML.read_text(encoding="utf-8")

    def test_no_checkmark_glyph_in_css_content(self) -> None:
        self.assertNotIn("content:'✓'", self.html)
        self.assertNotIn('content:"✓"', self.html)

    def test_semantic_roles_and_live_alerts_present(self) -> None:
        self.assertIn('<span role="img" aria-label="AIKB">', self.html)
        self.assertIn('class="card err" role="alert" aria-live="assertive"', self.html)
        self.assertIn('class="card warn" role="alert"', self.html)
        self.assertIn('role="progressbar" aria-label="Update progress"', self.html)
        self.assertIn('aria-expanded="${state.showNoRemoteHelp}"', self.html)

    def test_focus_restored_after_toggle_and_selection_rerenders(self) -> None:
        for fn in (
            "onGuidanceInline",
            "pickInstall",
            "pickSourceType",
            "toggleNoRemoteHelp",
            "toggleAssistant",
            "toggleImportLater",
        ):
            m = re.search(rf"window\.{fn}\s*=\s*function\b.*?\n\}};", self.html, re.S)
            self.assertIsNotNone(m, f"Function window.{fn} not found")
            self.assertIn("renderAndFocus(", m.group(0), f"window.{fn} must preserve keyboard focus on re-render")

    def test_escape_key_guards_native_select(self) -> None:
        self.assertIn("e.target.tagName === 'SELECT'", self.html)

    def test_wcag_aa_text_and_control_border_contrast(self) -> None:
        def _lum(hx: str) -> float:
            h = hx.lstrip("#")
            vals = []
            for i in (0, 2, 4):
                c = int(h[i:i + 2], 16) / 255.0
                vals.append(c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4)
            return 0.2126 * vals[0] + 0.7152 * vals[1] + 0.0722 * vals[2]

        def _ratio(fg: str, bg: str) -> float:
            l1, l2 = sorted((_lum(fg), _lum(bg)), reverse=True)
            return (l1 + 0.05) / (l2 + 0.05)

        m_ctrl = re.search(r"button,select,input\[type=text\]\{[^}]*border:1px solid (#[0-9a-fA-F]{6})", self.html)
        self.assertIsNotNone(m_ctrl, "Control border hex color not found")
        ctrl_border = m_ctrl.group(1)
        self.assertGreaterEqual(_ratio(ctrl_border, "#05080e"), 3.0)
        self.assertGreaterEqual(_ratio(ctrl_border, "#0b121c"), 3.0)

        m_link = re.search(r"\.link-btn\{[^}]*border-color:(#[0-9a-fA-F]{6})", self.html)
        self.assertIsNotNone(m_link, "Link button border hex color not found")
        self.assertGreaterEqual(_ratio(m_link.group(1), "#05080e"), 3.0)


if __name__ == "__main__":
    unittest.main()
