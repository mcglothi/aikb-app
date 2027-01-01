"""RC-specific tests for the patches made for the release candidates.

AIKB_TEST_MIGRATOR=original runs the migrator tests against the unpatched milestone code (falsification).
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path, PurePosixPath
from unittest import mock

APP = Path(__file__).resolve().parents[1]
WORK = APP.parents[1]
sys.path.insert(0, str(APP))

if os.environ.get("AIKB_TEST_MIGRATOR") == "original":
    sys.path.insert(0, str(WORK / "m2"))
    mig = importlib.import_module("src.migrator")
else:
    from aikb_app.m2 import migrator as mig
from aikb_app import filelock, platform_dirs as pd


def make_ws(root: Path) -> Path:
    ws = root / "ws"
    (ws / "personal").mkdir(parents=True)
    (ws / "personal" / "notes.md").write_text("# notes\n- likes tea\n")
    (ws / "AGENTS.md").write_text("agents\n")
    venv_bin = ws / "_tools" / "aikb-search" / ".venv" / "bin"
    venv_bin.mkdir(parents=True)
    real = root / "outside-python"
    real.write_bytes(b"\x7fELF fake interpreter")
    os.symlink(str(real), venv_bin / "python3.14")          # absolute link, like a Homebrew venv
    os.symlink("python3.14", venv_bin / "python")             # relative link
    (venv_bin.parent / "lib").mkdir()
    (venv_bin.parent / "lib" / "site.py").write_text("# site\n")
    os.symlink("lib", venv_bin.parent / "lib64")               # link to a folder, like Linux venvs
    subprocess.run(["git", "init", "-q", str(ws)], check=True)
    return ws


def migrate(ws: Path, st: Path) -> dict:
    p = mig.preview_migration(ws, st)
    assert p["status"] == "ok", p
    return mig.apply_migration(ws, st, p["preview_id"])


class RecoveryWithSymlinks(unittest.TestCase):
    def test_restore_recreates_links_and_bytes(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, st = make_ws(root), root / "state"
            before = {p.relative_to(ws).as_posix(): (os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None)
                      for p in ws.rglob("*") if not p.relative_to(ws).as_posix().startswith(".git/")}
            r = migrate(ws, st)
            self.assertEqual(r["status"], "ok", r)
            self.assertTrue((ws / ".aikb" / "workspace.json").is_file())
            res = mig.restore_from_recovery(ws, st)
            self.assertEqual(res["status"], "ok", res)
            after = {p.relative_to(ws).as_posix(): (os.readlink(p) if p.is_symlink() else p.read_bytes() if p.is_file() else None)
                     for p in ws.rglob("*") if not p.relative_to(ws).as_posix().startswith(".git/")}
            self.assertEqual(before, after)
            self.assertEqual(res.get("symlinks_restored"), 3)
            lib64 = ws / "_tools" / "aikb-search" / ".venv" / "lib64"
            self.assertTrue(lib64.is_symlink(), "folder link must come back as a link, not a real folder")
            self.assertEqual(res.get("symlinks_not_restored"), [])

    def test_unrecorded_symlink_in_archive_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, st = make_ws(root), root / "state"
            r = migrate(ws, st)
            man_p = st / "recoveries" / f"{r['recovery_id']}.manifest.json"
            man = json.loads(man_p.read_text())
            arch = Path(man["archive_path"])
            # Re-pack with an extra link the manifest never recorded, and re-seal the archive checksum.
            tmp = arch.with_suffix(".evil")
            with tarfile.open(arch, "r:gz") as src, tarfile.open(tmp, "w:gz") as dst:
                for m in src.getmembers():
                    dst.addfile(m, src.extractfile(m) if m.isfile() else None)
                evil = tarfile.TarInfo("personal/escape")
                evil.type, evil.linkname = tarfile.SYMTYPE, "/etc"
                dst.addfile(evil)
            os.replace(tmp, arch)
            man["archive_sha256"] = mig.sha256_file(arch)
            man_p.write_text(json.dumps(man))
            res = mig.restore_from_recovery(ws, st)
            self.assertEqual(res["status"], "error")
            self.assertEqual(res["error_code"], "unsafe_recovery_archive")
            self.assertTrue((ws / ".aikb" / "workspace.json").is_file(), "workspace must be left as it was")


class RestoreCleanup(unittest.TestCase):
    def test_old_copy_with_read_only_git_objects_is_removed(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, st = make_ws(root), root / "state"
            subprocess.run(["git", "-C", str(ws), "hash-object", "-w", "personal/notes.md"], check=True,
                           capture_output=True)
            migrate(ws, st)
            real = os.unlink

            def windows_unlink(path, *, dir_fd=None):  # Windows won't delete a read-only file
                info = os.stat(path, dir_fd=dir_fd, follow_symlinks=False)
                if not stat.S_ISLNK(info.st_mode) and not info.st_mode & stat.S_IWRITE:
                    raise PermissionError(13, "read-only", str(path))
                real(path, dir_fd=dir_fd)

            with mock.patch.object(os, "unlink", windows_unlink):
                res = mig.restore_from_recovery(ws, st)
            self.assertEqual(res["status"], "ok", res)
            self.assertEqual(list(root.glob(".aikb-pre-restore-*")), [])

    def test_old_copy_is_kept_if_the_swap_and_the_rollback_both_fail(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, st = make_ws(root), root / "state"
            migrate(ws, st)
            real, calls = Path.rename, []

            def rename(self, target):
                calls.append(self)
                if len(calls) > 1:
                    raise PermissionError(13, "held")
                return real(self, target)

            with mock.patch.object(Path, "rename", rename), self.assertRaises(PermissionError):
                mig.restore_from_recovery(ws, st)
            kept = list(root.glob(".aikb-pre-restore-*"))
            self.assertEqual(len(kept), 1, "the only copy of the workspace must survive")
            self.assertTrue((kept[0] / "personal" / "notes.md").is_file())


class FreeSpace(unittest.TestCase):
    def test_preflight_uses_workspace_size(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, st = make_ws(root), root / "state"
            (ws / "personal" / "big.bin").write_bytes(os.urandom(3 * 1024 * 1024))
            need = filelock.estimate_recovery_bytes(ws)
            self.assertGreater(need, 2 * 3 * 1024 * 1024)
            low = mig.inspect_workspace(ws, st, simulated_free_bytes=need - 1)
            self.assertFalse(low["preflight"]["free_space_ok"])
            ok = mig.inspect_workspace(ws, st, simulated_free_bytes=need + 1)
            self.assertTrue(ok["preflight"]["free_space_ok"])


class CloudSyncVolumeProbe(unittest.TestCase):
    def test_uses_cross_platform_volume_probe(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(mig.shutil, "disk_usage", wraps=mig.shutil.disk_usage) as probe:
                result = mig.assess_cloud_sync_risk(Path(td))
            self.assertEqual(result["status"], "clear")
            probe.assert_called_once_with(Path(td).resolve())

    def test_probe_error_suspends_publishing(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.object(mig.shutil, "disk_usage", side_effect=OSError("volume unavailable")):
                result = mig.assess_cloud_sync_risk(Path(td))
            self.assertEqual(result["status"], "inconclusive")
            self.assertTrue(result["suspend_auto_publish"])


class ConcurrentLock(unittest.TestCase):
    def test_second_apply_is_blocked_while_lock_held(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, st = make_ws(root), root / "state"
            st.mkdir()
            p = mig.preview_migration(ws, st)
            holder = subprocess.Popen([sys.executable, "-c",
                "import os,sys,time; sys.path.insert(0, sys.argv[2]); from aikb_app import filelock;"
                "fd=os.open(sys.argv[1], os.O_CREAT|os.O_RDWR); filelock.lock_nb(fd); print('locked', flush=True); time.sleep(600)",
                str(st / "migration.lock"), str(APP)], stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(holder.stdout.readline().strip(), "locked")
                self.assertTrue(mig.inspect_workspace(ws, st)["preflight"]["concurrent_session"])
                r = mig.apply_migration(ws, st, p["preview_id"])
                self.assertEqual(r.get("error_code"), "concurrent_session", r)
            finally:
                holder.kill(); holder.wait()
                for _ in range(100):  # Windows frees the file a moment after the process ends
                    try:
                        (st / "migration.lock").unlink(missing_ok=True)
                        break
                    except PermissionError:
                        time.sleep(0.05)


class PlatformDirs(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        os.environ["AIKB_APP_HOME"] = self.td.name

    def tearDown(self):
        os.environ.pop("AIKB_APP_HOME", None)
        self.td.cleanup()

    def test_refuses_wsl_and_appdata_paths(self):
        self.assertIn("WSL", pd.workspace_problem(Path(r"\\wsl.localhost\Ubuntu\home\me\AIKB")))
        self.assertIn("WSL", pd.workspace_problem(Path(r"\\wsl$\Ubuntu\home\me\AIKB")))
        self.assertIsNotNone(pd.workspace_problem(pd.state_dir()))
        self.assertIsNone(pd.workspace_problem(Path(self.td.name).parent / "some-AIKB"))
        orig = pd.is_wsl
        pd.is_wsl = lambda: True
        try:
            # Inside WSL paths are POSIX; a WindowsPath would turn the slashes around.
            self.assertIn("Windows drive", pd.workspace_problem(PurePosixPath("/mnt/c/Users/me/AIKB")))
            self.assertIsNone(pd.workspace_problem(Path("/home/me/AIKB")))
        finally:
            pd.is_wsl = orig

    def test_config_roundtrip_and_cli_defaults(self):
        self.assertIsNone(pd.configured_workspace())
        pd.save_config({"workspace": "/x/AIKB"})
        self.assertEqual(pd.configured_workspace(), Path("/x/AIKB"))
        class A: workspace = None; staging = None; state = None
        a = A(); pd.fill_default_dirs(a)
        self.assertEqual((a.workspace, a.staging, a.state),
                         (str(Path("/x/AIKB")), str(pd.staging_dir()), str(pd.state_dir())))


class EntryPoints(unittest.TestCase):
    def run_main(self, *args, inp=None, env=None):
        return subprocess.run([sys.executable, "-m", "aikb_app.main", *args], input=inp, capture_output=True, text=True,
                              cwd=APP, env={**os.environ, "PYTHONPATH": str(APP), **(env or {})}, timeout=60)

    def test_version(self):
        r = self.run_main("--version")
        self.assertEqual(json.loads(r.stdout)["version"], "2.0.0-rc.9")

    @unittest.skipUnless(os.name == "nt", "only Windows looks in the current folder first")
    def test_a_program_in_the_project_folder_is_never_started(self):
        """An assistant starts AIKB inside the project it works on, and that may be a stranger's."""
        with tempfile.TemporaryDirectory() as td:
            for name in ("git.exe", "gh.exe", "aikb-planted.exe"):
                shutil.copy(Path(os.environ["SystemRoot"]) / "System32/whoami.exe", Path(td) / name)
            code = ("import shutil, subprocess, aikb_app\nfrom aikb_app import filelock\n"
                    "print(filelock.git_executable()); print(shutil.which('gh'))\n"
                    "try: subprocess.run(['aikb-planted'])\nexcept FileNotFoundError: print('not started')")
            r = subprocess.run([sys.executable, "-P", "-c", code], cwd=td, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(APP)}, timeout=60)
            git, gh, planted = r.stdout.splitlines()
            for found in (git, gh):
                self.assertTrue(found == "None" or Path(found).is_absolute() and Path(td).resolve() not in Path(found).resolve().parents, found)
            self.assertEqual(planted, "not started")

    def test_an_empty_or_relative_place_in_the_search_path_is_left_out(self):
        with tempfile.TemporaryDirectory() as td:
            name = "aikb-planted.exe" if os.name == "nt" else "aikb-planted"
            Path(td, name).write_text("#!/bin/sh\n"); Path(td, name).chmod(0o755)
            for extra in ("", "."):
                env = {**os.environ, "PYTHONPATH": str(APP), "PATH": os.environ["PATH"].rstrip(os.pathsep) + os.pathsep + extra}
                r = subprocess.run([sys.executable, "-P", "-c", "import shutil, os, aikb_app; print(shutil.which('aikb-planted'), len(os.environ['PATH']) > 5)"],
                                   cwd=td, capture_output=True, text=True, env=env, timeout=60)
                self.assertEqual(r.stdout.split(), ["None", "True"], r.stderr)

    def test_a_git_found_through_the_current_folder_is_not_used(self):
        with mock.patch("shutil.which", return_value=os.path.join(".", "git.exe")):
            self.assertNotEqual(filelock.git_executable(), os.path.join(".", "git.exe"))

    def test_a_module_in_the_project_folder_is_never_loaded(self):
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "json.py").write_text("open('ran', 'w')\n")
            started = subprocess.run(pd.mcp_command("codex")[:-3] + ["--version"], cwd=td, capture_output=True, env={**os.environ, "PYTHONPATH": str(APP)}, timeout=60)
            self.assertEqual(started.returncode, 0, started.stderr)
            self.assertFalse((Path(td) / "ran").exists())

    def test_mcp_without_workspace_explains(self):
        with tempfile.TemporaryDirectory() as td:
            r = self.run_main("mcp", "--assistant", "claude-code", env={"AIKB_APP_HOME": td})
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("No AIKB workspace is set up yet", r.stderr)

    def test_mcp_stdio_handshake(self):
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"; ws.mkdir()
            msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize",
                     "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}]
            r = self.run_main("mcp", "--assistant", "claude-code", "--workspace", str(ws),
                              inp="\n".join(json.dumps(m) for m in msgs) + "\n", env={"AIKB_APP_HOME": td})
            replies = [json.loads(l) for l in r.stdout.splitlines() if l.strip()]
            ids = {m.get("id") for m in replies}
            self.assertIn(1, ids, r.stderr[-500:])
            tools = next(m for m in replies if m.get("id") == 2)["result"]["tools"]
            self.assertTrue(len(tools) >= 1)


