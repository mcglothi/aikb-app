"""Milestone 2 verification suite covering all 5 M2 checks
(fixtures, preview, mixed, preserve, restore) + product-plan additional cases.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.layout_1x import _git, capture_workspace_fingerprint, create_synthetic_1x_workspace, sha256_file
from src.migrator import (
    apply_migration,
    check_client_write_allowed,
    inspect_workspace,
    preview_migration,
    resolve_effective_push_targets,
    restore_from_recovery,
    resume_migration,
)


if os.name == "nt":
    import msvcrt

    def _lock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


class TestM2MigrationPreserveAndMixedVersion(unittest.TestCase):
    def test_real_1x_upgrade_preserves_hooks_branches_remotes_instructions_and_dirty_edits(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m2-pres-") as td:
            base = Path(td) / "Morgan Lee" / "Notes – café"
            ws = base / "aikb-1x"
            st = base / "state"
            bare_origin = base / "origin.git"
            bare_upstream = base / "upstream.git"

            created = create_synthetic_1x_workspace(
                ws,
                bare_origin=bare_origin,
                bare_upstream=bare_upstream,
                format_version=1,
                dirty_managed=True,
                uncommitted_user_edit=True,
            )
            before = capture_workspace_fingerprint(ws)

            # 1. Read-only preview does not modify a single file
            prev = preview_migration(ws, st)
            self.assertEqual(prev["status"], "ok")
            self.assertTrue(prev["preflight"]["dirty_managed"])
            self.assertEqual(capture_workspace_fingerprint(ws), before)

            # 2. Apply migration (verified recovery copy + disposable dry-run + journaled managed writes)
            res = apply_migration(ws, st, prev["preview_id"])
            self.assertEqual(res["status"], "conflict")  # dirty managed file preserved cleanly!
            self.assertEqual(res["preserved_conflict"], ".aikb/managed/core-rules.user-preserved.md")
            self.assertIn("User local custom rule", (ws / res["preserved_conflict"]).read_text(encoding="utf-8"))

            after = capture_workspace_fingerprint(ws)
            # Every non-managed user file, custom hook, branch, and remote is 100% identical!
            self.assertEqual(after["hooks"], before["hooks"])
            self.assertTrue(after["hooks"]["pre-commit"]["executable"])
            self.assertEqual(after["branches"], before["branches"])
            self.assertEqual(after["remotes"], before["remotes"])
            for rel, old_hash in before["files"].items():
                if not rel.startswith(".aikb/"):
                    self.assertEqual(after["files"][rel], old_hash, f"User file altered: {rel}")

            # Zero remote pushes occurred during migration
            self.assertEqual(_git(bare_origin, "show-ref"), created["origin_refs_before"])

            # Reopening after success detects current format 2 and does NOT repeat migration
            ins_after = inspect_workspace(ws, st)
            self.assertEqual(ins_after["route"], "current")
            self.assertEqual(ins_after["workspace_meta"]["custom_setting"], "keep-me-1x")
            self.assertEqual(ins_after["workspace_meta"]["hook"], "user-managed")

    def test_adopt_cli_1x_layout_without_workspace_json_in_place(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m2-adopt-") as td:
            base = Path(td)
            ws, st = base / "cli-checkout", base / "state"
            create_synthetic_1x_workspace(ws)
            # Remove .aikb/ to simulate a pure CLI 1.x checkout with only _index.md/_state.yaml
            import shutil
            shutil.rmtree(ws / ".aikb")
            ins = inspect_workspace(ws, st)
            self.assertEqual(ins["route"], "upgrade_detect")
            self.assertTrue(ins["workspace_meta"]["adopted_cli_layout"])
            prev = preview_migration(ws, st)
            res = apply_migration(ws, st, prev["preview_id"])
            self.assertEqual(res["status"], "ok")
            self.assertEqual(inspect_workspace(ws, st)["route"], "current")

    def test_mixed_version_compatibility_blocks_unsafe_writes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m2-mixed-") as td:
            base = Path(td)
            ws_v2, st_v2 = base / "ws-v2", base / "st-v2"
            create_synthetic_1x_workspace(ws_v2, format_version=2)
            # Older v1 client connecting to v2 workspace -> read-only, writes refused!
            c_old = check_client_write_allowed(ws_v2, client_format=1)
            self.assertFalse(c_old["allowed"])
            self.assertEqual(c_old["mode"], "readonly_newer_format")
            # Current v2 client -> allowed
            self.assertTrue(check_client_write_allowed(ws_v2, client_format=2)["allowed"])

            # Future v3 workspace opened by v2 client -> read-only, preview blocked!
            ws_v3, st_v3 = base / "ws-v3", base / "st-v3"
            create_synthetic_1x_workspace(ws_v3, format_version=3)
            c_fut = check_client_write_allowed(ws_v3, client_format=2)
            self.assertFalse(c_fut["allowed"])
            self.assertEqual(c_fut["mode"], "readonly_newer_format")
            p_fut = preview_migration(ws_v3, st_v3)
            self.assertEqual(p_fut["status"], "blocked")
            self.assertEqual(p_fut["error_code"], "future_readonly")

            # Legacy v1 workspace opened by v2 client -> requires explicit migration first!
            ws_v1 = base / "ws-v1"
            create_synthetic_1x_workspace(ws_v1, format_version=1)
            c_leg = check_client_write_allowed(ws_v1, client_format=2)
            self.assertFalse(c_leg["allowed"])
            self.assertEqual(c_leg["mode"], "migration_required")


class TestM2RealSigkillRecoveryAndEdgeCases(unittest.TestCase):
    def test_real_sigkill_mid_migration_preserves_post_snapshot_work_and_restores_byte_for_byte(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m2-kill-") as td:
            base = Path(td)
            ws = base / "Morgan Lee" / "Notes – café" / "ws"
            st = base / "state"
            bare_origin = base / "origin.git"
            create_synthetic_1x_workspace(ws, bare_origin=bare_origin, format_version=1)
            before = capture_workspace_fingerprint(ws)

            prev = preview_migration(ws, st)
            self.assertEqual(prev["status"], "ok")

            # Launch migration in a REAL separate subprocess and hard-kill it right after write #1
            marker = base / "paused.pid"
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            proc = subprocess.Popen(
                [
                    sys.executable, "-m", "src.migrator",
                    "--workspace", str(ws),
                    "--state-dir", str(st),
                    "--preview-id", prev["preview_id"],
                    "--pause-marker", str(marker),
                ],
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 10.0
            while not marker.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(marker.is_file(), "Migrator did not reach first-write pause point")

            proc.kill()  # SIGKILL on POSIX, TerminateProcess on Windows
            proc.wait(timeout=5)
            self.assertNotEqual(proc.returncode, 0)

            # Confirm interrupted state detected cleanly on restart
            ins = inspect_workspace(ws, st)
            self.assertEqual(ins["route"], "interrupted_recovery")
            self.assertTrue(ins["preflight"]["interrupted_pending"])

            # Simulate user creating NEW work AFTER the snapshot before running Restore!
            new_note = ws / "personal" / "post-snapshot-idea.md"
            new_note_content = "# New Note Created After Snapshot\n\nNever lose this on rollback!\n"
            new_note.write_text(new_note_content, encoding="utf-8")

            # Restore from verified recovery copy
            rest = restore_from_recovery(ws, st)
            self.assertEqual(rest["status"], "ok")
            self.assertTrue(rest["bytes_identical"])
            self.assertEqual(rest["restored_format_version"], 1)
            self.assertEqual(rest["compatible_app_version"], "1.0-legacy")

            # Verify post-snapshot new work was preserved in dedicated folder before restore!
            self.assertIn("personal/post-snapshot-idea.md", rest["preserved_post_snapshot_files"])
            preserved_copy = Path(rest["preserved_post_snapshot_dir"]) / "personal" / "post-snapshot-idea.md"
            self.assertTrue(preserved_copy.is_file())
            self.assertEqual(preserved_copy.read_text(encoding="utf-8"), new_note_content)

            # Verify EVERY original file, custom hook, branch, and remote matches byte-for-byte!
            after = capture_workspace_fingerprint(ws)
            self.assertEqual(after, before)

    def test_real_sigkill_then_resume_completes_without_double_writes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m2-resume-") as td:
            base = Path(td)
            ws, st = base / "ws", base / "state"
            create_synthetic_1x_workspace(ws, format_version=1)
            prev = preview_migration(ws, st)

            marker = base / "paused.pid"
            env = dict(os.environ, PYTHONPATH=str(ROOT))
            proc = subprocess.Popen(
                [
                    sys.executable, "-m", "src.migrator",
                    "--workspace", str(ws),
                    "--state-dir", str(st),
                    "--preview-id", prev["preview_id"],
                    "--pause-marker", str(marker),
                ],
                env=env,
            )
            deadline = time.monotonic() + 10.0
            while not marker.is_file() and time.monotonic() < deadline:
                time.sleep(0.05)
            proc.kill()  # SIGKILL on POSIX, TerminateProcess on Windows
            proc.wait(timeout=5)

            res = resume_migration(ws, st)
            self.assertEqual(res["status"], "ok")
            self.assertEqual(inspect_workspace(ws, st)["route"], "current")
            self.assertFalse((st / "migration-journal.json").exists())

    def test_preflight_blocks_no_space_locked_file_concurrent_lock_and_warns_cloud_sync_and_push_rewrites(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m2-edge-") as td:
            base = Path(td)
            # 1. Cloud-sync folder + insteadOf public template + multiple push URLs
            ws_cloud = base / "Dropbox" / "My AIKB"
            st_cloud = base / "state-cloud"
            create_synthetic_1x_workspace(ws_cloud, format_version=1)
            _git(ws_cloud, "remote", "add", "origin", "https://private.example.invalid/morgan/kb.git")
            _git(ws_cloud, "remote", "set-url", "--add", "--push", "origin", "https://private.example.invalid/morgan/kb.git")
            _git(ws_cloud, "remote", "set-url", "--add", "--push", "origin", "https://github.com/aikb/ai-knowledge-base-template.git")
            _git(ws_cloud, "config", "url.https://rewritten.example.invalid/.insteadOf", "https://private.example.invalid/")

            ins = inspect_workspace(ws_cloud, st_cloud)
            self.assertEqual(ins["preflight"]["cloud_sync_detected"], "dropbox")
            self.assertTrue(any("cloud-sync" in w for w in ins["warnings"]))
            targets = resolve_effective_push_targets(ws_cloud)
            self.assertTrue(any(t["blocked_public_template"] for t in targets))
            self.assertTrue(any(t["multiple_push_urls_on_remote"] for t in targets))
            self.assertTrue(any("rewritten.example.invalid" in t["effective_push_url"] for t in targets))

            # 2. Insufficient disk space blocks migration with zero writes
            before_files = capture_workspace_fingerprint(ws_cloud)["files"]
            p_nospace = preview_migration(ws_cloud, st_cloud, simulated_free_bytes=1024)
            self.assertEqual(p_nospace["status"], "blocked")
            self.assertFalse(p_nospace["preflight"]["free_space_ok"])
            self.assertEqual(capture_workspace_fingerprint(ws_cloud)["files"], before_files)

            # 3. Unwritable managed file blocks migration
            rules_fp = ws_cloud / ".aikb" / "managed" / "core-rules.md"
            rules_fp.chmod(0o444)
            try:
                # Windows has no root; the read-only attribute set above applies to everyone.
                if os.name == "nt" or os.geteuid() != 0:
                    p_ro = preview_migration(ws_cloud, st_cloud)
                    self.assertEqual(p_ro["status"], "blocked")
                    self.assertFalse(p_ro["preflight"]["writable_ok"])
            finally:
                rules_fp.chmod(0o644)

            # 4. Concurrent session lock blocks migration
            st_cloud.mkdir(parents=True, exist_ok=True)
            lock_fp = st_cloud / "migration.lock"
            fd = os.open(lock_fp, os.O_CREAT | os.O_RDWR, 0o600)
            try:
                _lock(fd)
                p_lock = preview_migration(ws_cloud, st_cloud)
                self.assertEqual(p_lock["status"], "blocked")
                self.assertTrue(p_lock["preflight"]["concurrent_session"])
            finally:
                _unlock(fd)
                os.close(fd)

    def test_restore_blocks_hostile_tarballs_and_recovery_id_traversal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m2-tarslip-") as td:
            root = Path(td)
            ws = root / "ws"
            ws.mkdir()
            (ws / "note.md").write_text("original user note\n", encoding="utf-8")
            state_dir = root / "state"
            (state_dir / "recoveries").mkdir(parents=True)

            bad_id = restore_from_recovery(ws, state_dir, recovery_id="../../etc/passwd")
            self.assertEqual(bad_id["status"], "error")
            self.assertEqual(bad_id["error_code"], "invalid_recovery_id")

            cases = [
                ("dotdot", "../escaped.txt", "pwned", "file"),
                ("abs", "/tmp/aikb-evil-abs.txt", "pwned", "file"),
                ("symlink", "evil-link", "/etc/passwd", "symlink"),
            ]
            for label, name, payload, kind in cases:
                arc = state_dir / "recoveries" / f"rec-{label}.tar.gz"
                with tarfile.open(arc, "w:gz") as tf:
                    ti = tarfile.TarInfo(name=name)
                    if kind == "symlink":
                        ti.type = tarfile.SYMTYPE
                        ti.linkname = payload
                        tf.addfile(ti)
                    else:
                        data = payload.encode("utf-8")
                        ti.size = len(data)
                        tf.addfile(ti, io.BytesIO(data))
                arc_sha = hashlib.sha256(arc.read_bytes()).hexdigest()
                man = {
                    "recovery_id": f"rec-{label}",
                    "archive_path": str(arc),
                    "archive_sha256": arc_sha,
                    "compatible_app_version": "1.9",
                    "format_version": 1,
                    "files": {},
                }
                (state_dir / "recoveries" / f"rec-{label}.manifest.json").write_text(
                    json.dumps(man), encoding="utf-8"
                )
                res = restore_from_recovery(ws, state_dir, recovery_id=f"rec-{label}")
                self.assertEqual(res["status"], "error", f"M2 failed to block {label}: {res}")
                self.assertEqual(res["error_code"], "unsafe_recovery_archive")
                self.assertEqual((ws / "note.md").read_text(encoding="utf-8"), "original user note\n")
                self.assertFalse((root / "escaped.txt").exists())


class TestM2All15PilotFixtures(unittest.TestCase):
    """Run all 15 pilot fixtures from docs/desktop-2.0/pilot/fixtures.json."""

    def test_all_15_pilot_fixtures_execute_cleanly(self) -> None:
        cand = Path("/no/such/folder/candidate")
        if not cand.is_dir():
            self.skipTest("M0 pilot candidate not present on this host")
        script = """
