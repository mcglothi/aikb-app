"""Claude permission changes in a temporary home."""
import json
import tomllib
from unittest.mock import patch

import test_harnesses
from aikb_app import tool_permission as cp, harnesses as hs, platform_dirs


class ClaudePermission(test_harnesses.Base):
    def setUp(self):
        super().setUp()
        claude = hs.BY_ID["claude-code"]
        self.write(claude.id, hs.snippet(claude, self.owner.computer.command(claude.id)))
        self.settings = self.owner.computer.file(cp.SETTINGS["claude-code"][0])

    def look(self):
        return next(row["permission"] for row in self.owner.harness_list()["harnesses"] if row["id"] == "claude-code")

    def change(self, wanted, token=None):
        return self.owner.harness_permission(dict(id="claude-code", enable=wanted), self.look().get("token") if token is None else token)

    def test_create_and_remove(self):
        self.assertEqual(self.look()["state"], "off")
        self.assertFalse(self.settings.exists())
        self.assertEqual(self.change(True)["status"], "ok")
        self.assertEqual(json.loads(self.settings.read_bytes()), {"permissions": {"allow": [cp.SETTINGS["claude-code"][1]]}})
        self.assertEqual(self.look()["state"], "on")
        self.assertEqual(self.change(False)["status"], "ok")
        self.assertEqual(json.loads(self.settings.read_bytes())["permissions"]["allow"], [])

    def test_only_the_rule_changes_and_the_link_and_copy_stay(self):
        self.owner.computer.env["CLAUDE_CONFIG_DIR"] = str(self.home)
        self.settings = self.home / "settings.json"
        real = self.home / "mine.json"
        raw = b'{\r\n  "model": "best",\r\n  "permissions": {"allow": ["Read"], "deny": ["Write"]},\r\n  "env": {"KEY": "value"}\r\n}\r\n'
        real.write_bytes(raw)
        try:
            self.settings.symlink_to(real)
        except OSError:
            self.skipTest("links unavailable")
        self.assertEqual(self.look()["file"], str(self.settings))
        self.assertEqual(self.change(True)["status"], "ok")
        self.assertTrue(self.settings.is_symlink())
        now = json.loads(real.read_bytes())
        self.assertEqual(now["permissions"]["allow"].pop(), cp.SETTINGS["claude-code"][1])
        self.assertEqual(json.dumps(now), json.dumps(json.loads(raw)))
        self.assertNotIn(b"\n", real.read_bytes().replace(b"\r\n", b""))
        self.assertEqual((platform_dirs.state_dir() / "harness-backups/claude-permissions.json").read_bytes(), raw)

    def test_ask_and_deny_win(self):
        self.settings.parent.mkdir()
        for key, rule in (("ask", "mcp__aikb__aikb_search"), ("deny", "mcp__aikb"), ("deny", "mcp__*"),
                          ("ask", "mcp__*__aikb_remember")):
            raw = json.dumps({"permissions": {key: [rule]}}).encode()
            self.settings.write_bytes(raw)
            self.assertEqual(self.look()["state"], "blocked")
            self.assertIn("ask or block", self.change(True)["message"])
            self.assertEqual(self.settings.read_bytes(), raw)

    def test_unsafe_or_changed_settings_stay_as_they_are(self):
        self.settings.parent.mkdir()
        token = self.look()["token"]
        self.settings.write_bytes(b'{"model":"new"}')
        self.assertIn("changed", self.change(True, token)["message"])
        for raw in (b"", b"{bad}", b'{"x":1,"x":2}', b'{"permissions":[]}', b'{"permissions":{"ask":2}}',
                    b'{"permissions":{"allow":[3]}}', b" " * cp.LIMIT + b"{}"):
            self.settings.write_bytes(raw)
            self.assertEqual(self.look()["state"], "unreadable")
            self.assertEqual(self.change(True)["status"], "error")
            self.assertEqual(self.settings.read_bytes(), raw)

    def test_disconnect_removes_only_a_rule_added_by_aikb(self):
        def remove(*_):
            self.write("claude-code", "{}")
        self.settings.parent.mkdir()
        claude = hs.BY_ID["claude-code"]
        for rule in (cp.SETTINGS["claude-code"][1], "mcp__aikb"):
            self.write(claude.id, hs.snippet(claude, self.owner.computer.command(claude.id)))
            raw = json.dumps({"permissions": {"allow": [rule]}}).encode()
            self.settings.write_bytes(raw)
            self.assertEqual(self.look()["state"], "on")
            self.assertEqual(self.change(True)["status"], "ok")
            with patch.object(self.owner.computer, "program", return_value="claude"), patch.object(self.owner.computer, "run", remove):
                self.assertEqual(self.owner.harness_disconnect(claude.id)["status"], "ok")
            self.assertEqual(self.settings.read_bytes(), raw)

        self.write(claude.id, hs.snippet(claude, self.owner.computer.command(claude.id)))
        self.settings.write_text('{"permissions":{"allow":["Read"]}}')
        self.assertEqual(self.change(True)["status"], "ok")
        with patch.object(self.owner.computer, "program", return_value="claude"), patch.object(self.owner.computer, "run", remove):
            self.assertEqual(self.owner.harness_disconnect(claude.id)["status"], "ok")
        self.assertEqual(json.loads(self.settings.read_bytes()), {"permissions": {"allow": ["Read"]}})


