"""Credential regressions for the generated RC bundle, using synthetic data."""
import hashlib
import io
import json
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

from aikb_app.m4 import support_bundle as bundle


class SupportCredentialRedaction(unittest.TestCase):
    def check_bundle(self, raw, canaries, runtime_info=None):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = root / "ws"
            ws.mkdir()
            log = root / "app.log"
            log.write_text(raw, encoding="utf-8")
            preview = bundle.preview_support_bundle(ws, log_files=[log], runtime_info=runtime_info)
            self.assertEqual(preview["status"], "ok")
            json.loads(preview["files"]["diagnostics.json"])
            archive = root / "bundle.tgz"
            exported = bundle.export_support_bundle(ws, archive, log_files=[log], runtime_info=runtime_info)
            self.assertTrue(exported["audit"]["safe_to_share"], exported["audit"])
            with tarfile.open(archive) as tf:
                blobs = {member.name: tf.extractfile(member).read().decode() for member in tf if member.isfile()}
            for canary in canaries:
                self.assertNotIn(canary, json.dumps(preview["files"]))
                self.assertNotIn(canary, json.dumps(blobs))
            self.assertTrue(bundle.verify_support_bundle(archive, must_not_contain=canaries)["safe_to_share"])
            return preview["files"]["logs/01-app.log"]

    def test_long_multiline_label(self):
        output = self.check_bundle("ready\npassword" + "\n" * 22 + ": SYNTHETIC_CANARY", ["SYNTHETIC_CANARY"])
        self.assertIn("ready", output)
        self.assertIn("REDACTED", output)

    def test_tail_never_pulls_older_entries_forward(self):
        output = self.check_bundle("Cookie: SID=OLD_CANARY\npassword: |\n" + "  discarded\n" * 200 + "NEW_CANARY\n", ["OLD_CANARY", "NEW_CANARY", "discarded"])
        self.assertIn("REDACTED", output)

    def test_escaped_multiline_and_structured_values(self):
        raw = 'password = """x \\"""\nCONTINUATION_CANARY\n"""'
        info = {"nested": [{"note": "password" + "\n" * 22 + ": RUNTIME_CANARY"}], "status": "ok"}
        self.check_bundle(raw, ["CONTINUATION_CANARY", "RUNTIME_CANARY"], runtime_info=info)

    def test_deeply_nested_runtime_info(self):
        value = {"note": "password: DEEP_CANARY"}
        for _ in range(700):
            value = [value]
        self.check_bundle(
            "harmless log\n",
            ["DEEP_CANARY"],
            runtime_info={"deep": value},
        )

    def test_truncated_context_is_omitted(self):
        raw = "password: |\n" + "x" * bundle.MAX_LOG_BYTES + "TAIL_CANARY\n"
        output = self.check_bundle(raw, ["TAIL_CANARY"])
        self.assertIn("log_context_unavailable", output)

    def test_clean_original_tail_only(self):
        output = self.check_bundle("OLDER_UNRELATED\n" + "\n".join(f"event {i}" for i in range(200)), ["OLDER_UNRELATED"])
        self.assertTrue(output.startswith("event 0\n"))
        self.assertTrue(output.endswith("event 199\n"))

    def test_archive_audit_rejects_credential_even_with_valid_checksum(self):
        raw = ("password" + "\n" * 22 + ": AUDIT_CANARY").encode()
        name = "logs/01-app.log"
        manifest = json.dumps({"included_files": [{"name": name, "sha256": hashlib.sha256(raw).hexdigest()}]}).encode()
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp) / "forged.tgz"
            with tarfile.open(archive, "w:gz") as tf:
                for path, content in ((name, raw), ("manifest.json", manifest)):
                    member = tarfile.TarInfo(path)
                    member.size = len(content)
                    tf.addfile(member, io.BytesIO(content))
            report = bundle.verify_support_bundle(archive)
        self.assertFalse(report["safe_to_share"])
        self.assertIn("unredacted_credential_field", {finding["kind"] for finding in report["findings"]})

    def test_credential_label_in_filename_is_not_exported(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            ws = root / "ws"
            ws.mkdir()
            log = root / "password=NAME_CANARY.log"
            log.write_text("ready\n")
            preview = bundle.preview_support_bundle(ws, log_files=[log])
            self.assertIn("logs/01-redacted-name.log", preview["files"])
            self.assertNotIn("NAME_CANARY", json.dumps(preview))

    def test_hostile_repeated_labels(self):
        started = time.monotonic()
        result = bundle.scrub_text("password:" + "!password:" * 64000 + " SECRET_CANARY")
        self.assertNotIn("SECRET_CANARY", result.text)
        self.assertLess(time.monotonic() - started, 1.0)
