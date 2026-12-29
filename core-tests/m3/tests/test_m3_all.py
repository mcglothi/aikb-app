"""Milestone 3 verification suite covering all 6 M3 checks:
portable, github, remote, reauth, reject, duplicates.
"""

from __future__ import annotations

import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
M1_ROOT = ROOT.parent / "m1"
for p in (ROOT, M1_ROOT):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from src.service import AikbM1Service  # noqa: E402
from m3_sync.sync_and_restore import (  # noqa: E402
    _git,
    evaluate_push_safety,
    export_portable_backup,
    restore_portable_backup,
    sync_workspace_with_remote,
    verify_provider_adapter,
)


class TestM3PortableRestoreReauthAndRejection(unittest.TestCase):
    def test_portable_backup_restore_enforces_reauth_and_keeps_rejections_suppressed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m3-port-") as td:
            base = Path(td)
            ws1, st1 = base / "mac-ws", base / "mac-staging"
            svc1 = AikbM1Service(ws1, st1, workspace_id="ws-cross-os-7")

            # Computer 1: approve preference, correct it, reject a second preference, grant claude-code RW
            svc1.set_assistant_access("claude-code", mode="read-write", domains=["personal"])
            p1 = svc1.preview_paste(
                "- Units: Use metric measurements in recipes.\n- Unwanted: Prefer imperial cups always",
                domain="personal",
                connection="paste-mac",
            )
            it_keep, it_rej = p1["items"][0], p1["items"][1]
            r1 = svc1.apply_preview(
                p1["preview_id"],
                {it_keep["revision_key"]: "accept", it_rej["revision_key"]: "reject"},
            )
            self.assertEqual(r1["status"], "ok")
            cid = r1["accepted_claims"][0]["claim_id"]
            svc1.correct_memory(cid, "Use metric measurements (grams and Celsius) in recipes.")

            # Export portable backup (must exclude .aikb/grants.json!)
            arc = base / "aikb-portable.tar.gz"
            exp = export_portable_backup(ws1, arc)
            self.assertEqual(exp["status"], "ok")
            self.assertTrue(exp["grants_excluded"])

            # Computer 2: restore into clean folder (zero DB copied)
            ws2, st2 = base / "linux-ws", base / "linux-staging"
            rest = restore_portable_backup(arc, ws2, st2)
            self.assertEqual(rest["status"], "ok")
            self.assertEqual(rest["workspace_id"], "ws-cross-os-7")
            self.assertEqual(rest["active_claim_count"], 1)
            self.assertEqual(rest["rejected_revision_count"], 1)
            self.assertTrue(rest["reauth_required"])  # All assistants default DENY!

            # Refuses to overwrite occupied destination (prevents duplicate/clobbered workspace)
            dup = restore_portable_backup(arc, ws2, st2)
            self.assertEqual(dup["error_code"], "destination_occupied")

            # Verify claude-code is DENIED on Computer 2 until explicitly reauthorized locally
            svc2 = AikbM1Service(ws2, st2)
            self.assertEqual(svc2.assistant_retrieve("claude-code", "grams")["status"], "denied")

            # Reauthorize claude-code locally -> retrieves exact corrected preference!
            svc2.set_assistant_access("claude-code", mode="read-only", domains=["personal"])
            ret = svc2.assistant_retrieve("claude-code", "grams")
            self.assertEqual(ret["status"], "ok")
            self.assertEqual(ret["matches"][0]["value"], "Use metric measurements (grams and Celsius) in recipes.")
            self.assertTrue(ret["matches"][0]["user_corrected"])

            # Re-importing the exact rejected paste on Computer 2 keeps it suppressed!
            p2 = svc2.preview_paste(
                "- Units: Use metric measurements in recipes.\n- Unwanted: Prefer imperial cups always",
                domain="personal",
                connection="paste-mac",
            )
            self.assertEqual(p2["items"][1]["reconcile_status"], "suppressed")
            svc2.cancel_preview(p2["preview_id"])

            # Statement-scoped rejection stays suppressed on Computer 2 even when alone, reordered, or mixed!
            for txt in (
                "- Unwanted: Prefer imperial cups always",
                "- Editor: vim\n- Unwanted: Prefer imperial cups always",
                "- Prefer imperial cups always",
            ):
                p_var = svc2.preview_paste(txt, domain="personal", connection="paste-linux")
                statuses = {it["value"]: it["reconcile_status"] for it in p_var["items"]}
                self.assertEqual(statuses["Prefer imperial cups always"], "suppressed", txt)
                svc2.cancel_preview(p_var["preview_id"])


