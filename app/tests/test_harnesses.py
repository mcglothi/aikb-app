"""Connecting AIKB to harnesses, always in a throwaway home folder."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import inspect
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from aikb_app import cli, harnesses as hs, memory_store, platform_dirs
from aikb_app.app import Aikb2JsBridge

SECRET = "sk-" + "x" * 24


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve() / "home é"
        self.home.mkdir()
        env = patch.dict(os.environ, {"AIKB_APP_HOME": str(Path(temp.name) / "app"), "CODEX_HOME": str(Path(temp.name) / "real")})
        env.start()
        self.addCleanup(env.stop)
        self.owner = hs.HarnessOwner()
        self.owner.computer = hs.Computer(self.home)

    def write(self, harness, text):
        path = self.owner.computer.file(hs.BY_ID[harness])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def connect(self, harness):
        return self.owner.harness_connect(harness, self.owner.harness_preview(harness)["token"])

    def state(self, harness):
        return self.owner.harness_preview(harness)["state"]


class Files(Base):
    OTHER = {"theme": "dark", "mcpServers": {"bank": {"command": "bank", "env": {"KEY": SECRET}}}, "é": [1, 2.5, None]}

    def test_only_our_entry_changes(self):
        text = json.dumps(self.OTHER, indent=4, ensure_ascii=False) + "\n"
        path = self.write("claude-desktop", text)
        if os.name != "nt":
            path.chmod(0o640)
        self.assertEqual(self.connect("claude-desktop")["status"], "ok")
        now = json.loads(path.read_text(encoding="utf-8"))
        command = platform_dirs.mcp_command("claude-desktop")
        self.assertEqual(now["mcpServers"].pop("aikb"), {"command": command[0], "args": command[1:]})
        self.assertEqual(now, self.OTHER)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o640)
        self.assertEqual(self.state("claude-desktop"), "connected")
        self.assertEqual(self.owner.harness_disconnect("claude-desktop")["status"], "ok")
        self.assertEqual(path.read_text(encoding="utf-8"), text)  # to the byte
        self.assertEqual([p.name for p in path.parent.iterdir()], [path.name])
        kept = platform_dirs.state_dir() / "harness-backups/claude-desktop.json"
        self.assertIn(SECRET, kept.read_text(encoding="utf-8"))
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(kept.stat().st_mode), 0o600)

    def test_no_settings_yet(self):
        path = self.owner.computer.file(hs.BY_ID["opencode"])
        self.assertEqual(self.connect("opencode")["status"], "ok")
        entry = json.loads(path.read_text(encoding="utf-8"))["mcp"]["aikb"]
        self.assertEqual(entry, {"type": "local", "command": platform_dirs.mcp_command("opencode"), "enabled": True})

    def test_nothing_shows_what_else_is_in_the_file(self):
        self.write("claude-desktop", json.dumps(self.OTHER))
        self.write("cursor", '{"mcpServers": {"bank": "' + SECRET)
        said = [self.owner.harness_list()]
        for harness in ("claude-desktop", "cursor"):
            said += [self.owner.harness_preview(harness), self.connect(harness), self.owner.harness_disconnect(harness)]
        self.assertNotIn(SECRET, json.dumps(said))
        self.assertNotIn("bank", json.dumps(said))

    def test_files_aikb_cannot_read_stay_as_they_are(self):
        for text in ('{"mcpServers": {} // mine\n}', "[]", '{"a": 1, "a": 2}', '{"a": 1e500}', '{"a": 0.10000000000000000001}', '{"a": NaN}', "\ufeff{}", '{"mcpServers": []}', '{"a": 1,}'):
            path = self.write("claude-desktop", text)
            look = self.owner.harness_preview("claude-desktop")
            self.assertEqual((look["state"], look["can_connect"]), ("unreadable", False))
            self.assertIn('"aikb"', look["snippet"])
            self.assertEqual(self.connect("claude-desktop")["status"], "error")
            self.assertEqual(self.owner.harness_disconnect("claude-desktop")["status"], "error")
            self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_settings_that_changed_after_the_preview(self):
        path = self.write("claude-desktop", "{}")
        token = self.owner.harness_preview("claude-desktop")["token"]
        path.write_text('{"new": 1}')
        self.assertEqual(self.owner.harness_connect("claude-desktop", token)["status"], "error")
        self.assertEqual(path.read_text(), '{"new": 1}')
        keep = hs._keep_copy

        def meanwhile(h, raw, computer):
            keep(h, raw, computer)
            path.write_text('{"newer": 1}')
        with patch.object(hs, "_keep_copy", meanwhile):
            self.assertIn("just now", self.connect("claude-desktop")["message"])
        self.assertEqual(path.read_text(), '{"newer": 1}')

    def test_somebody_elses_aikb(self):
        path = self.write("claude-desktop", '{"mcpServers": {"aikb": {"command": "old"}}}')
        look = self.owner.harness_preview("claude-desktop")
        self.assertEqual((look["state"], look["replaces"], look["foreign"]), ("different", True, True))
        self.assertEqual(self.owner.harness_disconnect("claude-desktop")["status"], "error")
        self.assertIn("old", path.read_text())
        self.assertEqual(self.connect("claude-desktop")["status"], "ok")

    def test_json_indent_ignores_unicode_line_separators_inside_strings(self):
        for separator in ("\u2028", "\u0085"):
            with self.subTest(separator=repr(separator)):
                theme = f"dark{separator}\u00a0theme"
                path = self.write("claude-desktop", '{"theme": "' + theme + '",\n  "mcpServers": {}\n}\n')
                self.assertEqual(self.connect("claude-desktop")["status"], "ok")
                self.assertEqual(json.loads(path.read_bytes())["theme"], theme)
                self.assertIn(b'\n  "theme"', path.read_bytes())

    def test_json_round_trip_must_match_before_saving(self):
        path = self.write("claude-desktop", "{}")
        for invalid in ("{", '{"different": true}'):
            with self.subTest(invalid=invalid), patch.object(hs.json, "dumps", return_value=invalid):
                with self.assertRaises(hs.Refused):
                    hs._save_json(hs.BY_ID["claude-desktop"], self.owner.computer, b"{}", {"intended": True})
                self.assertEqual(path.read_bytes(), b"{}")

    def test_line_ends_and_an_empty_file(self):
        path = self.write("claude-desktop", "")
        path.write_bytes(b'{\r\n\t"a": [\r\n\t\t1\r\n\t]\r\n}\r\n')
        self.connect("claude-desktop")
        now = path.read_bytes()
        self.assertEqual((now.count(b"\n"), now[-3:], b'\r\n\t"a"' in now), (now.count(b"\r\n"), b"}\r\n", True))
        path.write_bytes(b"")
        if os.name != "nt":
            path.chmod(0o644)
            self.connect("claude-desktop")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o644)

    def test_switched_off_is_not_connected(self):
        self.connect("opencode")
        path = self.owner.computer.file(hs.BY_ID["opencode"])
        path.write_text(path.read_text(encoding="utf-8").replace("true", "false"), encoding="utf-8")
        self.assertEqual(self.state("opencode"), "different")

    @unittest.skipIf(os.name == "nt", "links need rights on Windows")
    def test_a_link_stays_a_link(self):
        real = self.home / "dotfiles.json"
        real.write_text("{}")
        path = self.owner.computer.file(hs.BY_ID["claude-desktop"])
        path.parent.mkdir(parents=True)
        path.symlink_to(real)
        self.assertEqual(self.connect("claude-desktop")["status"], "ok")
        self.assertTrue(path.is_symlink())
        self.assertIn("aikb", real.read_text())


class Rules(Base):
    def test_snippets_are_valid_where_they_go(self):
        for h in hs.HARNESSES:
            if h.add or h.edit:
                self.assertTrue(h.checked or h.id == "claude-desktop", h.id)  # we never offer Connect untried
            text, command = hs.snippet(h, platform_dirs.mcp_command(h.id)), platform_dirs.mcp_command(h.id)
            if h.style == "yaml":
                self.assertIn(f"    args: {json.dumps(command[1:])}", text)  # JSON is YAML too
                continue
            entry = (tomllib if h.file.endswith(".toml") else json).loads(text)[h.key]["aikb"]
            self.assertEqual(hs._command(entry), command, h.id)

    def test_only_the_window_can_connect(self):
        self.assertNotIn("harness", inspect.getsource(cli))
        for name in ("list", "preview", "connect", "disconnect", "check", "other"):
            self.assertTrue(callable(getattr(Aikb2JsBridge, "harness_" + name)))

    def test_other(self):
        got = self.owner.harness_other("My New Agent")
        self.assertEqual(got["id"], "my-new-agent")
        self.assertEqual(json.loads(got["snippet"])["mcpServers"]["aikb"]["args"][-1], "my-new-agent")
        for bad in ("", "../x", "a;b", "é", "Codex", "x" * 80):
            self.assertEqual(self.owner.harness_other(bad)["status"], "error", bad)

    def test_unknown_and_paste_only(self):
        self.assertEqual(self.owner.harness_connect("nope", "")["status"], "error")
        self.assertEqual(self.connect("hermes")["status"], "error")
        self.assertFalse(self.owner.computer.file(hs.BY_ID["hermes"]).exists())

    def test_a_copy_macos_moved_is_not_connected(self):
        with patch.object(platform_dirs, "mac_translocated", lambda: True):
            self.assertEqual(self.connect("opencode")["status"], "error")
        self.assertFalse(self.owner.computer.file(hs.BY_ID["opencode"]).exists())

    def test_check_starts_aikb(self):
        self.assertEqual(self.owner.harness_check("opencode")["status"], "error")
        self.connect("opencode")
        workspace = self.home / "workspace"
        memory_store.create_workspace(workspace)
        platform_dirs.save_config({"workspace": str(workspace)})
        with patch.dict(os.environ, {"PYTHONPATH": str(APP)}):  # an installed AIKB needs no help
            self.assertIn("AIKB answers", self.owner.harness_check("opencode")["message"])
        talks = [sys.executable, "-c", "print('{\"result\": {\"supportedVersions\": []}}')"]
        for command, good in ((talks, True), ([sys.executable, "-c", "pass"], False), ([str(self.home / "gone")], False)):
            self.assertEqual(hs.answers(command), good)


@unittest.skipIf(os.name == "nt", "the stand-in is a shell script")
class Commands(Base):
    """A harness with its own command, played by a script."""

    def stand_in(self, body):
        folder = self.home / ".local/bin"
        folder.mkdir(parents=True, exist_ok=True)
        script = folder / "codex"
        script.write_text("#!/bin/sh\necho \"$@\" >> \"$HOME/calls\"\n" + body)
        script.chmod(0o755)
        self.owner.computer.env["PATH"] = "/usr/bin:/bin"  # as an app opened from the desktop gets

    def test_what_the_file_says_counts(self):
        self.stand_in("exit 0\n")
        self.assertIn("did not save", self.connect("codex")["message"])
        command = platform_dirs.mcp_command("codex")
        self.stand_in("mkdir -p \"$HOME/.codex\"\ncat > \"$HOME/.codex/config.toml\" <<'E'\n" + hs.snippet(hs.BY_ID["codex"], command) + "\nE\nexit 3\n")
        self.assertEqual(self.connect("codex")["status"], "ok")
        self.assertIn("mcp add aikb -- " + " ".join(command), (self.home / "calls").read_text())
        self.assertFalse((self.home.parent / "real").exists())  # CODEX_HOME pointed there

    def test_a_failed_change_puts_the_old_entry_back(self):
        old = 'model = "x"\n[mcp_servers.aikb]\ncommand = "mine"\nenv = { KEY = "' + SECRET + '" }\n'
        path = self.write("codex", old)
        self.stand_in('[ "$2" = remove ] && echo \'model = "x"\' > "$HOME/.codex/config.toml"\nexit 1\n')
        self.assertIn("did not save", self.connect("codex")["message"])
        self.assertEqual(path.read_text(encoding="utf-8"), old)

    def test_unsafe_windows_names(self):
        for program, arg in (("C:\\A&B\\codex.cmd", "x"), ("C:\\codex.CMD", "a%b")):
            with patch.object(self.owner.computer, "program", lambda h, p=program: p), patch.object(hs.subprocess, "run") as run:
                self.assertRaises(hs.Refused, self.owner.computer.run, hs.BY_ID["codex"], [arg])
                run.assert_not_called()

    def test_no_command_means_paste(self):
        self.write("codex", "model = 'x'\n")
        self.owner.computer.env["PATH"] = ""
        with patch.object(self.owner.computer, "path", lambda: str(self.home)):
            look = self.owner.harness_preview("codex")
            self.assertEqual((look["state"], look["can_connect"]), ("ready", False))
            self.assertIn("[mcp_servers.aikb]", look["snippet"])
            self.write("codex", hs.snippet(hs.BY_ID["codex"], platform_dirs.mcp_command("codex")))
            self.assertIn("Remove it in Codex", self.owner.harness_disconnect("codex")["message"])


@unittest.skipUnless(os.name == "nt", "how Windows starts a .cmd")
class WindowsCommands(Base):
    def test_names_with_spaces_and_brackets(self):
        folder = self.home / "Program Files (x86)"
        folder.mkdir()
        (folder / "codex.cmd").write_text("@echo off\n\"" + sys.executable + "\" \"%~dp0seen.py\" %*\n", encoding="utf-8")
        (folder / "seen.py").write_text("import json,sys,pathlib\npathlib.Path(__file__).with_name('seen.json').write_text(json.dumps(sys.argv[1:]))\n")
        self.owner.computer.path = lambda: str(folder)
        args = ["mcp", "add", "aikb", "--", "C:\\Program Files (x86)\\AIKB\\aikb cli.exe", "C:\\a(b)\\c.exe", "--assistant", "codex"]
        self.assertTrue(self.owner.computer.run(hs.BY_ID["codex"], args))
        self.assertEqual(json.loads((folder / "seen.json").read_text()), args)


class RealHarnesses(Base):
    """The harnesses on this computer, in the throwaway home. Slow, so together."""

    def test_connect_and_remove(self):
        real = hs.Computer()
        found = [h.id for h in hs.HARNESSES if h.add and real.program(h)]
        if not found or os.environ.get("AIKB_REAL_HARNESSES") != "1":
            self.skipTest("set AIKB_REAL_HARNESSES=1, with a harness installed")
        self.owner.computer.env["PATH"] = real.path()

        def go(harness):
            first = self.connect(harness)
            state = self.state(harness)
            again = self.connect(harness)
            gone = self.owner.harness_disconnect(harness)
            return harness, first, state, again["status"], gone, self.state(harness)
        with ThreadPoolExecutor() as pool:
            results = list(pool.map(go, found))
        for harness, first, state, again, gone, after in results:
            with self.subTest(harness):
                self.assertEqual((first["status"], state, again, gone["status"], after), ("ok", "connected", "ok", "ok", "ready"), (first, gone))
        print("\nreal harnesses:", ", ".join(found))


if __name__ == "__main__":
    unittest.main()
