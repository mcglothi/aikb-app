"""Connecting apps inside WSL from Windows. On a Mac or Linux, `env sh` with another home stands in for WSL.

On Windows with AIKB_REAL_WSL=1 the same is done in the real one, also in a home folder of its own."""
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import harnesses as hs, platform_dirs as pd, wsl_harnesses as wh
import test_connect_window
import test_upgrade_window
import test_window

SECRET = "sk-" + "x" * 24
EXE = "C:\\Users\\Ann Lee\\AppData\\Local\\Programs\\AIKB\\aikb-cli.exe"
CLAUDE = """#!/bin/sh
# claude mcp add --scope user aikb -- command args...
[ "$2" = add ] && shift 6 || { [ "$2" = remove ] && set --; }
exec python3 - "${CLAUDE_CONFIG_DIR:-$HOME}/.claude.json" "$@" <<'PY'
import json, os, sys
f, c = sys.argv[1], sys.argv[2:]
d = json.load(open(f)) if os.path.exists(f) else {}
d.setdefault("mcpServers", {}).pop("aikb", None)
if c: d["mcpServers"]["aikb"] = {"command": c[0], "args": c[1:]}
json.dump(d, open(f, "w"))
PY
"""


@unittest.skipIf(os.name == "nt", "stands in for WSL")
class Wsl(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home, bin = self.base / "home é it's", self.base / "bin"
        (self.home / ".local/bin").mkdir(parents=True)
        bin.mkdir()
        self.script(bin / "wslpath", '#!/bin/sh\nprintf "/mnt/c/%s\\n" "$(printf %s "$2" | cut -c4- | tr \'\\\\\' /)"\n')
        self.script(self.home / ".local/bin/claude", CLAUDE)
        (self.home / ".bash_profile").write_text('echo "Welcome to this computer"\nexport CODEX_HOME="$HOME/my codex"\n')
        self.starter = ["env", "-i", f"HOME={self.home}", f"PATH={bin}:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin", "SHELL=/bin/bash"]
        for one in (patch.dict(os.environ, {"AIKB_APP_HOME": str(self.base / "app")}), patch.object(wh, "places", lambda: ["Ubuntu-24.04"]),
                    patch.object(pd, "mcp_command", lambda who: [EXE, "mcp", "--assistant", who]),
                    patch.object(wh, "computer", lambda place: wh.WslComputer(place, self.starter))):
            one.start()
            self.addCleanup(one.stop)
        self.owner = hs.HarnessOwner()
        self.owner.computer = hs.Computer(self.base / "windows")
        self.place = "Ubuntu-24.04"

    def script(self, path, text):
        path.write_text(text)
        path.chmod(0o755)

    def state(self, name):
        return next(h["state"] for h in self.owner.harness_list(self.place)["harnesses"] if h["id"] == name)

    def test_claude_permission_in_wsl(self):
        (self.home / "claude settings").mkdir()
        self.home.joinpath(".bash_profile").write_text('export CLAUDE_CONFIG_DIR="$HOME/claude settings"\n')
        shown = self.owner.harness_preview("claude-code", self.place)
        selection = dict(connection=shown["token"], permission=shown["permission"]["token"])
        self.assertEqual(self.owner.harness_connect("claude-code", selection, self.place)["status"], "ok")
        settings = self.home / "claude settings/settings.json"
        self.assertEqual(json.loads(settings.read_bytes())["permissions"]["allow"], ["mcp__aikb__*"])
        self.assertEqual(self.owner.harness_disconnect("claude-code", self.place)["status"], "ok")
        self.assertEqual(json.loads(settings.read_bytes())["permissions"]["allow"], [])

    def test_permission_bulk_in_wsl(self):
        computer = wh.computer(self.place)
        for app in ("codex", "gemini-cli"):
            h = hs.BY_ID[app]
            path = Path(computer.file(h))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(hs.snippet(h, computer.command(app)), encoding="utf-8")
        rows = [dict(id=row["id"], token=row["permission"]["token"])
                for row in self.owner.harness_list(self.place)["harnesses"] if row.get("permission")]
        result = self.owner.harness_permission(rows, None, self.place)
        self.assertEqual(result["status"], "ok", result)
        self.assertIn('default_tools_approval_mode = "approve"', (self.home / "my codex/config.toml").read_text())
        gemini = json.loads((self.home / ".gemini/settings.json").read_bytes())
        self.assertIs(gemini["mcpServers"]["aikb"]["trust"], True)
        self.assertEqual({row["place"] for row in self.owner.restart_hints()["waiting"]}, {self.place})

    def test_its_own_command(self):
        settings = self.home / ".claude.json"
        settings.write_text(json.dumps({"mcpServers": {"bank": {"command": "bank", "env": {"KEY": SECRET}}}}))
        self.assertEqual(self.state("claude-code"), "ready")
        shown = self.owner.harness_preview("claude-code", self.place)
        self.assertNotIn(SECRET, json.dumps(shown))
        done = self.owner.harness_connect("claude-code", shown["token"], self.place)
        self.assertEqual(done["status"], "ok", done)
        now = json.loads(settings.read_text())["mcpServers"]
        self.assertEqual(now["aikb"], {"command": "/mnt/c/Users/Ann Lee/AppData/Local/Programs/AIKB/aikb-cli.exe", "args": ["mcp", "--wsl-place", self.place, "--assistant", "claude-code"]})
        self.assertIn("bank", now)
        self.assertEqual(self.state("claude-code"), "connected")
        self.assertTrue((pd.state_dir() / "harness-backups/claude-code-wsl-Ubuntu-24.04.json").exists())
        self.assertFalse((self.base / "windows/.claude.json").exists())
        self.assertEqual(self.owner.harness_disconnect("claude-code", self.place)["status"], "ok")
        self.assertEqual(set(json.loads(settings.read_text())["mcpServers"]), {"bank"})

    def test_a_connection_from_rc3_stays_connected(self):
        self.assertEqual(self.state("claude-code"), "ready")
        shown = self.owner.harness_preview("claude-code", self.place)
        self.assertEqual(self.owner.harness_connect("claude-code", shown["token"], self.place)["status"], "ok")
        settings = self.home / ".claude.json"
        old = json.loads(settings.read_text())
        old["mcpServers"]["aikb"]["args"] = ["mcp", "--assistant", "claude-code"]
        settings.write_text(json.dumps(old))
        self.assertEqual(self.state("claude-code"), "connected")
        old["mcpServers"]["aikb"]["args"] = ["mcp", "--assistant", "codex"]
        settings.write_text(json.dumps(old))
        self.assertEqual(self.state("claude-code"), "different")

    def test_rc3_permission_changes_only_prompt_for_restart_after_reconnect(self):
        app = "claude-code"
        computer = wh.computer(self.place)
        settings = self.home / ".claude.json"
        computer.command(app)  # discover the Windows executable before constructing the old command
        settings.write_text(hs.snippet(hs.BY_ID[app], computer.before(app)))
        row = next(row for row in self.owner.harness_list(self.place)["harnesses"] if row["id"] == app)
        self.assertTrue(row["reconnect"])
        self.assertEqual(self.owner.harness_permission(dict(id=app, enable=True), row["permission"]["token"],
                                                      self.place)["status"], "ok")
        self.assertEqual(self.owner.restart_hints()["waiting"], [])
        shown = self.owner.harness_preview(app, self.place)
        self.assertEqual(self.owner.harness_connect(app, shown["token"], self.place)["status"], "ok")
        self.assertEqual(json.loads(settings.read_bytes())["mcpServers"]["aikb"]["args"],
                         computer.command(app)[1:])
        self.assertEqual([row["place"] for row in self.owner.restart_hints()["waiting"]], [self.place])

    def test_a_settings_file(self):
        self.script(self.home / ".local/bin/opencode", "#!/bin/sh\n")
        real = self.home / "dotfiles/opencode.json"
        real.parent.mkdir()
        text = json.dumps({"theme": "é", "mcp": {"bank": {"environment": {"KEY": SECRET}}}}, indent=4, ensure_ascii=False) + "\n"
        real.write_text(text, encoding="utf-8")
        real.chmod(0o600)
        link = self.home / ".config/opencode/opencode.json"
        link.parent.mkdir(parents=True)
        link.symlink_to(real)
        token = self.owner.harness_preview("opencode", self.place)["token"]
        self.assertEqual(self.owner.harness_connect("opencode", token, self.place)["status"], "ok")
        self.assertEqual(self.state("opencode"), "connected")
        self.assertTrue(link.is_symlink())
        self.assertEqual(stat.S_IMODE(real.stat().st_mode), 0o600)
        self.assertEqual(self.owner.harness_disconnect("opencode", self.place)["status"], "ok")
        self.assertEqual(real.read_text(encoding="utf-8"), text)
        self.assertEqual([p.name for p in real.parent.iterdir()], ["opencode.json"])

    def test_no_settings_folder_yet_and_a_read_only_file(self):
        self.script(self.home / ".local/bin/opencode", "#!/bin/sh\n")
        file = self.home / ".config/opencode/opencode.json"
        for _ in "ab":
            token = self.owner.harness_preview("opencode", self.place)["token"]
            self.assertEqual(self.owner.harness_connect("opencode", token, self.place)["status"], "ok")
            self.assertIn("aikb", file.read_text())
            file.chmod(0o600)
            file.write_text("{}\n")
            file.chmod(0o400)
        self.assertEqual([p.name for p in file.parent.iterdir()], ["opencode.json"])

    def test_a_change_in_between_is_kept(self):
        there = wh.WslComputer(self.place, self.starter)
        file = Path(str(there.file(hs.BY_ID["opencode"])))
        file.parent.mkdir(parents=True)
        for now, was in (("{\"a\": 1}", b"{}"), ("{}", b"")):
            file.write_text(now)
            with self.assertRaises(hs.Refused):
                there.save(hs.BY_ID["opencode"], was, b"new")
            self.assertEqual(file.read_text(), now)
        file.unlink()
        with self.assertRaises(hs.Refused):
            there.save(hs.BY_ID["opencode"], b"{}", b"new")
        self.assertEqual(list(file.parent.iterdir()), [])

    def test_a_yes_for_one_system_is_not_a_yes_for_another(self):
        self.script(self.home / ".local/bin/opencode", "#!/bin/sh\n")
        token = self.owner.harness_preview("opencode", self.place)["token"]
        self.assertEqual(self.owner.harness_connect("opencode", token, "Debian")["status"], "error")
        self.assertFalse((self.home / ".config/opencode/opencode.json").exists())

    @unittest.skipUnless(shutil.which("zsh"), "no zsh")
    def test_another_shell(self):
        (self.home / "custom").mkdir()
        self.script(self.home / "custom/codex", "#!/bin/sh\n")
        (self.home / ".zshrc").write_text('export CODEX_HOME="$HOME/zsh codex"\nexport PATH="$HOME/custom:$PATH"\n')
        there = wh.WslComputer(self.place, [s if not s.startswith("SHELL=") else "SHELL=" + shutil.which("zsh") for s in self.starter])
        self.assertEqual(str(there.file(hs.BY_ID["codex"])), f"{self.home}/zsh codex/config.toml")
        self.assertEqual(there.program(hs.BY_ID["codex"]), f"{self.home}/custom/codex")
        broken = wh.WslComputer(self.place, [s if not s.startswith("SHELL=") else "SHELL=/bin/false" for s in self.starter])
        self.assertEqual(str(broken.file(hs.BY_ID["codex"])), f"{self.home}/my codex/config.toml")

    def test_where_it_looks(self):
        about = wh.WslComputer(self.place, self.starter)
        self.assertEqual(str(about.file(hs.BY_ID["codex"])), f"{self.home}/my codex/config.toml")
        listed = {h["id"]: h["state"] for h in self.owner.harness_list(self.place)["harnesses"]}
        self.assertEqual((listed["claude-code"], listed["codex"]), ("ready", "not_found"))
        self.assertNotIn("cursor", listed)

    def test_windows_programs_seen_from_wsl_do_not_count(self):
        (self.home / ".local/bin/claude").unlink()
        (self.home / ".bash_profile").write_text(f'export PATH="/mnt/c/npm:$PATH"\n')
        self.assertNotIn("/mnt/", wh.WslComputer(self.place, self.starter)._ask()["PATH"])
        self.assertEqual(self.state("claude-code"), "not_found")

    def test_wsl_that_does_not_answer(self):
        for starter in (["/nonexistent/wsl.exe"], ["false"]):
            with patch.object(wh, "computer", lambda place: wh.WslComputer(place, starter)):
                answer = self.owner.harness_list(self.place)
                self.assertEqual(answer["status"], "error")
                self.assertIn("WSL", answer["message"])

    def test_the_other_side_is_untouched_by_default(self):
        (self.home / ".claude.json").write_text("{}")
        self.assertTrue(self.owner.harness_preview("claude-code")["file"].startswith(str(self.base / "windows")))
        self.assertTrue(self.owner.harness_preview("claude-code", self.place)["file"].startswith(str(self.home)))


class Place(unittest.TestCase):
    def test_only_a_system_that_is_there(self):
        with patch.object(wh, "places", lambda: ["Ubuntu"]):
            self.assertEqual(hs.HarnessOwner().harness_list("--help")["status"], "error")

    @unittest.skipIf(os.name == "nt", "other systems")
    def test_no_wsl_elsewhere(self):
        self.assertEqual(wh.places(), [])


@unittest.skipUnless(test_window._find_chrome() and os.name != "nt", "no browser")
class Screen(test_upgrade_window.Browser, Wsl):
    until, see = test_connect_window.Connect.until, test_connect_window.Connect.see

    def test_choose_wsl_and_connect(self):
        from aikb_app import new_workspace
        from aikb_app.app import Aikb2JsBridge
        from aikb_app.backend import Aikb2PreviewBackend
        (self.base / "a").mkdir()
        new_workspace.create(self.base / "a")
        back = Aikb2PreviewBackend(self.base / "a", pd.staging_dir(), pd.state_dir())
        back.computer = self.owner.computer
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        self.browse(Aikb2JsBridge(back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Assistants')).click()")
        self.until("Boolean(document.getElementById('harness-place'))")
        self.cdp.eval("(() => { const s = document.getElementById('harness-place'); s.value = 'Ubuntu-24.04'; s.dispatchEvent(new Event('change')) })()")
        self.until("Boolean(document.querySelector('[data-harness=\"claude-code\"] button'))")
        self.assertEqual(self.cdp.eval("document.activeElement.id"), "harness-place")
        self.cdp.eval("document.querySelector('[data-harness=\"claude-code\"] button').click()")
        self.until("Boolean(document.querySelector('.harness-panel details'))")
        self.cdp.eval("document.querySelector('.harness-panel details').open = true")
        self.see("/mnt/c/Users/Ann Lee", "harnesses")
        self.picture("wsl-apps")
        self.click("Add to Claude Code")
        self.see("Connected", "harnesses")
        self.until("Boolean(document.querySelector('[data-harness=claude-code] .harness-access[open] [data-assistant=claude-code]'))")
        self.assertIn("aikb", (self.home / ".claude.json").read_text())


for name in [n for n in dir(Wsl) if n.startswith("test_")]:
    setattr(Screen, name, None)


@unittest.skipUnless(os.name == "nt" and os.environ.get("AIKB_REAL_WSL"), "needs AIKB_REAL_WSL=1 on Windows")
class Real(unittest.TestCase):
    """In a home folder of its own inside the real WSL, which is removed again."""

    def test_connect_answer_and_remove(self):
        place = wh.places()[0]
        first = wh.WslComputer(place)
        home = first._sh("mktemp -d '/tmp/aikb it é.XXXX'\n")[1].decode().strip()
        self.assertTrue(home.startswith("/tmp/aikb it"), home)
        self.addCleanup(lambda: first._sh(f'rm -rf "{home}"\n'))
        starter = ["wsl.exe", "-d", place, "-e", "env", f"HOME={home}"]
        cli = os.environ["AIKB_REAL_WSL"]
        with patch.object(pd, "mcp_command", lambda who: [cli, "mcp", "--assistant", who]), patch.object(wh, "computer", lambda p: wh.WslComputer(p, starter)), \
                patch.dict(os.environ, {"AIKB_APP_HOME": tempfile.mkdtemp()}):
            there = wh.WslComputer(place, starter)
            there._sh(f"mkdir -p ~/.local/bin\nprintf '#!/bin/sh\\n' > ~/.local/bin/opencode\nchmod +x ~/.local/bin/opencode\n")
            owner = hs.HarnessOwner()
            shown = owner.harness_preview("opencode", place)
            self.assertIn("/mnt/", shown["snippet"], shown)
            self.assertEqual(owner.harness_connect("opencode", shown["token"], place)["status"], "ok")
            checked = owner.harness_check("opencode", place)
            self.assertEqual(checked["status"], "ok", checked)
            self.assertEqual(owner.harness_disconnect("opencode", place)["status"], "ok")
            print("\n[real WSL]", place, shown["file"], checked["message"])


if __name__ == "__main__":
    unittest.main()
