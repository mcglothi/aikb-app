"""Cross-Milestone Trial Edge-Case Matrix (`docs/desktop-2.0/product-plan.md` lines 54-60).

Exercises all 5 additional trial scenarios using paths containing spaces and Unicode
(`Morgan Lee/AIKB — Café Ångström`):
1. Mixed-version offline reconnect + unknown-device read-only guard.
2. Private->public flip, multi-push URLs, cloud-sync folder & inconclusive fallback.
3. Locked/unreadable file & simulated ENOSPC during backup (zero partial archive).
4. Displayed promises vs reality: Pause, Disconnect, Undo, and older Backup restore.
5. Reinstall after uninstall locating & adopting an existing Unicode workspace safely.
"""

from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

WORK_ROOT = Path(__file__).resolve().parents[2]
M1_DIR = WORK_ROOT / "m1"
M2_DIR = WORK_ROOT / "m2"
M3_DIR = WORK_ROOT / "m3"
PREVIEW_DIR = WORK_ROOT / "aikb-2.0-preview"

for p in (M1_DIR, PREVIEW_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def _load(alias: str, path: Path, root: Path) -> Any:
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    spec = importlib.util.spec_from_file_location(alias, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[alias] = mod
    spec.loader.exec_module(mod)
    return mod


from src.service import AikbM1Service  # noqa: E402
from src.mcp_adapter import AikbM1McpAdapter  # noqa: E402
import src as _src_pkg  # noqa: E402

for extra in (M2_DIR / "src", WORK_ROOT / "m4" / "src"):
    if str(extra) not in _src_pkg.__path__:
        _src_pkg.__path__.append(str(extra))

m2_migrator = _load("tm_m2_migrator", M2_DIR / "src" / "migrator.py", M2_DIR)
m2_layout = _load("tm_m2_layout", M2_DIR / "src" / "layout_1x.py", M2_DIR)
m3_sync = _load("tm_m3_sync", M3_DIR / "m3_sync" / "sync_and_restore.py", M3_DIR)


class TrialEdgeCaseMatrixTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="aikb_trial_matrix_")
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        # Ensure any chmod 0o000 files are restored before cleanup
        for fp in self.root.rglob("*"):
            try:
                if fp.is_file():
                    fp.chmod(fp.stat().st_mode | 0o600)
            except OSError:
                pass
        self._tmp.cleanup()

    def test_01_mixed_version_offline_reconnect_and_unknown_device(self) -> None:
        bare = self.root / "remotes" / "origin.git"
        bare.parent.mkdir(parents=True)
        m3_sync._git(bare.parent, "init", "--bare", "-b", "main", str(bare))

        # Computer A starts on v1, pushes initial workspace
        ws_a = self.root / "Comp A" / "AIKB — Café"
        st_a = self.root / "state-a"
        m2_layout.create_synthetic_1x_workspace(ws_a, bare_origin=bare, format_version=1)
        m3_sync._git(ws_a, "push", "-u", "origin", "main")

        # Computer B clones while both are on v1 (goes offline)
        ws_b = self.root / "Comp B" / "AIKB — Café"
        m3_sync._git(self.root, "clone", str(bare), str(ws_b))

        # Computer A upgrades to v2 and pushes while B is offline
        prev = m2_migrator.preview_migration(ws_a, st_a)
        self.assertEqual(prev["status"], "ok")
        app = m2_migrator.apply_migration(ws_a, st_a, prev["preview_id"])
        self.assertEqual(app["status"], "ok")
        m3_sync._git(ws_a, "add", "-A")
        m3_sync._git(ws_a, "commit", "-m", "Upgrade to format v2")
        s_a = m3_sync.sync_workspace_with_remote(
            ws_a, branch="main", visibility_resolver=lambda _: "private", client_format=2
        )
        self.assertEqual(s_a["status"], "pushed")

        # Computer B (still v1) reconnects -> safe read only, incompatible writes blocked!
        s_b = m3_sync.sync_workspace_with_remote(
            ws_b, branch="main", visibility_resolver=lambda _: "private", client_format=1
        )
        self.assertEqual(s_b["status"], "readonly_newer_format")
        self.assertFalse(s_b["pushed"])

        # Unknown device (client_format=None) is never assumed compatible
        chk_unk = m2_migrator.check_client_write_allowed(ws_a, client_format=None)
        self.assertFalse(chk_unk["allowed"])
        self.assertEqual(chk_unk["mode"], "unknown_client_readonly")

        s_unk = m3_sync.sync_workspace_with_remote(
            ws_b, branch="main", visibility_resolver=lambda _: "private", client_format=None
        )
        self.assertEqual(s_unk["status"], "readonly_unknown_client")
        self.assertFalse(s_unk["pushed"])

    def test_02_private_to_public_multi_push_cloud_sync_and_inconclusive_fallback(self) -> None:
        bare = self.root / "remotes" / "priv.git"
        bare.parent.mkdir(parents=True)
        m3_sync._git(bare.parent, "init", "--bare", "-b", "main", str(bare))

        # Case (a) & (b): private -> public flip and multiple push URLs
        ws_a = self.root / "ws-normal"
        st_a = self.root / "st-normal"
        ws_a.mkdir()
        m3_sync._git(ws_a, "init", "-b", "main")
        m3_sync._git(ws_a, "remote", "add", "origin", str(bare))
        svc = AikbM1Service(ws_a, st_a, workspace_id="ws-safety-1")
        p = svc.preview_sample(domain="personal")
        svc.apply_preview(p["preview_id"], {p["items"][0]["revision_key"]: "accept"})
        m3_sync._git(ws_a, "add", "personal", "_history", ".aikb/workspace.json")
        m3_sync._git(ws_a, "commit", "-m", "seed")
        m3_sync._git(ws_a, "push", "-u", "origin", "main")

        # Add local commit, then simulate public flip
        p2 = svc.preview_typed("Never push to public", domain="personal", predicate="privacy.rule")
        svc.apply_preview(p2["preview_id"], {p2["items"][0]["revision_key"]: "accept"})
        m3_sync._git(ws_a, "add", "personal", "_history")
        m3_sync._git(ws_a, "commit", "-m", "local edit")

        pub_res = m3_sync.sync_workspace_with_remote(
            ws_a, branch="main", visibility_resolver=lambda _: "public"
        )
        self.assertEqual(pub_res["status"], "upload_blocked")
        self.assertFalse(pub_res["pushed"])

        # Add second push destination -> blocked even when resolver says private
        bare2 = self.root / "remotes" / "extra.git"
        m3_sync._git(bare2.parent, "init", "--bare", "-b", "main", str(bare2))
        m3_sync._git(ws_a, "remote", "set-url", "--add", "--push", "origin", str(bare))
        m3_sync._git(ws_a, "remote", "set-url", "--add", "--push", "origin", str(bare2))
        multi_res = m3_sync.sync_workspace_with_remote(
            ws_a, branch="main", visibility_resolver=lambda _: "private"
        )
        self.assertEqual(multi_res["status"], "upload_blocked")
        self.assertIn("multiple_push_destinations_require_manual_review", multi_res["safety"]["reasons"])

        # Case (c): workspace placed inside cloud-sync folder (`Dropbox/AIKB — Café`)
        ws_drop = self.root / "Dropbox" / "AIKB — Café"
        ws_drop.mkdir(parents=True)
        m3_sync._git(ws_drop, "init", "-b", "main")
        m3_sync._git(ws_drop, "remote", "add", "origin", str(bare))
        risk_drop = m2_migrator.assess_cloud_sync_risk(ws_drop)
        self.assertTrue(risk_drop["detected"])
        self.assertTrue(risk_drop["suspend_auto_publish"])
        drop_safety = m3_sync.evaluate_push_safety(
            ws_drop, visibility_resolver=lambda _: "private"
        )
        self.assertFalse(drop_safety["allowed"])
        self.assertTrue(any("cloud_sync_folder_detected:dropbox" in r for r in drop_safety["reasons"]))

        # Case (d): inconclusive cloud-sync detection fallback suspends publishing
        risk_inc = m2_migrator.assess_cloud_sync_risk(ws_a, probe_inconclusive=True)
        self.assertTrue(risk_inc["inconclusive"])
        self.assertTrue(risk_inc["suspend_auto_publish"])
        inc_safety = m3_sync.evaluate_push_safety(
            ws_a, visibility_resolver=lambda _: "private", cloud_sync_inconclusive=True
        )
        self.assertFalse(inc_safety["allowed"])
        self.assertIn("cloud_sync_detection_inconclusive", inc_safety["reasons"])

    def test_03_spaces_unicode_locked_file_and_out_of_disk_during_backup(self) -> None:
        ws = self.root / "Morgan Lee" / "AIKB — Café Ångström" / "workspace"
        st = self.root / "Morgan Lee" / "AIKB — Café Ångström" / "staging"
        svc = AikbM1Service(ws, st, workspace_id="ws-unicode-trial")
        p = svc.preview_typed("Use Ångström & metric units in café notes.", domain="personal", predicate="units.pref")
        svc.apply_preview(p["preview_id"], {p["items"][0]["revision_key"]: "accept"})

        # Out-of-disk simulated ENOSPC -> blocked cleanly, ZERO partial archive written
        arc_nospace = self.root / "backups" / "nospace.tar.gz"
        res_ns = m3_sync.export_portable_backup(ws, arc_nospace, simulated_free_bytes=512)
        self.assertEqual(res_ns["status"], "blocked")
        self.assertEqual(res_ns["error_code"], "insufficient_disk_space")
        self.assertFalse(arc_nospace.exists())

        # Locked/unreadable Markdown file (skip only if running as root)
        mem_fp = ws / "personal" / "memories.md"
        if os.name == "nt" or os.geteuid() != 0:
            fd = None
            if os.name == "nt":  # chmod can't make a file unreadable there; a byte-range lock can
                import msvcrt

                fd = os.open(mem_fp, os.O_RDWR)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                mem_fp.chmod(0o000)
            try:
                with self.assertRaises(PermissionError):
                    mem_fp.read_bytes()
                arc_lock = self.root / "backups" / "locked.tar.gz"
                res_lk = m3_sync.export_portable_backup(ws, arc_lock)
                self.assertEqual(res_lk["status"], "error")
                self.assertEqual(res_lk["error_code"], "locked_or_unreadable_file")
                self.assertFalse(arc_lock.exists())
            finally:
                if fd is None:
                    mem_fp.chmod(0o644)
                else:
                    os.lseek(fd, 0, os.SEEK_SET)
                    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    os.close(fd)

        # Normal backup + restore preserves spaces/Unicode content intact
        arc_ok = self.root / "backups" / "ok-café.tar.gz"
        res_ok = m3_sync.export_portable_backup(ws, arc_ok)
        self.assertEqual(res_ok["status"], "ok")
        dest_ws = self.root / "Restored — Café" / "ws"
        dest_st = self.root / "Restored — Café" / "st"
        rest = m3_sync.restore_portable_backup(arc_ok, dest_ws, dest_st)
        self.assertEqual(rest["status"], "ok")
        self.assertIn("Ångström", (dest_ws / "personal" / "memories.md").read_text(encoding="utf-8"))

    def test_04_pause_disconnect_undo_and_restore_promises_vs_reality(self) -> None:
        ws = self.root / "ws-promises"
        st = self.root / "st-promises"
        svc = AikbM1Service(ws, st, workspace_id="ws-promises-1")
        svc.set_assistant_access("claude-code", mode="read-write", domains=["personal"])

        p = svc.preview_sample(domain="personal")
        app = svc.apply_preview(p["preview_id"], {p["items"][0]["revision_key"]: "accept"})
        receipt_id = app["receipt_id"]

        # Create earlier portable backup snapshot (proves retained backup copy is independent)
        earlier_arc = self.root / "earlier-backup.tar.gz"
        self.assertEqual(m3_sync.export_portable_backup(ws, earlier_arc)["status"], "ok")

        adapter = AikbM1McpAdapter(ws, st, "claude-code")

        # 1. Pause capture blocks new assistant staging, keeps reading existing memories working
        svc.set_capture_paused(True)
        rem_txt, rem_err = adapter.aikb_remember("Should be blocked while paused", domain="personal")
        self.assertTrue(rem_err)
        self.assertIn("paused", rem_txt.lower())
        rd_txt, rd_err = adapter.aikb_search("metric")
        self.assertFalse(rd_err)
        self.assertIn("metric measurements", rd_txt)

        # 2. Disconnect immediately revokes retrieval & writes, keeps Markdown on disk
        svc.set_capture_paused(False)
        svc.disconnect_assistant("claude-code")
        rd2_txt, rd2_err = adapter.aikb_search("metric")
        self.assertTrue(rd2_err)
        self.assertIn("Refused:", rd2_txt)
        self.assertTrue((ws / "personal" / "memories.md").is_file())

        # 3. Undo removes uncorroborated memory from Markdown & retrieval, retains undo receipt
        undo = svc.undo_receipt(receipt_id)
        self.assertEqual(undo["status"], "ok")
        self.assertNotIn("metric measurements", (ws / "personal" / "memories.md").read_text(encoding="utf-8"))
        self.assertTrue((ws / undo["undo_receipt_file"]).is_file())

        # 4. Earlier retained backup still restores the earlier memory (with grants reset to DENY ALL)
        rest_ws = self.root / "restored-earlier-ws"
        rest_st = self.root / "restored-earlier-st"
        rest = m3_sync.restore_portable_backup(earlier_arc, rest_ws, rest_st)
        self.assertEqual(rest["status"], "ok")
        self.assertEqual(rest["active_claim_count"], 1)
        self.assertTrue(rest["reauth_required"])

    def test_05_reinstall_after_uninstall_adopts_existing_unicode_workspace_safely(self) -> None:
        app_dir = self.root / "Programs" / "AIKB"
        data_dir = self.root / "Morgan Lee" / "AIKB — Café Ångström" / "data"
        st_dir = self.root / "Morgan Lee" / "AIKB — Café Ångström" / "staging"
        state_dir = self.root / "Morgan Lee" / "AIKB — Café Ångström" / "state"

        # Seed installed app + real user workspace with Unicode/spaces
        app_dir.mkdir(parents=True)
        (app_dir / "AIKB-Setup").write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        svc = AikbM1Service(data_dir, st_dir, workspace_id="ws-reinstall-unicode")
        p = svc.preview_typed("Survive uninstall & reinstall (café)", domain="personal", predicate="keep.me")
        svc.apply_preview(p["preview_id"], {p["items"][0]["revision_key"]: "accept"})
        before_md = (data_dir / "personal" / "memories.md").read_bytes()
        before_meta = (data_dir / ".aikb" / "workspace.json").read_bytes()

        # Simulate uninstall: remove ONLY app directory, never data directory
        shutil.rmtree(app_dir)
        self.assertFalse(app_dir.exists())
        self.assertEqual((data_dir / "personal" / "memories.md").read_bytes(), before_md)
        self.assertEqual((data_dir / ".aikb" / "workspace.json").read_bytes(), before_meta)

        # Simulate reinstall: inspect locates existing workspace & preserves identity (never blank duplicate)
        ins = m2_migrator.inspect_workspace(data_dir, state_dir)
        self.assertNotEqual(ins.get("route"), "fresh")
        svc_re = AikbM1Service(data_dir, st_dir)
        self.assertEqual(svc_re.workspace_id, "ws-reinstall-unicode")
        self.assertEqual(len(svc_re.replay_history()["active_claims"]), 1)


if __name__ == "__main__":
    unittest.main()
