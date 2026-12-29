"""Regression coverage for secret refusal and legacy note visibility."""
import tempfile
import time
import unittest
from pathlib import Path

from aikb_app import legacy_markdown
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1 import screening


class SecretScreening(unittest.TestCase):
    def test_new_secret_shapes(self):
        jwt = ".".join(("eyJ" + "a" * 12, "eyJ" + "b" * 12, "c" * 12 + "-"))
        passphrase = "-".join(("mock", "disk", "words", "only", "example"))
        code = "1234" + "-" + "ABCD"
        key = "mock" + "9" * 20
        cases = [
            ("password_assignment", "The passphrase for the backup disk is " + passphrase, passphrase),
            ("password_assignment", "passcode: " + code, code),
            ("password_assignment", "password is " + passphrase, passphrase),
            ("access_code", "The house alarm code is " + code, code),
            ("access_code", "PIN code = " + "123" + "456", "123" + "456"),
            ("access_code", "door code for the garage is " + "ABCD" + "-1234", "ABCD" + "-1234"),
            ("jwt_token", jwt, jwt),
            ("aws_access_key", "ASIA" + "A" * 16, "ASIA" + "A" * 16),
            ("google_api_key", "AIza" + "a" * 34 + "-", "AIza" + "a" * 34 + "-"),
            ("private_key_block", "Key header: -----BEGIN " + "PGP PRIVATE KEY BLOCK" + "-----", "PGP PRIVATE KEY BLOCK"),
        ]
        for prefix in ("ghp", "gho", "ghu", "ghs", "ghr"):
            token = prefix + "_" + "a" * 36
            cases.append(("github_pat", token, token))
        for prefix in ("sk_live", "sk_test", "rk_live", "rk_test", "whsec"):
            token = prefix + "_" + "a" * 24
            cases.append(("stripe_key", token, token))
        for scheme in ("https", "http", "postgres", "postgresql", "mysql", "redis", "mongodb", "mongodb+srv", "amqp", "amqps", "ftp"):
            auth = "user" + ":" + key + "@"
            cases.append(("url_basic_auth", scheme + "://" + auth + "example.org/db", key))
        for label in ("api key", "api  key", "access token", "auth-token", "client_secret"):
            cases.extend((
                ("credential_assignment", label + ": " + key, key),
                ("credential_assignment", label + " for the service is " + key, key),
            ))
        blocked = legacy_markdown._screener()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        backend = Aikb2PreviewBackend(root / "workspace", root / "stage", root / "state")
        for index, (rule, text, secret) in enumerate(cases):
            with self.subTest(rule=rule, index=index):
                verdict = screening.screen_text(text)
                self.assertEqual(verdict.status, "blocked")
                self.assertIn(rule, verdict.secrets_found)
                self.assertTrue(secret not in repr(verdict), "secret leaked in verdict")
                self.assertTrue(blocked(text))
                for preview in (backend.preview_typed(text, "personal"), backend.preview_paste(text, "personal")):
                    self.assertEqual(len(preview["items"]), 1)
                    self.assertEqual(preview["items"][0]["screening"]["status"], "blocked")
                    self.assertFalse(preview["items"][0]["approvable"])
                    self.assertTrue(secret not in repr(preview), "secret leaked in preview")

    def test_near_misses(self):
        cases = (
            "The passphrase is stored in the vault.", "The passcode is short.",
            "PIN is 123", "alarm code is 123456789", "door code is 1234-ABCD-extra",
            "eyJ" + "a" * 12 + ".eyJ" + "b" * 12,
            "https://example.org:8443/path", "postgres://user@example.org/db",
            "sk_live" + "_short", "whsec" + "_short", "gho" + "_short",
            "ASIA" + "A" * 15, "AIza" + "a" * 34, "AIza" + "a" * 36,
            "-----BEGIN " + "PGP PUBLIC KEY BLOCK" + "-----",
            "The password is case-sensitive.", "The password is auto-generated each night.",
            "The passcode is four-digit.", "The API key is read-only.", "The access token is short-lived and rotated.",
            "api key: short", "api key is managed by ops", "access token is confidential",
        )
        self.assert_accepted(cases)

    def assert_accepted(self, cases):
        blocked = legacy_markdown._screener()
        for index, sentence in enumerate(cases):
            with self.subTest(index=index):
                self.assertNotEqual(screening.screen_text(sentence).status, "blocked")
                self.assertFalse(blocked(sentence))

    def test_ordinary_sentences(self):
        self.assert_accepted((
            "The password is in Bitwarden.",
            "The backup disk passphrase is stored in 1Password.",
            "Our weather API key is managed by ops, ask Hendrik.",
            "The house alarm code is kept in the sealed envelope.",
            "Pancake recipe: 250g flour, 2 eggs, 500ml milk, pinch of salt; bake at 190C for 15 min.",
            "Sourdough ratio is 1:2:3 starter-water-flour, bulk ferment 4 hours at 24C.",
            "We moved to 742 Evergreen Terrace, Apt 4B, Springfield, IL 62704.",
            "Send invoices to Wilgenkaai 18, 8000 Brugge, Belgium.",
            "The office postal code is 90210 and the area code is 310.",
            "Replacement filter part number is W10295370A (replaces EDR1RXD1).",
            "Order M6x25 stainless hex bolts, SKU-9041-AB-02, qty 50.",
            "Bicycle spare tyre size is 35-622, inner tube SV17.",
            "Integrated search was evaluated at commit 4117b5f0bca61fc489acf391ff95d72e7e88bf77.",
            "Cherry-pick 432525d onto release/2.0 before tagging v2.0.1.",
            "Frozen question digest: 73236d8c9046895093edbe42868770dd5dd6216ae8a2863f6e738bf8f81595db.",
            "Dentist phone number is +1 (555) 014-8920, ext 204.",
            "Call Wout at +32 50 55 01 99 after 18:00.",
            "Docs are at https://docs.example.org/v2/api-keys/rotation#overview.",
            "Contact Lotte Claes at press@botanic-garden.example for media inquiries.",
            "The bowling pin is 38cm tall and the dress code is smart casual.",
            "Reference book ISBN 978-0-13-110362-7, chapter 4.",
            "Workspace ID is 550e8400-e29b-41d4-a716-446655440000.",
        ))

    def test_hostile_input(self):
        for fragment in ("password is a-", "api key is a", "password for a ", "api key ", "eyJ", "eyJ-", "://a:",
                         "postgres://a:", "curl x ", "<a ", "password for " + " " * 50):
            text = (fragment * (200_000 // len(fragment) + 1))[:200_000]
            with self.subTest(fragment=fragment):
                start = time.perf_counter()
                self.assertNotEqual(screening.screen_text(text).status, "blocked")
                self.assertFalse(legacy_markdown._screener()(text))
                self.assertLess(time.perf_counter() - start, 2.0)