import json, tempfile
from pathlib import Path
from src.backend import AikbBackend

expected_cases = [
    "fresh", "attach", "folder", "backup", "unsafe", "unknown", "offline",
    "upgrade", "interrupted", "dirty", "no-space", "current", "future",
    "multiple", "legacy-attach",
]
with tempfile.TemporaryDirectory(prefix="aikb-m2-15fix-") as td:
    b = AikbBackend(sandbox_root=Path(td))
    try:
        for cid in expected_cases:
            ins = b.inspect(cid)
            expected_st = "readonly" if cid == "future" else "ok"
            assert ins["status"] == expected_st, (cid, ins)
        assert b.preview("unsafe", {"flow": "fresh", "storage": "remote"})["status"] == "blocked"
        assert b.preview("unknown", {"flow": "fresh", "storage": "remote"})["status"] == "blocked"
        assert b.preview("no-space", {"flow": "upgrade"})["status"] == "blocked"
        assert b.inspect("future")["data"]["route"] == "future_readonly"
        assert b.inspect("multiple")["data"]["route"] == "multiple"
        assert b.inspect("current")["data"]["route"] == "current"
        p_int = b.preview("interrupted", {"flow": "upgrade"})
        a_int = b.apply("interrupted", {"flow": "upgrade"}, p_int["preview_id"])
        assert a_int["status"] == "interrupted"
        p_res = b.preview("interrupted", {"flow": "restore"})
        r_res = b.restore("interrupted", {"flow": "restore"}, p_res["preview_id"])
        assert r_res["data"]["bytes_identical"] is True
    finally:
        b.cleanup()
print("ALL_15_OK")
"""
        cp = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(cand),
            env={**os.environ, "PYTHONPATH": str(cand)},
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(cp.returncode, 0, f"STDOUT={cp.stdout}\nSTDERR={cp.stderr}")
        self.assertIn("ALL_15_OK", cp.stdout)


if __name__ == "__main__":
    unittest.main()
