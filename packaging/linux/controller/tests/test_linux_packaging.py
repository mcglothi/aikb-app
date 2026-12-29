"""Portable automated tests for AIKB 2.0 Milestone 0 Linux packaging & lifecycle.

Runs with stdlib `unittest` (offline, zero external deps) and is also compatible with `pytest`.
"""

from __future__ import annotations

import ast
import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from src.backend import AikbBackend
from src.linux_runtime import check_linux_runtime, parse_os_release

CTL_SCRIPT = ROOT_DIR / "scripts" / "linux" / "aikb-linux-ctl.sh"
BUILD_SCRIPT = ROOT_DIR / "scripts" / "linux" / "build_linux.sh"
LINUX_SPEC = ROOT_DIR / "AIKB-linux.spec"

UBUNTU_2404_OS_RELEASE = """
PRETTY_NAME="Ubuntu 24.04.1 LTS"
NAME="Ubuntu"
VERSION_ID="24.04"
ID=ubuntu
ID_LIKE=debian
""".strip()

FEDORA_44_OS_RELEASE = """
NAME="Fedora Linux"
VERSION="44 (Workstation Edition)"
ID=fedora
VERSION_ID=44
PRETTY_NAME="Fedora Linux 44 (Workstation Edition)"
""".strip()


def _make_synthetic_bundle(dest_tar: Path, version: str, format_version: str = "2.0-pilot", icon: bool = False) -> Path:
    """Create a synthetic Linux tar.gz bundle with manifest & runnable stub executable."""
    with tempfile.TemporaryDirectory(prefix="aikb-synth-bundle-") as td:
        bundle_dir = Path(td) / "AIKB"
        bundle_dir.mkdir(parents=True)

        # Executable stub that simulates offline relaunch and writes/reads workspace marker
        exe = bundle_dir / "AIKB"
        exe.write_text(
            "#!/usr/bin/env bash\n"
            "set -euo pipefail\n"
            'DATA_DIR="${AIKB_DATA_DIR:?missing AIKB_DATA_DIR}"\n'
            'mkdir -p "$DATA_DIR"\n'
            f'APP_VER="{version}"\n'
            'if [[ "${1:-}" == "--version" ]]; then echo "$APP_VER"; exit 0; fi\n'
            'if [[ "${1:-}" == "--offline-check" ]]; then\n'
            '  echo "version=$APP_VER offline=${AIKB_OFFLINE:-0} data_exists=$(test -f "$DATA_DIR/personal/welcome.md" && echo yes || echo no)"\n'
            "  exit 0\n"
            "fi\n"
            'echo "AIKB $APP_VER"\n',
            encoding="utf-8",
        )
        exe.chmod(0o755)

        (bundle_dir / "fixtures.json").write_text('{"synthetic": true}\n', encoding="utf-8")
        if icon:
            (bundle_dir / "aikb.png").write_bytes(b"a picture")

        files = {}
        for p in sorted(bundle_dir.rglob("*")):
            if p.is_file():
                rel = p.relative_to(bundle_dir).as_posix()
                files[rel] = hashlib.sha256(p.read_bytes()).hexdigest()

        manifest = {
            "app_name": "AIKB",
            "app_version": version,
            "format_version": format_version,
            "gui_backend": "gtk",
            "arch": "x86_64",
            "python_version": "3.12",
            "baselines": ["ubuntu-24.04", "fedora-44"],
            "signing_status": "unsigned-m0-pilot",
            "files": files,
        }
        (bundle_dir / "aikb-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        with tarfile.open(dest_tar, "w:gz") as tf:
            tf.add(bundle_dir, arcname="AIKB")
    return dest_tar


class TestLinuxRuntimePreflight(unittest.TestCase):
    def test_ubuntu_2404_and_fedora_44_baselines_detected(self) -> None:
        ub = parse_os_release(UBUNTU_2404_OS_RELEASE)
        self.assertEqual(ub.baseline_key, "ubuntu")
        self.assertTrue(ub.baseline_supported)

        fed = parse_os_release(FEDORA_44_OS_RELEASE)
        self.assertEqual(fed.baseline_key, "fedora")
        self.assertTrue(fed.baseline_supported)

        old_ub = parse_os_release('ID=ubuntu\nVERSION_ID="20.04"\nPRETTY_NAME="Ubuntu 20.04"\n')
        self.assertEqual(old_ub.baseline_key, "ubuntu")
        self.assertFalse(old_ub.baseline_supported)

    def test_missing_webkit2gtk_reports_actionable_ubuntu_remediation(self) -> None:
        report = check_linux_runtime(
            "gtk",
            system_name="Linux",
            env={"WAYLAND_DISPLAY": "wayland-0"},
            os_release_text=UBUNTU_2404_OS_RELEASE,
            gtk_probe=lambda: {"gi": True, "gtk3": True, "webkit2_version": None, "missing": ["gir1.2-webkit2-4.1"]},
            qt_probe=lambda: {"available": False, "missing": ["qtpy"]},
        )
        self.assertEqual(report["status"], "missing_dependencies")
        self.assertFalse(report["ready"])
        self.assertIn("gir1.2-webkit2-4.1", report["missing_dependencies"])
        self.assertTrue(any("apt-get install" in step for step in report["remediation"]))

    def test_missing_webkit2gtk_reports_actionable_fedora_remediation(self) -> None:
        report = check_linux_runtime(
            "gtk",
            system_name="Linux",
            env={"DISPLAY": ":0"},
            os_release_text=FEDORA_44_OS_RELEASE,
            gtk_probe=lambda: {"gi": False, "gtk3": False, "webkit2_version": None, "missing": ["python3-gobject"]},
            qt_probe=lambda: {"available": False, "missing": ["qtpy"]},
        )
        self.assertEqual(report["status"], "missing_dependencies")
        self.assertTrue(any("dnf install" in step for step in report["remediation"]))

    def test_ready_gtk_on_wayland_passes(self) -> None:
        report = check_linux_runtime(
            "gtk",
            system_name="Linux",
            env={"WAYLAND_DISPLAY": "wayland-0"},
            os_release_text=UBUNTU_2404_OS_RELEASE,
            gtk_probe=lambda: {"gi": True, "gtk3": True, "webkit2_version": "4.1", "missing": []},
            qt_probe=lambda: {"available": False, "missing": ["qtpy"]},
        )
        self.assertEqual(report["status"], "ok")
        self.assertTrue(report["ready"])
        self.assertEqual(report["selected_gui"], "gtk")

    def test_missing_display_fails_with_clear_guidance(self) -> None:
        report = check_linux_runtime(
            "gtk",
            system_name="Linux",
            env={},
            os_release_text=FEDORA_44_OS_RELEASE,
            gtk_probe=lambda: {"gi": True, "gtk3": True, "webkit2_version": "4.1", "missing": []},
            qt_probe=lambda: {"available": False, "missing": []},
        )
        self.assertEqual(report["status"], "missing_dependencies")
        self.assertFalse(report["ready"])
        self.assertTrue(any("WAYLAND_DISPLAY" in m for m in report["missing_dependencies"]))
        self.assertTrue(any("xvfb-run" in r for r in report["remediation"]))

    def test_non_linux_host_marks_skipped_honestly(self) -> None:
        report = check_linux_runtime("gtk", system_name="Darwin", env={})
        self.assertEqual(report["status"], "skipped_non_linux")
        self.assertFalse(report["ready"])


class TestLinuxPackagingArtifacts(unittest.TestCase):
    def test_spec_is_valid_python_and_targets_gtk(self) -> None:
        source = LINUX_SPEC.read_text(encoding="utf-8")
        ast.parse(source)
        self.assertIn("webview.platforms.gtk", source)
        self.assertIn("fixtures.json", source)

    def test_scripts_pass_bash_syntax_check(self) -> None:
        for script in (BUILD_SCRIPT, CTL_SCRIPT):
            res = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
            self.assertEqual(res.returncode, 0, f"bash -n failed for {script}: {res.stderr}")

    def test_build_script_dry_run_emits_plan_json(self) -> None:
        res = subprocess.run(
            ["bash", str(BUILD_SCRIPT), "--dry-run", "--version", "0.1.0-m0"],
            capture_output=True,
            text=True,
            check=True,
        )
        payload = json.loads(res.stdout)
        self.assertEqual(payload["status"], "dry_run")
        self.assertEqual(payload["gui_backend"], "gtk")
        self.assertEqual(payload["app_version"], "0.1.0-m0")


class TestLinuxLifecycleEndToEnd(unittest.TestCase):
    def _run_ctl(self, *args: str, expect_rc: int = 0) -> dict:
        env = dict(os.environ)
        env["PYTHON_BIN"] = sys.executable
        res = subprocess.run(
            ["bash", str(CTL_SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        self.assertEqual(
            res.returncode,
            expect_rc,
            f"Expected rc={expect_rc}, got {res.returncode}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}",
        )
        return json.loads(res.stdout)

    def test_uninstall_requires_owned_paths(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prefix = root / "app"
            prefix.mkdir()
            note = prefix / "notes.md"
            note.write_text("keep")
            args = ["--prefix", str(prefix), "--bin-dir", str(root / "bin"),
                    "--apps-dir", str(root / "apps"), "--data-dir", str(root / "data")]
            self._run_ctl("uninstall", *args, expect_rc=2)
            bundle = _make_synthetic_bundle(root / "app.tar.gz", "1")
            self._run_ctl("install", "--bundle", str(bundle), *args[:-1],
                          str(prefix / "data"), expect_rc=2)
            self._run_ctl("install", "--bundle", str(bundle), *args)
            self._run_ctl("uninstall", *args[:-1], str(prefix / "data"), expect_rc=2)
            stray = prefix / "current" / "memo"
            stray.write_text("preserve")
            self._run_ctl("uninstall", *args, expect_rc=2)
            self.assertEqual(stray.read_text(), "preserve")
            stray.unlink()
            self._run_ctl("uninstall", *args)
            self.assertEqual(note.read_text(), "keep")
            self.assertFalse((prefix / "current").exists())

    def test_install_offline_relaunch_upgrade_recovery_repair_uninstall(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m0-linux-test-") as td:
            # Include spaces and non-ASCII to cover PLAN.md additional trial cases
            root = Path(td) / "AIKB Pilot Café"
            root.mkdir(parents=True)

            prefix = root / "app prefix"
            bin_dir = root / "bin"
            apps_dir = root / "applications"
            data_dir = root / "user data"

            b1 = _make_synthetic_bundle(root / "bundle-0.1.0.tar.gz", "0.1.0-m0")
            b2 = _make_synthetic_bundle(root / "bundle-0.2.0.tar.gz", "0.2.0-m0")
            b3 = _make_synthetic_bundle(root / "bundle-0.3.0.tar.gz", "0.3.0-m0")

            # 1. Fresh install
            r_install = self._run_ctl(
                "install",
                "--bundle", str(b1),
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(r_install["status"], "ok")
            self.assertEqual(r_install["state"]["app_version"], "0.1.0-m0")

            # Seed synthetic user knowledge & receipt in data_dir
            welcome_md = data_dir / "personal" / "welcome.md"
            welcome_md.parent.mkdir(parents=True, exist_ok=True)
            original_md = "# Synthetic Preference\n\nUse metric measurements in recipes.\n"
            welcome_md.write_text(original_md, encoding="utf-8")
            original_hash = hashlib.sha256(welcome_md.read_bytes()).hexdigest()

            # 2. Offline relaunch via installed launcher
            launcher = bin_dir / "aikb"
            offline_env = dict(os.environ, AIKB_OFFLINE="1")
            relaunch = subprocess.run(
                [str(launcher), "--offline-check"],
                capture_output=True,
                text=True,
                env=offline_env,
                check=True,
            )
            self.assertIn("version=0.1.0-m0", relaunch.stdout)
            self.assertIn("offline=1", relaunch.stdout)
            self.assertIn("data_exists=yes", relaunch.stdout)

            # 3. App upgrade preserving user data byte-for-byte
            r_update = self._run_ctl(
                "update",
                "--bundle", str(b2),
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(r_update["status"], "ok")
            self.assertEqual(r_update["previous_version"], "0.1.0-m0")
            self.assertEqual(r_update["state"]["app_version"], "0.2.0-m0")
            self.assertEqual(hashlib.sha256(welcome_md.read_bytes()).hexdigest(), original_hash)

            # 4. Interrupted upgrade -> automatic rollback recovery preserving data
            r_rollback = self._run_ctl(
                "update",
                "--bundle", str(b3),
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
                "--simulate-failure",
                expect_rc=4,
            )
            self.assertEqual(r_rollback["status"], "rolled_back")
            self.assertEqual(r_rollback["restored_version"], "0.2.0-m0")
            self.assertTrue(r_rollback["data_preserved"])
            self.assertEqual(hashlib.sha256(welcome_md.read_bytes()).hexdigest(), original_hash)

            # 5. Corrupt installed binary + remove launcher -> repair restores integrity
            (prefix / "current" / "fixtures.json").write_text("CORRUPTED", encoding="utf-8")
            launcher.unlink()
            r_status_bad = self._run_ctl("status", "--prefix", str(prefix), "--data-dir", str(data_dir))
            self.assertEqual(r_status_bad["status"], "corrupted")
            self.assertFalse(r_status_bad["integrity_ok"])

            r_repair = self._run_ctl(
                "repair",
                "--bundle", str(b2),
                "--data-dir", str(data_dir),
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
            )
            self.assertEqual(r_repair["status"], "ok")
            self.assertTrue(r_repair["repaired"])
            self.assertIn("Launcher missing or not executable", r_repair["prior_errors"])
            self.assertTrue(launcher.exists())
            self.assertEqual(hashlib.sha256(welcome_md.read_bytes()).hexdigest(), original_hash)

            # 6. Uninstall preserves user data readable on disk
            r_uninstall = self._run_ctl(
                "uninstall",
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(r_uninstall["status"], "ok")
            self.assertTrue(r_uninstall["data_dir_preserved"])
            self.assertGreaterEqual(r_uninstall["preserved_file_count"], 1)
            self.assertFalse(launcher.exists())
            self.assertEqual(welcome_md.read_text(encoding="utf-8"), original_md)

            # 7. Reinstall after uninstall retains existing workspace data
            r_reinstall = self._run_ctl(
                "install",
                "--bundle", str(b2),
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(r_reinstall["status"], "ok")
            self.assertEqual(welcome_md.read_text(encoding="utf-8"), original_md)


class TestPilotBackendOfflineUpgradeAndRecovery(unittest.TestCase):
    """Verify the shared Python 3.12 pilot backend offline relaunch, upgrade & recovery."""

    def test_offline_relaunch_and_upgrade_recovery_in_isolated_sandbox(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-backend-m0-") as td:
            sandbox = Path(td) / "sandbox"

            # Fresh setup -> relaunch with new backend instance on same sandbox
            b1 = AikbBackend(sandbox_root=sandbox)
            choices = {"flow": "fresh", "storage": "local", "assistants": []}
            p1 = b1.preview("fresh", choices)
            a1 = b1.apply("fresh", choices, p1["preview_id"])
            self.assertEqual(a1["status"], "ok")
            ws_id = a1["data"]["workspace_id"]

            # Simulate offline relaunch (fresh backend instance pointing to same sandbox)
            b2 = AikbBackend(sandbox_root=sandbox)
            p2 = b2.preview("fresh", choices)
            a2 = b2.apply("fresh", choices, p2["preview_id"])
            self.assertEqual(a2["status"], "ok")
            self.assertEqual(a2["data"]["workspace_id"], ws_id)
            self.assertTrue(a2["data"]["reused_existing"])

            # Upgrade preserving data & customizations, no repeat on relaunch
            b_up = AikbBackend(sandbox_root=Path(td) / "upgrade-sandbox")
            b_up.inspect("upgrade")
            p_up = b_up.preview("upgrade", {"flow": "upgrade"})
            self.assertEqual(p_up["status"], "ok")
            a_up = b_up.apply("upgrade", {"flow": "upgrade"}, p_up["preview_id"])
            self.assertEqual(a_up["status"], "ok")
            self.assertEqual(a_up["data"]["workspace"]["custom_setting"], "keep-me")
            self.assertEqual(a_up["data"]["workspace"]["hook"], "user-managed")
            self.assertEqual(b_up.inspect("upgrade")["data"]["route"], "current")

            # Interrupted upgrade + restart + byte-for-byte restore recovery
            b3 = AikbBackend(sandbox_root=Path(td) / "interrupted-sandbox")
            b3.inspect("interrupted")
            p_int = b3.preview("interrupted", {"flow": "upgrade"})
            self.assertEqual(p_int["status"], "ok")
            a_int = b3.apply("interrupted", {"flow": "upgrade"}, p_int["preview_id"])
            self.assertEqual(a_int["status"], "interrupted")

            ins_after = b3.inspect("interrupted")
            self.assertEqual(ins_after["data"]["route"], "interrupted_recovery")

            r_prev = b3.preview("interrupted", {"flow": "restore"})
            self.assertEqual(r_prev["status"], "ok")
            restored = b3.restore("interrupted", {"flow": "restore"}, r_prev["preview_id"])
            self.assertEqual(restored["status"], "ok")
            self.assertTrue(restored["data"]["bytes_identical"])
            self.assertEqual(restored["data"]["workspace"]["format_version"], 1)


if __name__ == "__main__":
    unittest.main()
