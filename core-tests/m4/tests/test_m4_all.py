"""Milestone 4 verification suite: redacted support bundle & accessible light/dark/high-contrast themes."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.support_bundle import (
    export_support_bundle,
    preview_support_bundle,
    scrub_text,
    verify_support_bundle,
)
from src.theme_tokens import THEMES, audit_all_themes

UI_HTML = ROOT / "ui" / "themed-setup.html"


class TestM4RedactedSupportBundle(unittest.TestCase):
    def test_scrub_text_redacts_secrets_jwts_basic_auth_paths_emails_and_lan_ips(self) -> None:
        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJtb3JnYW4xMjMifQ.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
        raw = "\n".join([
            "Anthropic: sk-ant-api03-CANARYSECRET999999999999999999",
            "GitHub: ghp_CANARYGITHUBTOKEN1234567890ABCDEF",
            "AWS: AKIAIOSFODNN7EXAMPLE",
            f"JWT: {jwt}",
            "Remote: https://morgan:TopSecretPass123@git.home.arpa/morgan/kb.git",
            "Mac path: /Users/robinlee/code/AIKB/personal/notes.md",
            "Linux path: /home/morganlee/.local/share/aikb-data",
            r"Win path: C:\Users\Morgan\AppData\Local\AIKB",
            "Contact: morgan.lee@example.com from 192.168.139.25 and 10.20.30.40",
            "DB: password=UltraSecretPwd!99",
        ])
        rep = scrub_text(raw, extra_usernames=("robinlee", "morganlee"))
        for leaked in (
            "CANARYSECRET", "CANARYGITHUBTOKEN", "AKIAIOSFODNN7EXAMPLE",
            jwt, "TopSecretPass123", "robinlee", "morganlee",
            "morgan.lee@example.com", "192.168.139.25", "10.20.30.40", "UltraSecretPwd!99",
        ):
            self.assertNotIn(leaked, rep.text, f"Residual sensitive text: {leaked}")
        self.assertGreaterEqual(sum(rep.counts.values()), 10)

    def test_support_bundle_excludes_user_memories_and_passes_independent_leak_audit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="aikb-m4-sup-") as td:
            base = Path(td)
            ws = base / "workspace"
            (ws / ".aikb").mkdir(parents=True)
            (ws / "personal").mkdir()
            (ws / "work").mkdir()
            (ws / "_history" / "imports" / "decisions").mkdir(parents=True)

            (ws / ".aikb" / "workspace.json").write_text(
                json.dumps({"workspace_id": "ws-sup-1", "format_version": 2, "app_version": "2.0-m4"}) + "\n",
                encoding="utf-8",
            )
            (ws / ".aikb" / "grants.json").write_text(
                json.dumps({"assistants": {"claude-code": {"mode": "read-only", "domains": ["personal"], "paused": False}}}) + "\n",
                encoding="utf-8",
            )
            # Private user memories that MUST NEVER enter the support bundle!
            private_canary = "PRIVATE_MEMORY_CANARY_RECIPE_SECRET_42"
            (ws / "personal" / "recipes.md").write_text(f"# Recipes\n- {private_canary}\n", encoding="utf-8")
            (ws / "work" / "notes.md").write_text("# Work\n- Confidential roadmap item\n", encoding="utf-8")
            (ws / "_history" / "imports" / "decisions" / "review-1.md").write_text("---\nformat: aikb.history/1\n---\n", encoding="utf-8")

            # Noisy app log containing secrets, emails, home paths, and LAN IP
            log_fp = base / "app.log"
            log_secret = "sk-ant-api03-LOGCANARYSECRET88888888888888"
            log_fp.write_text(
                f"2026-12-20 INFO starting /Users/robinlee/code/AIKB\n"
                f"2026-12-20 WARN token {log_secret} from 192.168.1.55 user morgan@example.com\n",
                encoding="utf-8",
            )

            # 1. Pre-share preview shows counts & redacted text
            prev = preview_support_bundle(ws, log_files=[log_fp], extra_usernames=("robinlee",))
            self.assertEqual(prev["status"], "ok")
            self.assertEqual(prev["manifest"]["excluded_private_file_count"], 3)
            self.assertIn("diagnostics.json", prev["files"])
            self.assertIn("logs/01-app.log", prev["files"])
            self.assertNotIn(private_canary, json.dumps(prev["files"]))
            self.assertNotIn(log_secret, json.dumps(prev["files"]))

            # 2. Export & independently verify archive against all canaries
            arc = base / "support-bundle.tar.gz"
            exp = export_support_bundle(ws, arc, log_files=[log_fp], extra_usernames=("robinlee",))
            self.assertEqual(exp["status"], "ok")
            self.assertTrue(exp["audit"]["safe_to_share"])

            strict_audit = verify_support_bundle(
                arc,
                must_not_contain=[private_canary, log_secret, "robinlee", "morgan@example.com", "192.168.1.55", "Confidential roadmap"],
            )
            self.assertTrue(strict_audit["safe_to_share"], strict_audit)
            self.assertEqual(strict_audit["findings"], [])


class TestM4AccessibleThemes(unittest.TestCase):
    def test_all_four_themes_pass_wcag_21_aa_contrast(self) -> None:
        report = audit_all_themes()
        for name, res in report.items():
            self.assertTrue(res["passed"], f"Theme '{name}' failed WCAG AA: {res['failures']}")
            self.assertGreaterEqual(res["min_text_ratio"], 4.5)
            self.assertGreaterEqual(res["min_ui_ratio"], 3.0)

    def test_themed_ui_supports_system_dark_light_reduced_motion_and_high_contrast(self) -> None:
        html = UI_HTML.read_text(encoding="utf-8")
        self.assertIn("@media (prefers-color-scheme: light)", html)
        self.assertIn("@media (prefers-reduced-motion: reduce)", html)
        self.assertIn("@media (prefers-contrast: more)", html)
        self.assertIn(':root[data-theme="light"]', html)
        self.assertIn('<span role="img" aria-label="AIKB">', html)
        self.assertNotIn("content:'✓'", html)
        self.assertIn("font-size:100%", html)
        self.assertIn("color-scheme:dark", html)
        self.assertIn("appearance:none", html)


if __name__ == "__main__":
    unittest.main()
