"""Regression tests for Move B reconciled durability & merged runtime features.

Covers:
1. Parent-directory fsync (_fsync_dir) present and exercised on atomic metadata/entry writes.
2. Journaled uninstall recovery (interrupted mid-rmtree, including missing aikb-manifest.json):
   - status reports recovery_pending=True, recovery_command="uninstall"
   - re-running uninstall finishes cleanly with recovered="uninstall_completed", preserving data_dir
   - running install immediately after interrupted uninstall finishes uninstall and installs cleanly
   - unexpected user file left in half-deleted current/ is moved to recovered-* instead of deleted
   - user-modified launcher/desktop entry causes fail-closed refusal (rc=2)
3. Merged src/linux_runtime.py exposes both Claude's _system_gtk_probe() and Gemini's D-Bus risk check.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CTL = ROOT / "scripts" / "linux" / "aikb-linux-ctl.sh"
sys.path.insert(0, str(ROOT))

from src.linux_runtime import _system_gtk_probe, check_linux_runtime  # noqa: E402


def _make_fake_bundle(base: Path, version: str = "0.2.2-m0") -> Path:
    bundle = base / f"bundle-{version}"
    bundle.mkdir(parents=True, exist_ok=True)
    exe = bundle / "AIKB"
    exe.write_text("#!/usr/bin/env bash\necho ok\n", encoding="utf-8")
    exe.chmod(0o755)
    extra = bundle / "payload.txt"
    extra.write_text(f"payload-{version}\n", encoding="utf-8")
    files = {}
    for fp in sorted(bundle.rglob("*")):
        if fp.is_file():
            rel = fp.relative_to(bundle).as_posix()
            files[rel] = hashlib.sha256(fp.read_bytes()).hexdigest()
    manifest = {
        "app_version": version,
        "format_version": 2,
        "gui_backend": "gtk",
        "files": files,
    }
    (bundle / "aikb-manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    return bundle


def _run_ctl(*args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHON_BIN"] = sys.executable
    return subprocess.run(
        ["bash", str(CTL), *args],
        text=True,
        capture_output=True,
        env=env,
        check=False,
    )


def _write_interrupted_uninstall_journal(
    prefix: Path,
    bin_dir: Path,
    apps_dir: Path,
    data_dir: Path,
    known_manifests: list[dict],
) -> None:
    journal = {
        "owner": "AIKB-v1",
        "prefix": str(prefix.resolve()),
        "data_dir": str(data_dir.resolve()),
        "launcher": str((bin_dir / "aikb").resolve()),
        "desktop_file": str((apps_dir / "aikb.desktop").resolve()),
        "cmd": "uninstall",
        "txn": "deadbeef1234567890abcdef12345678",
        "phase": "remove",
        "known_manifests": known_manifests,
    }
    (prefix / "update-journal.json").write_text(json.dumps(journal, indent=2), encoding="utf-8")


def _load_manifest(tree: Path) -> dict:
    idx = tree / "aikb-manifest.json"
    m = json.loads(idx.read_text(encoding="utf-8"))
    m["_index"] = hashlib.sha256(idx.read_bytes()).hexdigest()
    return m


class ReconciledDurabilityTests(unittest.TestCase):
    def test_ctl_has_parent_dir_fsync_and_atomic_entry_writes(self) -> None:
        text = CTL.read_text(encoding="utf-8")
        self.assertIn("def _fsync_dir(", text)
        self.assertIn("os.fsync(fd)", text)
        self.assertIn("def write_file_durable(", text)
        self.assertIn("_fsync_dir(path.parent)", text)
        self.assertIn("_fsync_dir(prefix)", text)
        self.assertIn("def finish_uninstall(", text)

    def test_interrupted_uninstall_recovers_on_retry_and_preserves_data(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle = _make_fake_bundle(root, "0.2.2-m0")
            prefix = root / "prefix"
            bin_dir = root / "bin"
            apps_dir = root / "apps"
            data_dir = root / "data"
            data_dir.mkdir()
            note = data_dir / "important.md"
            note.write_text("user knowledge must survive interrupted uninstall\n", encoding="utf-8")

            res = _run_ctl(
                "install",
                "--bundle", str(bundle),
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

            # Simulate SIGKILL mid-uninstall: journal written, launcher deleted,
            # aikb-manifest.json already deleted from current/ while payload.txt remains.
            known = [_load_manifest(prefix / "current")]
            _write_interrupted_uninstall_journal(prefix, bin_dir, apps_dir, data_dir, known)
            (bin_dir / "aikb").unlink()
            (prefix / "current" / "aikb-manifest.json").unlink()

            st = _run_ctl("status", "--prefix", str(prefix), "--data-dir", str(data_dir))
            self.assertEqual(st.returncode, 0, st.stdout + st.stderr)
            st_json = json.loads(st.stdout)
            self.assertTrue(st_json["recovery_pending"])
            self.assertEqual(st_json["recovery_command"], "uninstall")

            # Re-running uninstall must cleanly finish recovery and preserve data_dir
            un = _run_ctl(
                "uninstall",
                "--prefix", str(prefix),
                "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(un.returncode, 0, un.stdout + un.stderr)
            un_json = json.loads(un.stdout)
            self.assertEqual(un_json["status"], "ok")
            self.assertEqual(un_json["recovered"], "uninstall_completed")
            self.assertTrue(un_json["data_dir_preserved"])
            self.assertFalse((prefix / "current").exists())
            self.assertFalse((prefix / "update-journal.json").exists())
            self.assertFalse((apps_dir / "aikb.desktop").exists())
            self.assertEqual(note.read_text(encoding="utf-8"), "user knowledge must survive interrupted uninstall\n")

    def test_uninstall_retry_preserves_replacement_with_its_own_valid_manifest(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prefix, bin_dir, apps, data = (root / n for n in ("prefix", "bin", "apps", "data"))
            args = ("--prefix", str(prefix), "--bin-dir", str(bin_dir),
                    "--apps-dir", str(apps), "--data-dir", str(data))
            install = _run_ctl("install", "--bundle", str(_make_fake_bundle(root)), *args)
            self.assertEqual(install.returncode, 0, install.stdout + install.stderr)
            tree = prefix / "current"
            _write_interrupted_uninstall_journal(prefix, bin_dir, apps, data, [_load_manifest(tree)])
            # A different complete bundle appeared while the controller was stopped.
            shutil.rmtree(tree)
            _make_fake_bundle(root, "replacement").rename(tree)
            payload = (tree / "payload.txt").read_bytes()
            retry = _run_ctl("uninstall", *args)
            self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
            self.assertEqual([f.read_bytes() for f in prefix.glob("recovered-*/current/payload.txt")], [payload])

    def test_interrupted_uninstall_followed_by_fresh_install_succeeds(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            b1 = _make_fake_bundle(root, "0.2.2-m0")
            b2 = _make_fake_bundle(root, "0.2.3-m0")
            prefix = root / "prefix"
            bin_dir = root / "bin"
            apps_dir = root / "apps"
            data_dir = root / "data"
            data_dir.mkdir()
            (data_dir / "keep.md").write_text("keep-me\n", encoding="utf-8")

            r1 = _run_ctl(
                "install", "--bundle", str(b1),
                "--prefix", str(prefix), "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir), "--data-dir", str(data_dir),
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)

            known = [_load_manifest(prefix / "current")]
            _write_interrupted_uninstall_journal(prefix, bin_dir, apps_dir, data_dir, known)
            (prefix / "current" / "AIKB").unlink()

            r2 = _run_ctl(
                "install", "--bundle", str(b2),
                "--prefix", str(prefix), "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir), "--data-dir", str(data_dir),
            )
            self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
            r2_json = json.loads(r2.stdout)
            self.assertEqual(r2_json["recovered"], "uninstall_completed")
            self.assertEqual(r2_json["state"]["app_version"], "0.2.3-m0")
            self.assertEqual((data_dir / "keep.md").read_text(encoding="utf-8"), "keep-me\n")

    def test_interrupted_uninstall_preserves_unlisted_user_file_in_recovered_dir(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle = _make_fake_bundle(root, "0.2.2-m0")
            prefix = root / "prefix"
            bin_dir = root / "bin"
            apps_dir = root / "apps"
            data_dir = root / "data"

            r1 = _run_ctl(
                "install", "--bundle", str(bundle),
                "--prefix", str(prefix), "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir), "--data-dir", str(data_dir),
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)

            known = [_load_manifest(prefix / "current")]
            _write_interrupted_uninstall_journal(prefix, bin_dir, apps_dir, data_dir, known)
            (prefix / "current" / "user-note.txt").write_text("do not delete me\n", encoding="utf-8")

            un = _run_ctl(
                "uninstall", "--prefix", str(prefix),
                "--bin-dir", str(bin_dir), "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(un.returncode, 0, un.stdout + un.stderr)
            recovered_files = list(prefix.glob("recovered-*/current/user-note.txt"))
            self.assertEqual(len(recovered_files), 1)
            self.assertEqual(recovered_files[0].read_text(encoding="utf-8"), "do not delete me\n")

    def test_interrupted_uninstall_refuses_user_modified_launcher(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle = _make_fake_bundle(root, "0.2.2-m0")
            prefix = root / "prefix"
            bin_dir = root / "bin"
            apps_dir = root / "apps"
            data_dir = root / "data"

            r1 = _run_ctl(
                "install", "--bundle", str(bundle),
                "--prefix", str(prefix), "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir), "--data-dir", str(data_dir),
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)

            known = [_load_manifest(prefix / "current")]
            _write_interrupted_uninstall_journal(prefix, bin_dir, apps_dir, data_dir, known)
            (bin_dir / "aikb").write_text("#!/bin/sh\necho user-custom\n", encoding="utf-8")

            un = _run_ctl(
                "uninstall", "--prefix", str(prefix),
                "--bin-dir", str(bin_dir), "--apps-dir", str(apps_dir),
                "--data-dir", str(data_dir),
            )
            self.assertEqual(un.returncode, 2, un.stdout + un.stderr)
            self.assertIn("Modified launcher", un.stdout)
            self.assertTrue((bin_dir / "aikb").exists())

    def test_real_sigkill_mid_uninstall_recovers_cleanly(self) -> None:
        """Real uncatchable SIGKILL mid-rmtree during uninstall recovers cleanly on retry."""
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            bundle = _make_fake_bundle(root, "0.2.2-m0")
            prefix = root / "prefix"
            bin_dir = root / "bin"
            apps_dir = root / "apps"
            data_dir = root / "data"
            data_dir.mkdir()
            note = data_dir / "vault.md"
            note.write_text("must survive real SIGKILL during uninstall\n", encoding="utf-8")

            r1 = _run_ctl(
                "install", "--bundle", str(bundle),
                "--prefix", str(prefix), "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir), "--data-dir", str(data_dir),
            )
            self.assertEqual(r1.returncode, 0, r1.stdout + r1.stderr)

            hook_dir = root / "hook"
            hook_dir.mkdir()
            (hook_dir / "sitecustomize.py").write_text(
                "import os, signal, sys\n"
                "def _h(ev, args):\n"
                "    if ev == 'shutil.rmtree' and args and str(args[0]).endswith('/current'):\n"
                "        os.kill(os.getpid(), signal.SIGKILL)\n"
                "if os.environ.get('AIKB_KILL_UNINSTALL') == '1':\n"
                "    sys.addaudithook(_h)\n",
                encoding="utf-8",
            )
            kill_env = os.environ.copy()
            kill_env["PYTHON_BIN"] = sys.executable
            kill_env["PYTHONPATH"] = str(hook_dir)
            kill_env["AIKB_KILL_UNINSTALL"] = "1"
            killed = subprocess.run(
                [
                    "bash", str(CTL), "uninstall",
                    "--prefix", str(prefix), "--bin-dir", str(bin_dir),
                    "--apps-dir", str(apps_dir), "--data-dir", str(data_dir),
                ],
                text=True, capture_output=True, env=kill_env, check=False,
            )
            self.assertEqual(killed.returncode, -9, killed.stdout + killed.stderr)
            self.assertTrue((prefix / "update-journal.json").exists())

            st = _run_ctl("status", "--prefix", str(prefix), "--data-dir", str(data_dir))
            self.assertEqual(st.returncode, 0)
            self.assertEqual(json.loads(st.stdout)["recovery_command"], "uninstall")

            retry = _run_ctl(
                "uninstall",
                "--prefix", str(prefix), "--bin-dir", str(bin_dir),
                "--apps-dir", str(apps_dir), "--data-dir", str(data_dir),
            )
            self.assertEqual(retry.returncode, 0, retry.stdout + retry.stderr)
            rj = json.loads(retry.stdout)
            self.assertEqual(rj["recovered"], "uninstall_completed")
            self.assertTrue(rj["data_dir_preserved"])
            self.assertFalse(prefix.exists())
            self.assertEqual(note.read_text(encoding="utf-8"), "must survive real SIGKILL during uninstall\n")

    def test_merged_linux_runtime_has_both_system_gtk_probe_and_dbus_risk(self) -> None:
        # _system_gtk_probe works on empty root without importing gi
        with tempfile.TemporaryDirectory() as td:
            probe = _system_gtk_probe(roots=(td,))
            self.assertEqual(probe["probe"], "system")
            self.assertFalse(probe["gi"])
            self.assertFalse(probe["gtk3"])
            self.assertIsNone(probe["webkit2_version"])

        # D-Bus headless risk warning still fires on tty + DISPLAY + /run/user bus
        report = check_linux_runtime(
            system_name="Linux",
            os_release_text='ID=ubuntu\nVERSION_ID="24.04"\nPRETTY_NAME="Ubuntu 24.04 LTS"\n',
            env={
                "DISPLAY": ":99",
                "XDG_SESSION_TYPE": "tty",
                "DBUS_SESSION_BUS_ADDRESS": "unix:path=/run/user/501/bus",
            },
            gtk_probe=lambda: {"gi": True, "gtk3": True, "webkit2_version": "4.1", "missing": []},
            qt_probe=lambda: {"available": False, "binding": None, "webengine": False, "missing": ["PySide6"]},
        )
        self.assertTrue(report["ready"])
        self.assertTrue(report["dbus"]["headless_user_bus_risk"])
        self.assertTrue(any("dbus-run-session" in w for w in report["warnings"]))


if __name__ == "__main__":
    unittest.main()