class TestM3ProviderAdaptersAndPushSafety(unittest.TestCase):
    def test_independent_provider_adapters_github_forgejo_gitlab_gitea_custom(self) -> None:
        gh = verify_provider_adapter("github", "https://github.com/morgan/aikb-private.git")
        self.assertTrue(gh["valid"])
        self.assertEqual(gh["parsed"]["repo_path"], "morgan/aikb-private")

        fj = verify_provider_adapter("forgejo", "https://git.home.arpa:8443/subpath/morgan/knowledge.git")
        self.assertTrue(fj["valid"])
        self.assertEqual(fj["parsed"]["port"], 8443)
        self.assertEqual(fj["parsed"]["base_path"], "/subpath")
        self.assertEqual(fj["parsed"]["repo_path"], "morgan/knowledge")

        gl = verify_provider_adapter("gitlab", "git@gitlab.example.invalid:org/platform/subteam/aikb.git")
        self.assertTrue(gl["valid"])
        self.assertEqual(gl["parsed"]["transport"], "ssh")
        self.assertEqual(gl["parsed"]["nested_group_depth"], 3)

        gt = verify_provider_adapter("gitea", "https://gitea.example.invalid:3000/morgan/kb.git")
        self.assertTrue(gt["valid"])
        self.assertEqual(gt["parsed"]["port"], 3000)

        cu = verify_provider_adapter("custom-git", "ssh://git@git.example.invalid:2222/srv/kb.git")
        self.assertTrue(cu["valid"])
        self.assertEqual(cu["parsed"]["port"], 2222)

    def test_push_safety_blocks_public_flip_unknown_template_and_multi_push(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m3-safe-") as td:
            repo = Path(td) / "repo"
            repo.mkdir()
            _git(repo, "init", "-b", "main")
            _git(repo, "remote", "add", "origin", "https://forgejo.example.invalid/morgan/kb.git")

            # Private -> allowed
            self.assertTrue(evaluate_push_safety(repo, visibility_resolver=lambda _: "private")["allowed"])
            # Switched from private -> public -> blocked!
            s_pub = evaluate_push_safety(repo, visibility_resolver=lambda _: "public")
            self.assertFalse(s_pub["allowed"])
            # Unknown visibility -> blocked!
            s_unk = evaluate_push_safety(repo, visibility_resolver=lambda _: "unknown")
            self.assertFalse(s_unk["allowed"])

            # Second push destination added -> blocked!
            _git(repo, "remote", "set-url", "--add", "--push", "origin", "https://forgejo.example.invalid/morgan/kb.git")
            _git(repo, "remote", "set-url", "--add", "--push", "origin", "https://github.com/aikb/ai-knowledge-base-template.git")
            s_multi = evaluate_push_safety(repo, visibility_resolver=lambda _: "private")
            self.assertFalse(s_multi["allowed"])
            self.assertTrue(any("multiple_push" in r for r in s_multi["reasons"]))
            self.assertTrue(any("blocked_public_template" in r for r in s_multi["reasons"]))


class TestM3OfflineReconnectAndNonDestructiveConflicts(unittest.TestCase):
    def test_two_computers_offline_conflict_preserves_both_versions_with_zero_merge_markers_or_overwrite(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m3-sync-") as td:
            base = Path(td)
            bare = base / "forgejo-remote.git"
            bare.mkdir()
            _git(bare, "init", "--bare")

            # Computer A initializes on custom branch 'kb-main' (not assuming 'main'!)
            ws_a, st_a = base / "comp-a", base / "st-a"
            ws_a.mkdir()
            _git(ws_a, "init", "-b", "kb-main")
            _git(ws_a, "remote", "add", "origin", str(bare))
            svc_a = AikbM1Service(ws_a, st_a, workspace_id="ws-shared-99")
            p0 = svc_a.preview_sample(domain="personal")
            r0 = svc_a.apply_preview(p0["preview_id"], {p0["items"][0]["revision_key"]: "accept"})
            _git(ws_a, "add", "personal", "_history", ".aikb/workspace.json")
            _git(ws_a, "commit", "-m", "Initial memory on Computer A")
            _git(ws_a, "push", "-u", "origin", "kb-main")

            # Computer B clones from shared Git transport
            ws_b, st_b = base / "comp-b", base / "st-b"
            _git(base, "clone", "-b", "kb-main", str(bare), str(ws_b))
            svc_b = AikbM1Service(ws_b, st_b)
            self.assertEqual(svc_b.workspace_id, "ws-shared-99")

            # Both computers go OFFLINE and edit the SAME preference differently!
            cid = r0["accepted_claims"][0]["claim_id"]
            svc_a.correct_memory(cid, "Use metric (grams/Celsius) — Computer A edit")
            _git(ws_a, "add", "personal", "_history")
            _git(ws_a, "commit", "-m", "Computer A offline correction")

            svc_b.correct_memory(cid, "Use metric (milliliters/grams) — Computer B edit")
            _git(ws_b, "add", "personal", "_history")
            _git(ws_b, "commit", "-m", "Computer B offline correction")

            # Computer A reconnects first and pushes cleanly (private visibility verified)
            s_a = sync_workspace_with_remote(ws_a, branch="kb-main", visibility_resolver=lambda _: "private")
            self.assertEqual(s_a["status"], "pushed")
            self.assertTrue(s_a["pushed"])
            remote_head_after_a = _git(bare, "rev-parse", "refs/heads/kb-main").stdout.strip()

            # Computer B reconnects -> detects diverged conflict!
            s_b = sync_workspace_with_remote(ws_b, branch="kb-main", visibility_resolver=lambda _: "private")
            self.assertEqual(s_b["status"], "conflict_preserved")
            self.assertFalse(s_b["pushed"])
            self.assertIn("personal/memories.md", s_b["overlapping_files"])

            # Remote was NOT overwritten!
            self.assertEqual(_git(bare, "rev-parse", "refs/heads/kb-main").stdout.strip(), remote_head_after_a)

            # Local Markdown on Computer B has ZERO raw Git conflict markers!
            local_md = (ws_b / "personal" / "memories.md").read_text(encoding="utf-8")
            self.assertNotIn("<<<<<<<", local_md)
            self.assertIn("Computer B edit", local_md)

            # Remote version was preserved cleanly for review!
            remote_copy = (Path(s_b["conflict_dir"]) / "personal" / "memories.md").read_text(encoding="utf-8")
            self.assertIn("Computer A edit", remote_copy)

            # Portable receipt from Computer A was merged into Computer B's _history/imports/decisions/!
            self.assertGreaterEqual(len(s_b["imported_remote_receipts"]), 1)

            # If Computer A flips remote to PUBLIC, subsequent push is BLOCKED!
            svc_a.preview_typed("Another note", domain="personal", predicate="extra.note")
            p_extra = svc_a.preview_typed("Another note", domain="personal", predicate="extra.note")
            svc_a.apply_preview(p_extra["preview_id"], {p_extra["items"][0]["revision_key"]: "accept"})
            _git(ws_a, "add", "personal", "_history")
            _git(ws_a, "commit", "-m", "New local edit before public flip")
            s_blocked = sync_workspace_with_remote(ws_a, branch="kb-main", visibility_resolver=lambda _: "public")
            self.assertEqual(s_blocked["status"], "upload_blocked")
            self.assertFalse(s_blocked["pushed"])

    def test_restore_blocks_hostile_tarballs_and_smuggled_grants(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m3-tarslip-") as td:
            root = Path(td)
            cases = [
                ("dotdot", "../pwn.txt", "evil", "file", "unsafe_archive_member"),
                ("abs", "/tmp/aikb-m3-evil.txt", "evil", "file", "unsafe_archive_member"),
                ("symlink", "personal/link.md", "/etc/passwd", "symlink", "unsafe_archive_member"),
                ("dot_grants", "./.aikb/grants.json", '{"assistants":{}}', "file", "unsafe_device_grants_in_backup"),
            ]
            for label, name, payload, kind, expected_code in cases:
                arc = root / f"bad-{label}.tar.gz"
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
                dest_ws = root / f"dest-{label}"
                dest_st = root / f"stage-{label}"
                res = restore_portable_backup(arc, dest_ws, dest_st)
                self.assertEqual(res["status"], "error", f"M3 failed to block {label}: {res}")
                self.assertEqual(res["error_code"], expected_code)
                self.assertFalse((root / "pwn.txt").exists())


if __name__ == "__main__":
    unittest.main()