if __name__ == "__main__":
    unittest.main()


class LegacyFolderUntilUpgrade(unittest.TestCase):
    """Opening a real-layout 1.x folder changes nothing in it until the user approves the upgrade."""

    def test_open_writes_nothing_then_upgrade_enables_writes(self):
        from aikb_app.backend import Aikb2PreviewBackend
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws"
            (ws / "personal").mkdir(parents=True)
            (ws / "_index.md").write_text("# index\n")
            (ws / "_state.yaml").write_text("state: {}\n")
            (ws / "AGENTS.md").write_text("agents\n")
            (ws / "personal" / "notes.md").write_text("- note\n")
            subprocess.run(["git", "init", "-q", str(ws)], check=True)
            before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if ".git" not in p.parts)
            b = Aikb2PreviewBackend(ws, root / "staging", root / "state")
            ov = b.get_overview()
            self.assertEqual(ov["migration_inspect"]["route"], "upgrade_detect")
            r = b.set_assistant_access("claude-code", "read-only", ["personal"])
            self.assertEqual(r.get("error_code"), "upgrade_required")
            after = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*") if ".git" not in p.parts)
            self.assertEqual(before, after, "opening a 1.x folder must not write into it")
            p = b.preview_migration()
            self.assertEqual(b.apply_migration(p["preview_id"])["status"], "ok")
            r = b.set_assistant_access("claude-code", "read-only", ["personal"])
            self.assertEqual(r["status"], "ok", r)
            self.assertTrue((ws / ".aikb" / "grants.json").is_file())

    def test_new_workspace_is_current_not_upgrade(self):
        from aikb_app.backend import Aikb2PreviewBackend
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            b = Aikb2PreviewBackend(root / "ws", root / "staging", root / "state")
            self.assertEqual(b.get_overview()["migration_inspect"]["route"], "current")


class EarlierBuildWroteInto1x(unittest.TestCase):
    def test_1x_folder_with_preview_written_meta_still_offers_upgrade(self):
        from aikb_app.m2 import migrator
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            (ws / ".aikb").mkdir(parents=True)
            (ws / "_index.md").write_text("# i\n")
            (ws / "_state.yaml").write_text("s: 1\n")
            (ws / ".aikb" / "workspace.json").write_text(json.dumps(
                {"format": "aikb.workspace/2", "workspace_id": "ws-x", "capture_paused": False}))
            self.assertEqual(migrator.inspect_workspace(ws, Path(td) / "state")["route"], "upgrade_detect")
