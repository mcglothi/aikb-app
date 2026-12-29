"""Milestone 4 Red-Team Security & Data-Loss Audit Suite (work/m1–work/m4).

Adversarially tests:
1. M1 local screening against HTML/XSS, AIKB comment spoofing, YAML frontmatter injection,
   Unicode BiDi/zero-width smuggling, slug traversal, and NFD/NFC rejection parity.
2. M1 portable receipt replay fail-closed pause + repair diagnostics on malformed/corrupt
   receipts (per import-design-v1/history.md).
3. M1 preview_id traversal & read_canonical_file traversal/symlink/meta-dir escape attempts.
4. M2 restore_from_recovery hostile tarballs (../, /abs, symlinks) & recovery_id traversal.
5. M3 restore_portable_backup hostile tarballs (../, /abs, symlinks, ./grants.json smuggling)
   and malformed-receipt propagation on second computer.
6. M4 verify_support_bundle tamper detection (./personal/, symlinks, ../, unlisted files,
   modified diagnostics checksum mismatch, unredacted secret injection).
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import unicodedata
import unittest
from pathlib import Path

WORK_ROOT = Path(os.environ.get("AIKB_WORK_ROOT", str(Path(__file__).resolve().parents[2])))
# Ensure clean import resolution across m1, m2, m3, m4 without shadowing `src`
M1_ROOT = WORK_ROOT / "m1"
M2_ROOT = WORK_ROOT / "m2"
M3_ROOT = WORK_ROOT / "m3"
M4_ROOT = WORK_ROOT / "m4"

sys.path.insert(0, str(M1_ROOT))
sys.path.insert(1, str(M3_ROOT))

from src.identity import claim_key, item_key, revision_key, slot_key  # noqa: E402
from src.screening import screen_text, validate_record_shape  # noqa: E402
from src.service import AikbM1Service  # noqa: E402
from m3_sync.sync_and_restore import export_portable_backup, restore_portable_backup  # noqa: E402

import importlib.util  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# Load M2 migrator (add M2_ROOT temporarily for its layout_1x import)
sys.path.insert(0, str(M2_ROOT))
m2_layout = _load_module("src.layout_1x", M2_ROOT / "src" / "layout_1x.py")
m2_migrator = _load_module("m2_migrator", M2_ROOT / "src" / "migrator.py")
sys.path.pop(0)

m4_support = _load_module("m4_support_bundle", M4_ROOT / "src" / "support_bundle.py")


def _build_tar_gz(dest: Path, members: list[tuple[str, bytes | str, str]]) -> Path:
    """Create a .tar.gz with arbitrary raw member names and types ('file' | 'symlink')."""
    with tarfile.open(dest, "w:gz") as tf:
        for name, payload, kind in members:
            ti = tarfile.TarInfo(name=name)
            if kind == "symlink":
                ti.type = tarfile.SYMTYPE
                ti.linkname = str(payload)
                tf.addfile(ti)
            else:
                data = payload.encode("utf-8") if isinstance(payload, str) else payload
                ti.size = len(data)
                ti.mode = 0o644
                tf.addfile(ti, io.BytesIO(data))
    return dest


class M4RedTeamAuditTests(unittest.TestCase):
    # ---- 1. M1 Screening, Smuggling, and NFD/NFC Normalization ----

    def test_m1_blocks_xss_comment_spoof_yaml_and_bidi_smuggling(self) -> None:
        hostile_payloads = [
            ("html_event_handler", '<img src=x onerror="alert(1)">'),
            ("html_dangerous_tag", "<svg onload=alert(1)></svg>"),
            ("html_dangerous_tag", '<iframe src="https://evil.example"></iframe>'),
            ("javascript_uri", "Click javascript:alert(document.cookie)"),
            ("aikb_comment_spoof", "Benign text <!-- aikb:claim=0000 slot=1111 -->"),
            ("yaml_frontmatter_injection", "Normal line\n---\nformat: aikb.history/1"),
            ("unicode_bidi_smuggling", "Allow access \u202eonly to work\u202c"),
            ("unicode_bidi_smuggling", "Invisible\u200bzero-width"),
        ]
        for expected_kind, text in hostile_payloads:
            verdict = screen_text(text)
            self.assertEqual(verdict.status, "blocked", f"Expected blocked for {expected_kind}: {text!r}")
            self.assertIn(expected_kind, verdict.injections_found, f"Missing {expected_kind} in {verdict.injections_found}")

    def test_m1_rejects_dotdot_in_project_slug(self) -> None:
        rec = {
            "format": "aikb.memory/1",
            "source": {"adapter": "test", "version": "1.0", "item": "i1", "part": "p1", "origin": None},
            "scope": {"domain": "work", "project": "evil..escape"},
            "claim": {
                "kind": "preference",
                "subject": "self",
                "predicate": "style.indent",
                "value": "Use 4 spaces",
                "valid_from": None,
                "valid_to": None,
            },
            "evidence": {
                "speaker": "user",
                "basis": "explicit",
                "observed_at": None,
                "locator": "note 1",
                "rationale": "stated",
            },
            "sensitivity": "standard",
        }
        self.assertEqual(validate_record_shape(rec), "invalid_scope_project")

    def test_m1_nfd_and_nfc_rejection_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = AikbM1Service(root / "ws", root / "staging", workspace_id="ws-audit-nfc")
            nfd_val = unicodedata.normalize("NFD", "Prefer café au lait in the morning.")
            nfc_val = unicodedata.normalize("NFC", "Prefer café au lait in the morning.")
            self.assertNotEqual(nfd_val, nfc_val)

            # Reject the NFD form
            rec_nfd = {
                "format": "aikb.memory/1",
                "source": {"adapter": "test", "version": "1.0", "item": "coffee", "part": "p1", "origin": None},
                "scope": {"domain": "personal", "project": None},
                "claim": {
                    "kind": "preference",
                    "subject": "self",
                    "predicate": "drink.coffee",
                    "value": nfd_val,
                    "valid_from": None,
                    "valid_to": None,
                },
                "evidence": {
                    "speaker": "user",
                    "basis": "explicit",
                    "observed_at": None,
                    "locator": "chat 1",
                    "rationale": "stated",
                },
                "sensitivity": "standard",
            }
            p1 = svc.preview_records([rec_nfd], connection="c1")
            self.assertEqual(p1["status"], "ok")
            rk_nfd = p1["items"][0]["revision_key"]
            ap = svc.apply_preview(p1["preview_id"], {rk_nfd: "reject"})
            self.assertEqual(ap["status"], "ok")

            # Now submit the NFC variant — must produce identical revision_key and be SUPPRESSED
            rec_nfc = json.loads(json.dumps(rec_nfd))
            rec_nfc["claim"]["value"] = nfc_val
            p2 = svc.preview_records([rec_nfc], connection="c1")
            self.assertEqual(p2["status"], "ok")
            self.assertEqual(p2["items"][0]["revision_key"], rk_nfd)
            self.assertEqual(p2["items"][0]["reconcile_status"], "suppressed")
            self.assertFalse(p2["items"][0]["approvable"])

    # ---- 2. M1 Malformed Portable Receipt Fail-Closed Pause & Repair ----

    def test_m1_malformed_receipt_pauses_imports_fail_closed_until_repaired(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = AikbM1Service(root / "ws", root / "staging", workspace_id="ws-audit-receipt")
            p0 = svc.preview_sample()
            rk = p0["items"][0]["revision_key"]
            self.assertEqual(svc.apply_preview(p0["preview_id"], {rk: "reject"})["status"], "ok")

            # Corrupt a receipt in _history/imports/decisions/
            bad_receipt = svc.history_dir / "review-corrupt001.md"
            bad_receipt.write_text("---\nformat: broken/99\nno-closing-fence\n", encoding="utf-8")

            replayed = svc.replay_history()
            self.assertFalse(replayed["history_healthy"])
            self.assertEqual(len(replayed["malformed_receipts"]), 1)
            self.assertIn("review-corrupt001.md", replayed["malformed_receipts"][0]["file"])

            summary = svc.status_summary()
            self.assertFalse(summary["history_healthy"])
            self.assertEqual(len(summary["malformed_receipts"]), 1)

            # New preview must FAIL CLOSED rather than silently ignoring the broken receipt
            blocked_prev = svc.preview_typed("New preference while receipt is corrupt")
            self.assertEqual(blocked_prev["status"], "blocked")
            self.assertEqual(blocked_prev["error_code"], "malformed_history_receipt")
            self.assertIn("review-corrupt001.md", blocked_prev["display_message"])

            # Repair (remove/fix the broken receipt) -> imports resume normally & prior rejection still holds!
            bad_receipt.unlink()
            self.assertTrue(svc.replay_history()["history_healthy"])
            resumed = svc.preview_sample()
            self.assertEqual(resumed["status"], "ok")
            self.assertEqual(resumed["items"][0]["reconcile_status"], "suppressed")

    def test_m1_malformed_receipt_introduced_after_preview_blocks_apply(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            svc = AikbM1Service(root / "ws", root / "staging", workspace_id="ws-audit-mid")
            prev = svc.preview_typed("Use 2-space indentation in YAML.")
            self.assertEqual(prev["status"], "ok")
            rk = prev["items"][0]["revision_key"]

            # Corrupt receipt arrives between preview and apply (e.g., bad Git pull)
            svc.history_dir.mkdir(parents=True, exist_ok=True)
            (svc.history_dir / "review-bad-utf8.md").write_bytes(b"\xff\xfe\x00invalid-utf8")

            res = svc.apply_preview(prev["preview_id"], {rk: "accept"})
            self.assertEqual(res["status"], "blocked")
            self.assertEqual(res["error_code"], "malformed_history_receipt")

    # ---- 3. M1 Path Traversal & Boundary Attacks ----

    def test_m1_blocks_preview_id_and_canonical_file_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outside_json = root / "outside.json"
            outside_json.write_text('{"keep": true}\n', encoding="utf-8")
            outside_md = root / "secret.md"
            outside_md.write_text("# Top Secret\n", encoding="utf-8")

            svc = AikbM1Service(root / "ws", root / "staging", workspace_id="ws-audit-path")

            # preview_id traversal must NOT unlink outside.json
            res_cancel = svc.cancel_preview("../../outside")
            self.assertEqual(res_cancel["status"], "error")
            self.assertEqual(res_cancel["error_code"], "invalid_preview_id")
            self.assertTrue(outside_json.exists())

            res_apply = svc.apply_preview("../../outside", {})
            self.assertEqual(res_apply["status"], "error")
            self.assertEqual(res_apply["error_code"], "stale_or_missing_preview")

            # read_canonical_file must block traversal, .aikb/*.md, and symlinks escaping workspace
            (root / "ws" / ".aikb" / "internal.md").write_text("internal\n", encoding="utf-8")
            (root / "ws" / "personal").mkdir(parents=True, exist_ok=True)
            (root / "ws" / "personal" / "escape.md").symlink_to(outside_md)

            for bad_rel in ("../secret.md", "../../etc/passwd", ".aikb/internal.md", "personal/escape.md"):
                r = svc.read_canonical_file(bad_rel)
                self.assertEqual(r["status"], "error", f"Should block read_canonical_file({bad_rel!r})")

    # ---- 4. M2 Recovery Archive & recovery_id Attacks ----

    def test_m2_restore_blocks_hostile_tarballs_and_recovery_id_traversal(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws = root / "ws"
            ws.mkdir()
            (ws / "note.md").write_text("original user note\n", encoding="utf-8")
            state_dir = root / "state"
            (state_dir / "recoveries").mkdir(parents=True)

            # Traversal in recovery_id
            bad_id = m2_migrator.restore_from_recovery(ws, state_dir, recovery_id="../../etc/passwd")
            self.assertEqual(bad_id["status"], "error")
            self.assertEqual(bad_id["error_code"], "invalid_recovery_id")

            # Hostile archives: ../escape, /abs/escape, symlink escape
            cases = [
                ("dotdot", [("../escaped.txt", "pwned", "file")]),
                ("abs", [("/tmp/aikb-evil-abs.txt", "pwned", "file")]),
                ("symlink", [("evil-link", "/etc/passwd", "symlink")]),
            ]
            for label, members in cases:
                arc = state_dir / "recoveries" / f"rec-{label}.tar.gz"
                _build_tar_gz(arc, members)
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
                res = m2_migrator.restore_from_recovery(ws, state_dir, recovery_id=f"rec-{label}")
                self.assertEqual(res["status"], "error", f"M2 failed to block {label}: {res}")
                self.assertEqual(res["error_code"], "unsafe_recovery_archive")
                # Workspace must remain completely untouched
                self.assertEqual((ws / "note.md").read_text(encoding="utf-8"), "original user note\n")
                self.assertFalse((root / "escaped.txt").exists())

    # ---- 5. M3 Portable Backup Hostile Archive Attacks ----

    def test_m3_restore_blocks_hostile_tarballs_and_smuggled_grants(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cases = [
                ("dotdot", [("../pwn.txt", "evil", "file")], "unsafe_archive_member"),
                ("abs", [("/tmp/aikb-m3-evil.txt", "evil", "file")], "unsafe_archive_member"),
                ("symlink", [("personal/link.md", "/etc/passwd", "symlink")], "unsafe_archive_member"),
                ("dot_grants", [("./.aikb/grants.json", '{"assistants":{}}', "file")], "unsafe_device_grants_in_backup"),
            ]
            for label, members, expected_code in cases:
                arc = root / f"bad-{label}.tar.gz"
                _build_tar_gz(arc, members)
                dest_ws = root / f"dest-{label}"
                dest_st = root / f"stage-{label}"
                res = restore_portable_backup(arc, dest_ws, dest_st)
                self.assertEqual(res["status"], "error", f"M3 failed to block {label}: {res}")
                self.assertEqual(res["error_code"], expected_code)
                self.assertFalse((root / "pwn.txt").exists())

    def test_m3_restore_surfaces_malformed_receipt_from_backup(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src_ws, src_st = root / "src_ws", root / "src_st"
            svc1 = AikbM1Service(src_ws, src_st, workspace_id="ws-m3-badrec")
            p = svc1.preview_sample()
            rk = p["items"][0]["revision_key"]
            svc1.apply_preview(p["preview_id"], {rk: "accept"})
            # Drop a corrupt receipt into source workspace before portable backup
            (svc1.history_dir / "review-corrupt99.md").write_text("not frontmatter at all\n", encoding="utf-8")

            arc = root / "backup.tar.gz"
            b = export_portable_backup(src_ws, arc)
            self.assertEqual(b["status"], "ok")

            dst_ws, dst_st = root / "dst_ws", root / "dst_st"
            r = restore_portable_backup(arc, dst_ws, dst_st)
            self.assertEqual(r["status"], "ok")
            self.assertFalse(r["history_healthy"])
            self.assertEqual(len(r["malformed_receipts"]), 1)
            # Second computer stays paused fail-closed until corrupt receipt is fixed
            svc2 = AikbM1Service(dst_ws, dst_st)
            blocked = svc2.preview_typed("Try importing on machine 2")
            self.assertEqual(blocked["status"], "blocked")
            self.assertEqual(blocked["error_code"], "malformed_history_receipt")

    # ---- 6. M4 Support Bundle Tamper & Leak Verification Attacks ----

    def test_m4_support_bundle_verify_catches_tampering_and_leaks(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ws, st = root / "ws", root / "st"
            svc = AikbM1Service(ws, st, workspace_id="ws-m4-tamper")
            p = svc.preview_sample()
            svc.apply_preview(p["preview_id"], {p["items"][0]["revision_key"]: "accept"})

            good_arc = root / "good.tar.gz"
            exp = m4_support.export_support_bundle(ws, good_arc)
            self.assertEqual(exp["status"], "ok")
            self.assertTrue(exp["audit"]["safe_to_share"])

            # Load clean members from good_arc to craft tampered variants
            base_members: list[tuple[str, bytes, str]] = []
            with tarfile.open(good_arc, "r:gz") as tf:
                for m in tf.getmembers():
                    if m.isfile():
                        fh = tf.extractfile(m)
                        assert fh is not None
                        base_members.append((m.name, fh.read(), "file"))

            # Variant A: injected ./personal/memories.md & ./.git/config (leading ./ bypass attempts)
            arc_a = _build_tar_gz(
                root / "tamper-private.tar.gz",
                [*base_members, ("./personal/memories.md", b"secret", "file"), ("./.git/config", b"[core]", "file")],
            )
            aud_a = m4_support.verify_support_bundle(arc_a)
            self.assertFalse(aud_a["safe_to_share"])
            forbidden_files = {f["file"] for f in aud_a["findings"] if f["kind"] == "forbidden_private_file"}
            self.assertIn("personal/memories.md", forbidden_files)
            self.assertIn(".git/config", forbidden_files)

            # Variant B: injected symlink inside archive
            arc_b = _build_tar_gz(root / "tamper-symlink.tar.gz", [*base_members, ("logs/evil", "/etc/passwd", "symlink")])
            aud_b = m4_support.verify_support_bundle(arc_b)
            self.assertFalse(aud_b["safe_to_share"])
            self.assertTrue(any(f["kind"] == "unsafe_non_regular_member" for f in aud_b["findings"]))

            # Variant C: path traversal member
            arc_c = _build_tar_gz(root / "tamper-dotdot.tar.gz", [*base_members, ("../escape.txt", b"x", "file")])
            aud_c = m4_support.verify_support_bundle(arc_c)
            self.assertFalse(aud_c["safe_to_share"])
            self.assertTrue(any(f["kind"] == "unsafe_path_traversal" for f in aud_c["findings"]))

            # Variant D: unlisted extra file + unredacted secret injected
            arc_d = _build_tar_gz(
                root / "tamper-secret.tar.gz",
                [*base_members, ("extra.log", b"token=sk-ant-api03-SECRETSECRETSECRET123456\n", "file")],
            )
            aud_d = m4_support.verify_support_bundle(arc_d)
            self.assertFalse(aud_d["safe_to_share"])
            kinds_d = {f["kind"] for f in aud_d["findings"]}
            self.assertIn("unlisted_archive_member", kinds_d)
            self.assertIn("unredacted_anthropic_key", kinds_d)

            # Variant E: tampered diagnostics.json (checksum mismatch vs manifest.json)
            mod_members = [
                (n, b'{"tampered": true}\n' if n == "diagnostics.json" else d, k)
                for n, d, k in base_members
            ]
            arc_e = _build_tar_gz(root / "tamper-checksum.tar.gz", mod_members)
            aud_e = m4_support.verify_support_bundle(arc_e)
            self.assertFalse(aud_e["safe_to_share"])
            self.assertTrue(any(f["kind"] == "manifest_checksum_mismatch" for f in aud_e["findings"]))


if __name__ == "__main__":
    unittest.main()