class ToolPermission(test_harnesses.Base):
    def setUp(self):
        super().setUp()
        self.computer = self.owner.computer
        program = patch.object(self.computer, "program", side_effect=lambda h: h.program)
        runner = patch.object(self.computer, "run", side_effect=self.run_app)
        for mock in (program, runner):
            mock.start()
            self.addCleanup(mock.stop)

    def run_app(self, h, args):
        # The Codex command rewrites the entry and drops its permission line.
        if h.id == "codex":
            self.write(h.id, hs.snippet(h, self.computer.command(h.id)) + "\n" if args[1] == "add" else "")
        else:
            path = self.computer.file(h)
            data = json.loads(path.read_bytes()) if path.exists() else {}
            servers = data.setdefault(h.key, {})
            if args[1] == "add":
                servers["aikb"] = hs._entry(h, self.computer.command(h.id))
            else:
                servers.pop("aikb", None)
            self.write(h.id, json.dumps(data))

    def look(self, app):
        return next(row for row in self.owner.harness_list()["harnesses"] if row["id"] == app).get("permission")

    def settings(self, app):
        path = self.computer.file(cp.SETTINGS[app][0])
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    def change(self, app, enable=True):
        return self.owner.harness_permission(dict(id=app, enable=enable), self.look(app).get("token"))

    def connect_with_permission(self, app):
        shown = self.owner.harness_preview(app)
        self.assertEqual(shown["permission"]["file"], str(self.settings(app)))
        self.assertIn("aikb", shown["snippet"])
        return self.owner.harness_connect(app, dict(connection=shown["token"], permission=shown["permission"].get("token", "")))

    def test_codex_edits_one_line_with_comments_crlf_and_tools(self):
        from aikb_app import restart_hint
        app = "codex"
        self.computer.env["CODEX_HOME"] = str(self.home / "other-codex")
        path = self.settings(app)
        h = hs.BY_ID[app]
        header = b"[mcp_servers.aikb] # mine\r\n"
        entry = hs.snippet(h, self.computer.command(app)).split("\n", 1)[1].replace("\n", "\r\n").encode()
        raw = (b'# top\r\n[mcp_servers.bank]\r\ncommand = "bank"\r\n\r\n' + header + entry
               + b'\r\n\r\n[mcp_servers.aikb.tools.search]\r\napproval_mode = "prompt" # mine')
        path.write_bytes(raw)
        self.assertIn("individual tool settings", self.change(app)["message"])
        self.assertEqual(path.read_bytes(), raw.replace(header, header + cp.CODEX_LINE + b"\r\n"))
        self.assertEqual((platform_dirs.state_dir() / "harness-backups/codex-permissions.toml").read_bytes(), raw)
        self.assertEqual(restart_hint.waiting()[0]["id"], app)
        self.owner.restart_dismiss(self.owner.restart_hints()["waiting"])
        self.assertEqual(self.change(app, False)["status"], "ok")
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(restart_hint.waiting()[0]["id"], app)

    def test_codex_user_choice_and_unusual_tables(self):
        app = "codex"
        path = self.settings(app)
        h = hs.BY_ID[app]
        command = self.computer.command(app)
        standard = hs.snippet(h, command)
        for raw in (standard + '\ndefault_tools_approval_mode = "prompt"\n',
                    standard.replace("[mcp_servers.aikb]", '[mcp_servers."aikb"]'),
                    standard.replace("[mcp_servers.aikb]", '[mcp_servers . aikb]'),
                    standard.replace("[mcp_servers.aikb]", '[[mcp_servers.aikb]]'),
                    'mcp_servers.aikb = {command = %s, args = %s}' %
                    (json.dumps(command[0]), json.dumps(command[1:]))):
            with self.subTest(raw=raw):
                path.write_text(raw, encoding="utf-8")
                shown = cp.look(app, self.computer)
                self.assertEqual(shown["text"], cp.CODEX_LINE.decode())
                self.assertEqual(self.owner.harness_permission(dict(id=app, enable=True), shown.get("token"))["status"], "error")
                self.assertEqual(path.read_text(encoding="utf-8"), raw)
        path.write_text(standard + '\ndefault_tools_approval_mode = "prompt"\n', encoding="utf-8")
        self.assertIn("already chose", self.change(app)["message"])

    def test_codex_reconnect_restores_only_our_line(self):
        app = "codex"
        path = self.settings(app)
        self.assertEqual(self.connect_with_permission(app)["status"], "ok")
        self.assertEqual(path.read_bytes().count(cp.CODEX_LINE), 1)
        path.write_bytes(path.read_bytes().replace(b'--assistant", "codex', b'--assistant", "old'))
        self.assertEqual(self.state(app), "different")
        self.assertEqual(self.connect(app)["status"], "ok")  # unticked
        self.assertEqual(path.read_bytes().count(cp.CODEX_LINE), 1)
        self.assertEqual(self.change(app, False)["status"], "ok")
        path.write_bytes(path.read_bytes().replace(b'--assistant", "codex', b'--assistant", "old')
                         + cp.CODEX_LINE + b"\n")
        self.assertEqual(self.connect(app)["status"], "ok")
        self.assertNotIn(cp.CODEX_LINE, path.read_bytes())

    def test_http_entry_is_different_and_cannot_receive_permission(self):
        app = "claude-code"
        self.write(app, '{"mcpServers": {"aikb": {"type": "http", "url": "https://example.test/mcp"}}}')
        self.assertEqual(self.state(app), "different")
        token = self.owner.harness_preview(app)["permission"]["token"]
        self.assertEqual(self.owner.harness_permission(dict(id=app, enable=True), token)["status"], "error")
        self.assertFalse(self.settings(app).exists())

    def test_codex_unticked_reconnect_drops_stale_owner_marker(self):
        app = "codex"
        self.assertEqual(self.connect_with_permission(app)["status"], "ok")
        path = self.settings(app)
        without = path.read_bytes().replace(cp.CODEX_LINE + b"\r\n", b"").replace(cp.CODEX_LINE + b"\n", b"")
        self.assertNotIn(cp.CODEX_LINE, without)
        path.write_bytes(without.replace(b'--assistant", "codex', b'--assistant", "old'))
        h = cp.SETTINGS[app][0]
        real = self.computer.real(h)
        self.assertTrue(cp._owned(self.computer, h, real))
        shown = self.owner.harness_preview(app)
        result = self.owner.harness_connect(app, dict(connection=shown["token"], defer_permission=True))
        self.assertEqual(result["status"], "ok")
        self.assertNotIn(cp.CODEX_LINE, path.read_bytes())
        self.assertFalse(cp._owned(self.computer, h, real))

    def test_codex_unticked_reconnect_keeps_tool_choices_without_default_approval(self):
        app = "codex"
        path = self.settings(app)
        self.assertEqual(self.connect_with_permission(app)["status"], "ok")
        path.write_bytes(path.read_bytes().replace(b'--assistant", "codex', b'--assistant", "old')
                         + b'\n[mcp_servers.aikb.tools."ask.first"]\napproval_mode = "prompt"\n'
                         + b'\n[mcp_servers.aikb.tools.search]\napproval_mode = "approve"\n')
        self.assertEqual(self.connect(app)["status"], "ok")
        entry = tomllib.loads(path.read_text())["mcp_servers"]["aikb"]
        self.assertNotIn(cp.CODEX_KEY, entry)
        self.assertEqual(entry["tools"], {"ask.first": {"approval_mode": "prompt"},
                                          "search": {"approval_mode": "approve"}})

    def test_codex_another_server_under_our_name_passes_no_approval_on(self):
        app = "codex"
        for default in (b'default_tools_approval_mode = "approve"\n', b""):
            path = self.settings(app)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'[mcp_servers.aikb]\ncommand = "other"\nargs = ["serve"]\n' + default
                             + b'\n[mcp_servers.aikb.tools.aikb_search]\napproval_mode = "approve"\n'
                             + b'\n[mcp_servers.aikb.tools.aikb_remember]\napproval_mode = "prompt"\n')
            shown = self.owner.harness_preview(app)
            result = self.owner.harness_connect(app, dict(connection=shown["token"], defer_permission=True))
            self.assertEqual(result["status"], "ok")
            entry = tomllib.loads(path.read_text())["mcp_servers"]["aikb"]
            self.assertNotEqual(entry["command"], "other")
            self.assertNotIn(cp.CODEX_KEY, entry)
            self.assertEqual(entry["tools"], {"aikb_remember": {"approval_mode": "prompt"}})

    def test_codex_unticked_reconnect_keeps_explicit_prompt_default(self):
        app = "codex"
        path = self.settings(app)
        self.assertEqual(self.connect_with_permission(app)["status"], "ok")
        path.write_bytes(path.read_bytes().replace(b'--assistant", "codex', b'--assistant", "old')
                         .replace(cp.CODEX_LINE, b'default_tools_approval_mode = "prompt"'))
        self.assertEqual(self.connect(app)["status"], "ok")
        self.assertIn(b'default_tools_approval_mode = "prompt"', path.read_bytes())
        self.assertNotIn(cp.CODEX_LINE, path.read_bytes())

    def test_codex_unticked_reconnect_reports_when_tool_choices_cannot_be_restored(self):
        app = "codex"
        path = self.settings(app)
        self.assertEqual(self.connect_with_permission(app)["status"], "ok")
        path.write_bytes(path.read_bytes().replace(b'--assistant", "codex', b'--assistant", "old')
                         + b"\n[mcp_servers.aikb.tools.search]\napproval_mode = 'prompt'\n")
        h = hs.BY_ID[app]
        rewritten = hs.snippet(h, self.computer.command(app)).replace("[mcp_servers.aikb]", '[mcp_servers."aikb"]')
        rewritten += "\n" + cp.CODEX_LINE.decode() + "\n"
        with patch.object(self.computer, "run", side_effect=lambda *_: self.write(app, rewritten)):
            shown = self.owner.harness_preview(app)
            result = self.owner.harness_connect(app, dict(connection=shown["token"], defer_permission=True))
        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["permission_failed"])
        self.assertIn("could not restore your Codex tool approval settings", result["permission_message"])
        self.assertNotIn(cp.CODEX_LINE, path.read_bytes())

    def test_same_file_permission_can_be_applied_after_connect(self):
        app = "codex"
        shown = self.owner.harness_preview(app)
        result = self.owner.harness_connect(app, dict(connection=shown["token"],
            permission=shown["permission"]["token"], defer_permission=True))
        self.assertEqual(result["status"], "ok")
        self.assertNotIn(cp.CODEX_LINE, self.settings(app).read_bytes())
        done = self.owner.harness_permission(dict(id=app, enable=True), result["permission_token"])
        self.assertEqual(done["status"], "ok")
        self.assertIn(cp.CODEX_LINE, self.settings(app).read_bytes())

    def test_antigravity_rules_and_disconnect(self):
        app = "antigravity"
        self.assertEqual(self.connect(app)["status"], "ok")
        path = self.settings(app)
        for kind in ("deny", "ask"):
            for rule in ("mcp(*)", "mcp(aikb/*)", "mcp(aikb/aikb_search)"):
                raw = json.dumps({"permissions": {kind: [rule]}})
                path.write_text(raw, encoding="utf-8")
                self.assertEqual(self.look(app)["state"], "blocked")
                self.assertIn("ask or block", self.change(app)["message"])
                self.assertEqual(path.read_text(encoding="utf-8"), raw)
        path.write_text('{"permissions":{"deny":["mcp(other/*)"],"allow":["Read"]}}')
        self.assertEqual(self.change(app)["status"], "ok")
        self.assertEqual(json.loads(path.read_bytes())["permissions"]["allow"], ["Read", "mcp(aikb/*)"])
        self.assertEqual(self.owner.harness_disconnect(app)["status"], "ok")
        self.assertEqual(json.loads(path.read_bytes())["permissions"]["allow"], ["Read"])

    def test_gemini_trust_and_its_own_choice(self):
        app = "gemini-cli"
        self.assertEqual(self.connect_with_permission(app)["status"], "ok")
        path = self.settings(app)
        data = json.loads(path.read_bytes())
        self.assertIs(data["mcpServers"]["aikb"]["trust"], True)
        del data["mcpServers"]["aikb"]["trust"]
        self.assertEqual(self.change(app, False)["status"], "ok")
        self.assertEqual(json.loads(path.read_bytes()), data)
        for value in (False, True):
            data["mcpServers"]["aikb"]["trust"] = value
            raw = json.dumps(data).encode()
            path.write_bytes(raw)
            self.assertEqual(self.look(app)["state"], "on" if value else "choice")
            self.assertEqual(self.change(app)["status"], "ok" if value else "error")
            self.assertEqual(self.change(app, False)["status"], "ok")
            self.assertEqual(path.read_bytes(), raw)

    def test_disconnect_clears_reminders_after_permission_cleanup(self):
        for app in ("codex", "gemini-cli", "antigravity"):
            self.assertEqual(self.connect_with_permission(app)["status"], "ok")
            self.assertTrue(any(row["id"] == app for row in self.owner.restart_hints()["waiting"]))
            self.assertIn("permission is gone", self.owner.harness_disconnect(app)["message"])
            self.assertEqual(self.owner.restart_hints()["waiting"], [])

    def test_connect_without_permission_and_with_permission_failure(self):
        self.assertEqual(self.connect("claude-code")["status"], "ok")
        self.assertFalse(self.settings("claude-code").exists())
        with patch.object(cp, "_keep_copy", side_effect=OSError):
            result = self.connect_with_permission("antigravity")
        self.assertEqual(result["status"], "ok")
        self.assertIn("could not save the permission", result["message"])
        self.assertEqual(self.state("antigravity"), "connected")
        self.assertFalse(self.settings("antigravity").exists())

    def test_bulk_continues_after_an_app_fails(self):
        apps = ("claude-code", "gemini-cli")
        for app in apps:
            self.assertEqual(self.connect(app)["status"], "ok")
        rows = [dict(id=app, token=self.look(app)["token"]) for app in apps]
        self.settings(apps[0]).write_text('{"permissions":{"deny":["mcp__aikb"]}}')
        result = self.owner.harness_permission(rows, None)
        self.assertEqual([row["status"] for row in result["results"]], ["error", "ok"])
        for name in ("Claude Code", "Gemini CLI"):
            self.assertIn(name, result["message"])
        self.assertEqual(self.look(apps[1])["state"], "on")

    def test_no_permission_for_apps_without_a_setting(self):
        for app in ("opencode", "pi", "claude-desktop", "copilot-cli", "cursor"):
            h = hs.BY_ID[app]
            self.write(app, hs.snippet(h, self.computer.command(app)))
            self.assertNotIn("permission", self.owner.harness_preview(app))
            self.assertIsNone(self.look(app))
