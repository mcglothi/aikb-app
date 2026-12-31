"""Instructions of AIKB 1.x that stopped working: finding them, taking them out and putting them back. Always in a throwaway home folder."""
import json
import os
import re
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import time
import timeit
import unittest
from unittest import mock

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import harnesses as hs, notes_sync, old_guides as og, platform_dirs, record_sync
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.legacy_guard import install as guard
import test_harnesses
import test_record_sync
import test_upgrade_window
import test_window
import test_wsl_harnesses

SECRET = "sk-" + "x" * 24
CLAUDE = """# Claude Code — Agent Instructions
**AIKB Root:** `${AIKB_ROOT}` (set per host)

## Startup (always load)
1. Load: `${AIKB_ROOT}/_agents/shared/core-min.md`

## Claude-specific runtime rules
- Compact keyword: `/compact`
- Optional continuity:
  - `python3 ${AIKB_ROOT}/_tools/memory-pipeline/runtime_cli.py wake-up --agent "Claude Code"`
- Session claim:
  - `python3 ${AIKB_ROOT}/_tools/memory-pipeline/runtime_cli.py claim-session --agent "Claude Code"`

## Compact triggers
- Subtask done

Before compact, run runtime capture decision summary.

## Mine
Always answer in French. é
@RTK.md
"""
CLAUDE_AFTER = CLAUDE.replace("""- Optional continuity:
  - `python3 ${AIKB_ROOT}/_tools/memory-pipeline/runtime_cli.py wake-up --agent "Claude Code"`
""", "").replace("Before compact, run runtime capture decision summary.\n", "")
CORE = "# Core\n- Be precise.\n- For durable memory, write via AIKB runtime capture/remember flows.\n- Use AIKB IM.\n"
CORE_AFTER = "# Core\n- Be precise.\n- Use AIKB IM.\n"


def kept(text):
    return og.without(text, og.find(text)[0])


class Find(unittest.TestCase):
    def test_whole_instructions(self):
        self.assertEqual(kept(CLAUDE), CLAUDE_AFTER)
        self.assertEqual(kept(CLAUDE_AFTER), CLAUDE_AFTER)
        self.assertEqual(kept(CLAUDE.replace("\n", "\r\n")), CLAUDE_AFTER.replace("\n", "\r\n"))

    def test_what_goes(self):
        for text, after in {
            "a\n\n## Template Sync\n`runtime_cli.py template-sync --auto-check` (weekly)\n\n## B\nb\n": "a\n\n\n## B\nb\n",
            "## A\nCommit:\n```bash\ngit -C ~/code/AIKB add . && git -C ~/code/AIKB commit -m x\n```\nb\n": "## A\nb\n",
            "7. Seven\n8. **Capture:** before a break:\n   ```bash\n   python3 /x/_tools/memory-pipeline/runtime_cli.py capture \\\n     --agent me \\\n     --type decision\n   ```\n9. Nine\n":
                "7. Seven\n9. Nine\n",
            "- one\n- `git -C ${AIKB_ROOT} push origin main`\n": "- one\n",
            "x\nMCP mode (no clone): server `github-aikb`, branch `main`\n": "x\n",
            "x\npython3 /a/_tools/memory-pipeline/dream_cycle.py\n": "x\n",
        }.items():
            with self.subTest(text):
                self.assertEqual(kept(text), after)

    def test_shipped_wrap_up_mind_meld_and_stop_hook(self):
        text = """1. `runtime_cli.py closeout --phrase "<phrase>"`
See `docs/mind-meld.md`. Load when asked about other agents or avoiding duplicate work.
```python
import json
from datetime import date
path = '{{LOCAL_PATH}}/_runtime/events/' + str(date.today()) + '.ndjson'
events = [json.loads(l) for l in open(path) if l.strip()]
```
3. `bash ${AIKB_ROOT}/_tools/memory-pipeline/aikb-session-stop.sh` (unless wrapper installed)
"""
        gone, others, mixed = og.find(text)
        self.assertIn("aikb_progress", gone[0])
        self.assertIn("aikb_mind_meld", gone[1])
        self.assertIn("aikb_mind_meld", gone[5])
        self.assertEqual(mixed, {5})
        self.assertEqual([row["line"] for row in others], [9])
        self.assertNotIn(8, gone)

    def test_what_stays(self):
        for text in (
            "git -C . add . && git commit\n", "git add .\ngit push\n", "Run ./sync-agents.sh now.\n", "Capture the screen at runtime.\n",
            "- `python3 ${AIKB_ROOT}/_tools/memory-pipeline/runtime_cli.py im peek`\n", "`bash x/aikb-session-stop.sh`\n",
            "Use `aikb_remember` for lasting facts.\n", "MCP servers: `github-aikb`, `fetch`, `my-own`\n", "Read `_index.md` first.\n",
            "Wrap it in a function that runs `wake-up` + `claim-session` first.\n",
            "Change the settings and run\n`./sync.sh`, so that folder stays\nthe only source.\n",  # half a sentence would be left
            "Always write tests.\n- Run `./sync.sh` after editing dotfiles.\n- Never call `create_or_update_file` on main.\n", "- `git -C ~/code/site push origin main`\n",
            "Notes on AIKB.\n- `git -C C:\\work\\site commit -m x`\n- `--summary` is required\n- Run `./sync.sh` after editing dotfiles.\n",  # named elsewhere in the file
            "Rules:\n- one\n", "```\n```\n", "```\nnever closed\n", "", "\n\n",
        ):
            with self.subTest(text):
                self.assertEqual(kept(text), text)

    def test_a_line_that_says_more_is_not_chosen(self):
        for line, more in {"- Always reply in Spanish; run `runtime_cli.py wake-up --agent claude` at startup.": True, "| Start | `runtime_cli.py wake-up` | Answer in Spanish |": True,
                           "- Run `runtime_cli.py wake-up`. Then always read my calendar.": True, "- **Capture:** `runtime_cli.py capture`": True, "- `runtime_cli.py capture`": False,
                           "- `python3 $AIKB_ROOT/_tools/memory-pipeline/runtime_cli.py wake-up --agent x`": False, "1. python3 ~/AIKB/_tools/memory-pipeline/runtime_cli.py wake-up --agent 'Me too'": False,
                           "- Always reply in Spanish and run `runtime_cli.py wake-up` at startup.": True, "- Run `runtime_cli.py capture`. Ask first.": True, "runtime_cli.py capture && pytest": True, **{f"- `python3 ${{AIKB_ROOT}}/_tools/memory-pipeline/runtime_cli.py wake-up --agent {name}`": True for name in ("claude;pytest", "claude&&pytest", "claude|tee", '"$(pytest)"', "claude\\\\;x")},
                           "- `python3 ${AIKB_ROOT}/_tools/memory-pipeline/runtime_cli.py wake-up --agent claude`": False, "- `python3 pytest;/x/_tools/memory-pipeline/runtime_cli.py wake-up --agent claude`": True,
                           "runtime_cli.py capture --summary x; pytest": True, "runtime_cli.py capture | tee log": True, "runtime_cli.py capture # and call Ann": True, "runtime_cli.py capture --summary \"$(pytest)\"": True,
                           "- Never commit without my yes, and `runtime_cli.py capture`": True, "Before compact, run runtime capture decision summary.": False,
                           "`runtime_cli.py template-sync --auto-check` (weekly) · Never `./sync.sh` without approval · After sync: downstream repos may need `./sync-agents.sh`": False}.items():
            with self.subTest(line):
                gone, _, mixed = og.find(line + "\n\nAIKB")
                self.assertEqual((set(gone), mixed), ({0}, {0} if more else set()))
                self.assertEqual([c["mixed"] for c in og._changes(line, gone, mixed)], [more])

    def test_what_1x_did_not_write_is_never_chosen(self):
        for text in ("- Run `./sync.sh` after editing dotfiles.\n", "```bash\nruntime_cli.py capture\n./sync.sh # update dotfiles\n```\n", "```\nruntime_cli.py capture && pytest\n```\n",
                     "## My rules\nAlways answer in Spanish and run:\n- `runtime_cli.py capture`\n"):
            with self.subTest(text):
                gone, _, mixed = og.find(text, own=True)
                self.assertTrue({i for i, line in enumerate(text.split("\n")) if any(w in line for w in ("dotfiles", "pytest", "Spanish", "My rules"))} <= mixed, (gone, mixed))
                self.assertLess(mixed, set(range(9)))
        gone, _, mixed = og.find("Before compact, run runtime capture decision summary.\n" + CORE, own=True)
        self.assertEqual(mixed, set())

    def test_a_command_over_several_lines_goes_or_stays_as_one(self):
        text = "Ask me, then runtime_cli.py capture \\\n  --type decision \\\n  --summary x\nKeep.\n"
        self.assertEqual([c["rows"] for c in og._changes(text, *og.find(text)[::2])], [[0, 1, 2]])
        for i in range(3):
            self.assertEqual(og.find(text, stay=[i])[0], {})
        for text in ("python3 $env:USERPROFILE/AIKB/_tools/memory-pipeline/runtime_cli.py capture `\n  --summary x\n", 'python3 \\\n  "$AIKB_ROOT/_tools/memory-pipeline/runtime_cli.py" capture\n'):
            text = "```\n" + text + "pytest\n```\n"
            self.assertEqual([c["rows"] for c in og._changes(text, *og.find(text)[::2])], [[1, 2]])
            self.assertEqual(kept(text), "```\npytest\n```\n")
        for text in ("pytest &&\n  runtime_cli.py capture --summary x\nnpm test\n", "if true; then\nruntime_cli.py capture\nfi\n", "pytest\nruntime_cli.py capture\n", "runtime_cli.py capture\npytest\n"):
            for block in ("```\n" + text + "```\n", "```\n" + text):
                gone, _, mixed = og.find(block)
                self.assertTrue(gone)
                self.assertEqual(set(gone), mixed, block)  # never part of a script
        for text in ("    if pytest; then\n        runtime_cli.py capture\n    fi\n", "- ```bash\n  if pytest; then\n      runtime_cli.py capture\n  fi\n  ```\n", "1. ~~~\n   pytest\n   runtime_cli.py capture\n   ~~~\n", "    cat >RUNBOOK.md <<'EOF'\n    ```sh\n    runtime_cli.py capture\n    ```\n    EOF\n", "    cat >RUNBOOK.md <<'EOF'\n    - Ask first.\n    - `runtime_cli.py capture`\n    EOF\n", "- Do:\n\n      cat <<E\n      - `runtime_cli.py capture`\n      E\n", "    steps:\n    - runtime_cli.py capture\n", "- Do:\n\n      steps:\n      - runtime_cli.py capture\n", "    echo '\n    ```\n    runtime_cli.py capture\n    ```'\n", "    x = '''\n    ```\n    runtime_cli.py capture\n    ```\n    '''\n",
                     "```\n$(./prepare)/runtime_cli.py capture\n```\n"):
            gone, _, mixed = og.find(text)
            self.assertEqual((bool(gone), set(gone)), (True, mixed), text)
        text = "cat <<E\nx\nE\n\n- `runtime_cli.py capture`\n"
        self.assertEqual((set(og.find(text)[0]), og.find(text)[2]), ({4}, set()))  # after it, all is as before
        for text in ("- Start:\n    - `runtime_cli.py capture`\n", "1. Start:\n   ```\n   runtime_cli.py capture\n   ```\n", "- A\n    - Start:\n        - `runtime_cli.py capture`\n"):
            gone, _, mixed = og.find(text)
            self.assertTrue(set(gone) - mixed, text)  # lists in lists are fine
        text = "- ```bash\n  runtime_cli.py capture\n  ```\nKeep.\n"
        self.assertEqual((kept(text), og.find(text)[2]), ("Keep.\n", set()))
        self.assertEqual(og.find("- `runtime_cli.py capture`\n  and then call Ann.\n")[2], {0})
        self.assertEqual(og.find("pytest &&\nruntime_cli.py capture\n")[2], {0, 1})
        self.assertEqual(og.find("- runtime_cli.py capture \\\n  --type decision \\\n  --summary x\n")[2], set())

    def test_nothing_of_a_script_is_chosen_however_it_is_written_down(self):
        commands = ("runtime_cli.py capture", "python3 $AIKB_ROOT/_tools/memory-pipeline/runtime_cli.py wake-up --agent claude", "python3 ~/AIKB/_tools/memory-pipeline/build_candidates.py",
                    "git -C ~/AIKB add . && git -C ~/AIKB push origin main")
        scripts = ("if pytest; then\n    {}\nfi", "pytest &&\n  {}\nnpm test", "{} &&\n  pytest", "{}; pytest", "pytest | {}", "for x in a b; do\n  {}\ndone", "{} \\\n  && pytest", "x=$({})", "( {} )", "trap '{}' EXIT",
                   "{} ||\n  exit 1", "pytest\n{}", "{} # and tell Ann", "sudo {}", "TOKEN=x {}", "{} > log.txt", "cat <<E\n{}\nE", "cat <<E\n- `{}`\nE", "cat <<E\n- Ask first.\n- `{}`\nE", "cat <<'E'\n\n- Example:\n    ```sh\n    {}\n    ```\n\nE", "cat <<-E\n\n- A\n  - `{}`\n\nE", "cat <<E\n\n- `{}`")
        def lead(text, rest, first=None):
            return "\n".join((first if first is not None and not i else rest) + line for i, line in enumerate(text.split("\n")))
        ways = (lambda t: f"```bash\n{t}\n```", lambda t: f"~~~\n{t}\n~~~", lambda t: f"````\n{t}\n````", lambda t: "```\n" + t, lambda t: lead(t, "    "), lambda t: lead(t, "\t"), lambda t: t,
                lambda t: "- Do:\n" + lead(f"```\n{t}\n```", "  "), lambda t: lead(f"```sh\n{t}\n```", "  ", "- "), lambda t: lead(f"```sh\n{t}\n```", "   ", "1. "), lambda t: lead(f"```\n{t}\n```", "> "),
                lambda t: lead(t, "> "), lambda t: f"<pre>\n{t}\n</pre>", lambda t: "- Do:\n\n" + lead(t, "      "), lambda t: lead(t, "  ", "- "))
        for command in commands:
            for script in scripts:
                for way in ways:
                    text = "AIKB\n\n" + way(script.format(command)) + "\n"
                    gone, _, mixed = og.find(text)
                    self.assertLessEqual(set(gone), mixed, text)

    def test_only_the_lines_that_were_shown_go(self):
        for text in ("Keep.\n\nruntime_cli.py capture\n\nTail.\n", "Keep.\r\n\r\nruntime_cli.py capture\r\n", "Keep.\n\nruntime_cli.py capture", "\ufeffruntime_cli.py capture\n\tx\n", "a\r\nruntime_cli.py capture\nb"):
            with self.subTest(text):
                self.assertEqual(kept(text), "".join(r for r in text.splitlines(True) if "capture" not in r))

    def test_lines_the_person_keeps(self):
        text = "## Start\nDo:\n- `runtime_cli.py wake-up`\n- `runtime_cli.py capture`\n"
        self.assertEqual(kept(text), "")
        self.assertEqual(og.without(text, og.find(text, stay={3})[0]), "## Start\nDo:\n- `runtime_cli.py capture`\n")

    def test_other_lines_are_only_shown(self):
        gone, others, _ = og.find("Read `_index.md` first.\nTea.\nMCP servers: `github-aikb`, `fetch`\n")
        self.assertEqual((gone, [o["line"] for o in others]), ({}, [1, 3]))

    def test_every_command_that_the_lock_refuses(self):
        for path in (*guard.SCRIPTS, "sync.sh", guard.MP + "aikb-nightly-backup.sh"):
            if not path.endswith("/doctor.py"):
                self.assertEqual(kept(f"a\npython3 /x/AIKB/{path} --now\n"), "a\n", path)

    def test_large_and_odd_files_take_no_time(self):
        speed = min(timeit.repeat(lambda: re.search("x*y", "x" * 20_000), number=1, repeat=3))
        limit = min(max(10, 100 * speed), 90)  # 10 s on a fast computer, more on one that searches text slowly
        for text in ("a:\n" * 20_000, "- a:\n" + "  - b:\n" * 20_000, "git -C /" + "a/" * 100_000, "```\n" * 20_000, "# a\n" * 20_000, "x " * 300_000,
                     "aikb\n" + "python3 " * 120_000, "aikb runtime_cli.py capture\n" + "/" * 1_000_000, "aikb runtime_cli.py capture\n" + ("/" * 999 + "\n") * 1000, "runtime_cli.py capture" + " --a" * 240 + " |", "aikb\n" + "MCP mode " * 100_000, "aikb\n" + " " * 900_000, "aikb\n" + ("python3 " * 120 + "\n") * 900, "aikb\n" + ("`a;b. " * 160 + "\n") * 900):
            start = time.monotonic()
            og.find(text), og._roots(text)
            self.assertLess(time.monotonic() - start, limit, text[:20])


class Base(test_harnesses.Base):
    def setUp(self):
        super().setUp()
        self.base = self.home.parent
        self.aikb = self.base / "aikb"
        (self.aikb / ".aikb").mkdir(parents=True)
        self.marker(self.aikb, dict(format_version=3, migrated_from_format=1, upgrade_base="x"))
        self.owner = Aikb2PreviewBackend.__new__(Aikb2PreviewBackend)
        self.owner.workspace_dir, self.owner.computer = self.aikb, hs.Computer(self.home)
        self.claude = self.put(self.home / ".claude/CLAUDE.md", CLAUDE)

    def marker(self, root, value):
        (root / ".aikb").mkdir(parents=True, exist_ok=True)
        (root / ".aikb/workspace.json").write_text(json.dumps(value))

    def put(self, path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(text.encode("utf-8"))
        return path

    def look(self):
        found = self.owner.guides_look()
        self.assertEqual(found["status"], "ok", found)
        return {f["id"]: f for f in found["files"]}

    def change(self, guide="claude-code-instructions", stay=()):
        return self.owner.guides_change(guide, self.look()[guide]["token"], None, stay)

    def back(self, guide="claude-code-instructions"):
        return self.owner.guides_put_back(guide)


class Files(Base):
    def test_look_change_and_put_back(self):
        if os.name != "nt":
            self.claude.chmod(0o640)
        found = self.look()["claude-code-instructions"]
        self.assertEqual((found["name"], found["file"], found["changed"], found["elsewhere"]), ("Claude Code", str(self.claude), False, None))
        self.assertEqual([c["line"] for c in found["changes"]], [9, 17])
        self.assertEqual(self.claude.read_text("utf-8"), CLAUDE)  # looking changes nothing
        self.assertEqual(self.change()["status"], "ok")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE_AFTER)
        if os.name != "nt":
            self.assertEqual(stat.S_IMODE(self.claude.stat().st_mode), 0o640)
            for file in (platform_dirs.state_dir() / "old-instructions").iterdir():
                self.assertEqual(stat.S_IMODE(file.stat().st_mode), 0o600)
        now = self.look()["claude-code-instructions"]
        self.assertEqual((now["changes"], now["changed"]), ([], True))
        self.assertEqual(self.back()["status"], "ok")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)
        self.assertEqual(self.back()["status"], "error")

    def test_every_app_and_the_aikb_itself(self):
        for path in (".codex/AGENTS.md", ".gemini/GEMINI.md", ".copilot/copilot-instructions.md", ".config/opencode/AGENTS.md", ".pi/agent/AGENTS.md", ".hermes/SOUL.md"):
            self.put(self.home / path, CLAUDE)
        for path in ("_agents/shared/core-min.md", "AGENTS.md", "docs/playbooks/x.md"):
            self.put(self.aikb / path, CORE)
        for path in ("_agents/registry.md", "_agents/README.md", "notes/mine.md", "docs/other.md"):  # not instructions
            self.put(self.aikb / path, CORE)
        found = self.look()
        self.assertEqual({i for i in found if i.startswith("aikb:")}, {"aikb:_agents/shared/core-min.md", "aikb:AGENTS.md", "aikb:docs/playbooks/x.md"})
        self.assertEqual({i for i in found if not i.startswith("aikb:")}, {h + "-instructions" for h in ("claude-code", "codex", "gemini-cli", "copilot-cli", "opencode", "pi", "hermes")})
        self.assertEqual(self.change("aikb:_agents/shared/core-min.md")["status"], "ok")
        self.assertEqual((self.aikb / "_agents/shared/core-min.md").read_text(), CORE_AFTER)
        self.assertEqual((self.aikb / "AGENTS.md").read_text(), CORE)
        self.assertEqual(self.owner.restart_hints()["waiting"], [])

    def test_a_file_that_changed_meanwhile_is_left_alone(self):
        token = self.look()["claude-code-instructions"]["token"]
        self.put(self.claude, CLAUDE + "New.\n")
        self.assertEqual(self.owner.guides_change("claude-code-instructions", token)["status"], "error")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE + "New.\n")
        self.assertEqual(self.change()["status"], "ok")
        self.put(self.claude, CLAUDE_AFTER + "Mine.\n")  # an edit elsewhere in the file stays
        self.assertTrue(self.look()["claude-code-instructions"]["changed"])
        self.assertEqual(self.back()["status"], "ok")
        self.assertIn("Mine.\n", self.claude.read_text("utf-8"))
        self.assertIn("runtime capture", self.claude.read_text("utf-8"))

    def test_restart_hint_when_own_guide_changes_or_is_put_back(self):
        self.assertEqual(self.change()["status"], "ok")
        pending = self.owner.restart_hints()["waiting"]
        self.assertEqual([row["id"] for row in pending], ["claude-code"])
        self.owner.restart_dismiss(pending)
        self.assertEqual(self.back()["status"], "ok")
        self.assertEqual([row["id"] for row in self.owner.restart_hints()["waiting"]], ["claude-code"])

    def test_put_back_after_edits(self):
        self.change()
        edited = CLAUDE_AFTER.replace("# Claude Code —", "# My Claude Code —") + "Mine.\n- `runtime_cli.py capture`\n"
        self.put(self.claude, edited)
        self.assertEqual(self.change()["status"], "ok")  # a second time
        self.assertEqual(self.claude.read_bytes().decode(), edited.replace("- `runtime_cli.py capture`\n", ""))
        self.assertEqual(self.back()["status"], "ok")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE.replace("# Claude Code —", "# My Claude Code —") + "Mine.\n- `runtime_cli.py capture`\n")
        self.assertFalse(self.look()["claude-code-instructions"]["changed"])

    def test_an_edit_in_the_same_place_is_left_alone_and_the_lines_are_shown(self):
        self.change()
        edited = CLAUDE_AFTER.replace("- Subtask done\n\n", "- Subtask over\nAsk me.\n")
        self.put(self.claude, edited)
        self.assertEqual(self.back()["status"], "error")
        self.assertEqual(self.claude.read_bytes().decode(), edited)
        self.assertIn("Before compact, run runtime capture decision summary.", self.look()["claude-code-instructions"]["taken"])

    def test_a_file_of_old_lines_only(self):
        self.put(self.claude, "runtime_cli.py capture\n")
        self.change()
        self.assertEqual(self.claude.read_bytes(), b"")
        self.assertTrue(self.look()["claude-code-instructions"]["changed"])
        self.assertEqual(self.back()["status"], "ok")
        self.assertEqual(self.claude.read_bytes(), b"runtime_cli.py capture\n")

    def test_the_person_keeps_a_line(self):
        self.assertEqual(self.change(stay=[16])["status"], "ok")
        self.assertIn("Before compact, run runtime capture", self.claude.read_text("utf-8"))
        self.assertNotIn("wake-up", self.claude.read_text("utf-8"))
        before = self.claude.read_bytes()
        self.assertEqual(self.change(stay=self.look()["claude-code-instructions"]["changes"][0]["rows"])["status"], "ok")
        self.assertEqual(self.claude.read_bytes(), before)
        self.back()
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)

    @unittest.skipIf(os.name == "nt", "links need rights there")
    def test_a_link_that_now_points_elsewhere(self):
        a, b = self.put(self.home / "a.md", CLAUDE), self.put(self.home / "b.md", CLAUDE)
        self.claude.unlink()
        self.claude.symlink_to(a)
        token = self.look()["claude-code-instructions"]["token"]
        self.claude.unlink()
        self.claude.symlink_to(b)
        self.assertEqual(self.owner.guides_change("claude-code-instructions", token)["status"], "error")
        self.claude.unlink()
        self.claude.symlink_to(a)
        self.assertEqual(self.change()["status"], "ok")
        self.put(b, CLAUDE_AFTER)
        self.claude.unlink()
        self.claude.symlink_to(b)
        self.assertEqual(self.back()["status"], "error")
        self.assertEqual((a.read_bytes().decode(), b.read_bytes().decode()), (CLAUDE_AFTER, CLAUDE_AFTER))
        self.assertEqual(self.owner.guides_all_back(), (0, [f"Claude Code ({os.path.realpath(a)})"]))  # and going back to 1.x says so

    def test_put_back_goes_to_the_start(self):
        self.change()
        with mock.patch.object(og, "RULES", ((og.re.compile("French"), "why", True),)):  # a newer AIKB finds more
            self.assertEqual(self.change()["status"], "ok")
        self.assertNotIn("French", self.claude.read_text("utf-8"))
        self.back()
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)

    def test_nothing_is_changed_without_a_way_back(self):
        token = self.look()["claude-code-instructions"]["token"]
        with mock.patch.object(og, "_keep", side_effect=OSError("disk full")):
            self.assertEqual(self.owner.guides_change("claude-code-instructions", token)["status"], "error")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)
        with mock.patch.object(og, "_save", side_effect=OSError("no")), mock.patch.object(hs, "_save", side_effect=OSError("no")):
            self.assertEqual(self.owner.guides_change("claude-code-instructions", token)["status"], "error")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)
        self.assertFalse(self.look()["claude-code-instructions"]["changed"])
        self.change()
        self.put(self.claude, CLAUDE_AFTER + "runtime_cli.py capture\n")
        token = self.look()["claude-code-instructions"]["token"]
        with mock.patch.object(hs, "_save", side_effect=OSError("disk full")):
            self.assertEqual(self.owner.guides_change("claude-code-instructions", token)["status"], "error")
        self.back()
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE + "runtime_cli.py capture\n")

    def test_only_after_an_upgrade(self):
        token = self.look()["claude-code-instructions"]["token"]
        for value in (dict(format_version=3), dict(format_version=1), [], dict(format_version=3, migrated_from_format=1)):
            self.marker(self.aikb, value)
            self.assertEqual(self.look(), {}, value)
            self.assertEqual(self.owner.guides_change("claude-code-instructions", token)["status"], "error")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)

    def test_another_aikb_that_still_runs_on_1x(self):
        other = self.home / "code/AIKB"
        (other / "_tools/memory-pipeline").mkdir(parents=True)
        for text in (CLAUDE.replace("${AIKB_ROOT}", "~/code/AIKB"), CLAUDE.replace("${AIKB_ROOT}", other.as_posix()), CLAUDE.replace("${AIKB_ROOT}", "$HOME/code/AIKB"), CLAUDE.replace("${AIKB_ROOT}", "${HOME}/code/AIKB"), CLAUDE.replace("${AIKB_ROOT}", "$env:USERPROFILE/code/AIKB"),
                     CLAUDE.replace("(set per host)", f"(set per host, e.g. `{other.as_posix()}`)")):
            self.put(self.claude, text)
            self.assertTrue(self.look()["claude-code-instructions"]["elsewhere"], text[:200])
        spaced = self.home / "AIKB old"
        (spaced / "_tools/memory-pipeline").mkdir(parents=True)
        self.put(self.claude, f'python3 "{spaced.as_posix()}/_tools/memory-pipeline/runtime_cli.py" capture\n')
        self.assertTrue(self.look()["claude-code-instructions"]["elsewhere"])
        self.put(self.claude, 'AIKB notes.\n\nRun `git -C "${HOME}/AIKB old" push origin main`\n\nruntime_cli.py capture\n')
        self.assertTrue(self.look()["claude-code-instructions"]["elsewhere"])
        self.put(self.claude, CLAUDE.replace("${AIKB_ROOT}", "~/code/AIKB"))
        self.marker(other, dict(format_version=3))
        self.assertIsNone(self.look()["claude-code-instructions"]["elsewhere"])
        shutil.rmtree(other)
        self.assertIsNone(self.look()["claude-code-instructions"]["elsewhere"])

    def test_going_back_to_1x(self):
        self.put(self.aikb / "AGENTS.md", CORE)
        self.put(self.home / ".codex/AGENTS.md", CLAUDE)
        for guide in ("claude-code-instructions", "aikb:AGENTS.md", "codex-instructions"):
            self.assertEqual(self.change(guide)["status"], "ok")
        self.put(self.home / ".codex/AGENTS.md", "All new.\n")
        self.marker(self.aikb, dict(format_version=1))
        self.assertEqual(self.owner.guides_all_back(), (2, ["Codex"]))
        self.assertEqual((self.claude.read_bytes().decode(), (self.aikb / "AGENTS.md").read_text()), (CLAUDE, CORE))
        self.assertEqual((self.home / ".codex/AGENTS.md").read_bytes().decode(), "All new.\n")
        self.assertEqual(self.owner.guides_all_back(), (0, ["Codex"]))

    def test_the_upgrade_page_puts_them_back(self):
        self.change()
        self.owner.staging_dir, self.owner.m1 = self.base / "staging", None
        with mock.patch.object(self.owner, "_run_worker", lambda work: (dict(status="went_back", message="Back."), None)), \
                mock.patch("aikb_app.upgrade_owner.AikbM1Service"):
            self.assertEqual(self.owner._upgrade_work(None)["instructions"], 1)
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)

    def test_sync_offers_the_changed_files(self):
        self.put(self.aikb / "AGENTS.md", CORE)
        test_record_sync.git(self.aikb, "init", "-q")
        test_record_sync.git(self.aikb, "add", ".")
        test_record_sync.git(self.aikb, "commit", "-q", "-m", "x")
        self.change("aikb:AGENTS.md")
        self.assertEqual(notes_sync._changes(record_sync._Repo(self.aikb))[0], {"AGENTS.md": "edited"})

    def test_files_it_cannot_read(self):
        for raw in (b"\xff\xfe runtime capture", b"runtime capture\n" * 100_000):
            self.claude.write_bytes(raw)
            self.assertEqual(self.look(), {})
        self.claude.unlink()
        self.claude.mkdir()
        self.assertEqual(self.look(), {})
        for wrong in ("aikb:../../x", "aikb:notes/a.md", "", None, "nope"):
            self.assertEqual(self.owner.guides_change(wrong, "")["status"], "error")
            self.assertEqual(self.owner.guides_put_back(wrong)["status"], "error")

    @unittest.skipIf(os.name == "nt", "links need rights there")
    def test_links(self):
        own = self.put(self.aikb / "_agents/claude-code.md", CLAUDE)
        self.claude.unlink()
        self.claude.symlink_to(own)
        self.assertEqual(set(self.look()), {"aikb:_agents/claude-code.md"})  # one file, shown once
        self.change("aikb:_agents/claude-code.md")
        self.assertEqual(own.read_bytes().decode(), CLAUDE_AFTER)
        self.assertTrue(self.claude.is_symlink())
        outside = self.put(self.home / "outside.md", CORE)
        (self.aikb / "_agents/evil.md").symlink_to(outside)  # a shared repository must not reach other files
        (self.aikb / "docs").mkdir()
        (self.aikb / "docs/playbooks").symlink_to(self.home)
        self.assertEqual([i for i in self.look() if "claude-code" not in i], [])
        self.assertEqual(outside.read_text(), CORE)


class OldSearch(Base):
    def server(self, name="aikb-search", root=None):
        root = root or self.aikb
        return {name: {"command": f"{root.as_posix()}/_tools/aikb-search/.venv/bin/python", "args": [f"{root.as_posix()}/_tools/aikb-search/server.py"]}}

    def shown(self, harness):
        return next(h["old_search"] for h in self.owner.harness_list()["harnesses"] if h["id"] == harness)

    def test_found_and_removed(self):
        other = {"bank": {"command": "bank", "env": {"KEY": SECRET}}}
        file = self.write("claude-desktop", json.dumps({"mcpServers": {**other, **self.server()}}))
        self.assertEqual(self.shown("claude-desktop"), "aikb-search")
        write = lambda servers: file.write_text(json.dumps({"mcpServers": {**other, **servers}}))
        write(self.server("second"))
        self.assertEqual(self.owner.harness_remove_old("claude-desktop", "aikb-search")["status"], "error")  # not the one that was shown
        self.assertIn("second", file.read_text())
        write(self.server())
        self.assertEqual(self.owner.harness_remove_old("claude-desktop", "aikb-search")["status"], "ok")
        self.assertEqual(json.loads(file.read_text())["mcpServers"], other)
        self.assertIsNone(self.shown("claude-desktop"))
        pending = self.owner.restart_hints()["waiting"]
        self.assertEqual([row["id"] for row in pending], ["claude-desktop"])
        self.owner.restart_dismiss(pending)
        self.owner.harness_remove_old("claude-desktop", "aikb-search")
        self.assertEqual(self.owner.restart_hints()["waiting"], [])

    def test_with_the_apps_own_command(self):
        self.write("claude-code", json.dumps({"mcpServers": self.server()}))
        ran = []
        with mock.patch.object(hs.Computer, "program", lambda self, h: "claude"), mock.patch.object(hs.Computer, "run", lambda self, h, args: ran.append(args)):
            self.assertEqual(self.owner.harness_remove_old("claude-code", "aikb-search")["status"], "error")  # it did nothing
        self.assertEqual(ran, [["mcp", "remove", "--scope", "user", "aikb-search"]])

    def test_not_someone_elses(self):
        other = self.home / "AIKB one"
        (other / "_tools/memory-pipeline").mkdir(parents=True)
        for servers in (self.server(root=other), {"--evil": self.server()["aikb-search"]}, {"x": {"command": "aikb"}}, {"x": {"command": "python3", "args": ["../old/_tools/aikb-search/server.py"]}}, {"aikb": self.server()["aikb-search"]}, {"x": 3}):
            self.write("claude-desktop", json.dumps({"mcpServers": servers}))
            self.assertIsNone(self.shown("claude-desktop"), servers)


@unittest.skipIf(os.name == "nt", "stands in for WSL")
class InWsl(test_wsl_harnesses.Wsl):
    def setUp(self):
        super().setUp()
        self.owner = Aikb2PreviewBackend.__new__(Aikb2PreviewBackend)
        self.owner.computer = hs.Computer(self.base / "windows")
        self.owner.workspace_dir = self.base / "aikb"
        Base.marker(self, self.owner.workspace_dir, dict(format_version=3, migrated_from_format=1, upgrade_base="x"))

    def test_look_change_and_put_back(self):
        file = Base.put(self, self.home / ".claude/CLAUDE.md", CLAUDE.replace("${AIKB_ROOT}", "~/AIKB one"))
        look = lambda: self.owner.guides_look(self.place)["files"]
        (self.home / "AIKB/_tools/memory-pipeline").mkdir(parents=True)
        Base.put(self, file, CLAUDE.replace("${AIKB_ROOT}", "~/AIKB"))
        self.assertEqual([(f["id"], f["elsewhere"]) for f in look()], [("claude-code-instructions", "~/AIKB")])
        Base.marker(self, self.home / "AIKB", dict(format_version=3))
        self.assertIsNone(look()[0]["elsewhere"])
        self.assertEqual(self.owner.guides_look()["files"], [])  # Windows has none
        self.assertEqual(self.owner.guides_change("claude-code-instructions", look()[0]["token"], self.place)["status"], "ok")
        self.assertEqual(file.read_bytes().decode(), CLAUDE_AFTER.replace("${AIKB_ROOT}", "~/AIKB"))
        self.assertEqual(self.owner.guides_all_back(), (1, []))
        self.assertEqual(file.read_bytes().decode(), CLAUDE.replace("${AIKB_ROOT}", "~/AIKB"))


for name in [n for n in dir(test_wsl_harnesses.Wsl) if n.startswith("test_") and n != "test_look_change_and_put_back"]:
    setattr(InWsl, name, None)


class Browser(test_upgrade_window.Browser, Base):
    __test__ = False


for name in [n for n in dir(Browser) if n.startswith("test_")]:
    setattr(Browser, name, None)


@unittest.skipUnless(test_window._find_chrome(), "no browser")
class Window(Browser):
    __test__ = True

    def until(self, what):
        for _ in range(600):
            if self.cdp.eval(what):
                return
            time.sleep(0.05)
        self.fail(what + "\n" + self.cdp.eval("document.body.innerText"))

    def test_one_click_takes_the_suggestions_and_one_undoes_them(self):
        self.put(self.aikb / "_agents/shared/core-min.md", CORE)
        mine = "\nAlways run `python3 ~/AIKB/_tools/memory-pipeline/runtime_cli.py capture` and water the plants.\n"
        self.claude.write_text(CLAUDE + mine, encoding="utf-8", newline="")
        before = {f: f.read_bytes() for f in (self.claude, self.aikb / "_agents/shared/core-min.md")}
        back = Aikb2PreviewBackend(self.aikb, self.home.parent / "staging", self.home.parent / "state")
        self.addCleanup(lambda: back.m1.note_warmup.close())
        back.computer = hs.Computer(self.home)
        kept = [c["text"] for f in back.guides_look()["files"] for c in f["changes"] if c["mixed"]]
        self.browse(Aikb2JsBridge(back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Assistants')).click()")
        self.until("Boolean(document.getElementById('guides-apply'))")
        self.picture("guides-simple-1")
        self.click("Use the suggested changes")
        self.until("Boolean(document.getElementById('guides-undo'))")
        self.picture("guides-simple-2")
        after = self.claude.read_text("utf-8")
        self.assertIn("water the plants", after)
        for text in kept:  # what may be the person's own is never part of the suggestion
            self.assertIn(text, after)
        self.assertEqual((self.aikb / "_agents/shared/core-min.md").read_text(), CORE_AFTER)
        self.assertEqual([c for f in back.guides_look()["files"] for c in f["changes"] if not c["mixed"]], [])
        self.click("Put the lines back")
        self.until("Boolean(document.getElementById('guides-apply'))")
        self.assertEqual({f: f.read_bytes() for f in before}, before)

    def test_one_button_removes_the_1x_search_from_every_app(self):
        self.write("claude-desktop", json.dumps({"mcpServers": OldSearch.server(self)}))
        old = {name: {"type": "local", "command": [one["command"], *one["args"]]} for name, one in OldSearch.server(self).items()}
        self.write("opencode", json.dumps({"mcp": old}))
        back = Aikb2PreviewBackend(self.aikb, self.home.parent / "staging", self.home.parent / "state")
        self.addCleanup(lambda: back.m1.note_warmup.close())
        back.computer = hs.Computer(self.home)
        self.browse(Aikb2JsBridge(back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Assistants')).click()")
        self.until("document.getElementById('old-search-all')?.textContent.includes('Claude Desktop') && document.getElementById('old-search-all').textContent.includes('OpenCode')")
        self.picture("old-search-all")
        self.click("Remove it from all of them")
        self.until("Boolean(document.getElementById('harnesses')) && !document.getElementById('old-search-all') && !document.querySelector('.old-search')")
        self.assertEqual([h["id"] for h in back.harness_list()["harnesses"] if h["old_search"]], [])

    def test_the_person_sees_every_line_first(self):
        self.put(self.aikb / "_agents/shared/core-min.md", CORE)
        self.put(self.aikb / "AGENTS.md", CORE + "- Read `_index.md` first.\n")
        self.write("claude-desktop", json.dumps({"mcpServers": OldSearch.server(self)}))
        back = Aikb2PreviewBackend(self.aikb, self.home.parent / "staging", self.home.parent / "state")
        self.addCleanup(lambda: back.m1.note_warmup.close())
        back.computer = hs.Computer(self.home)
        hints = back.restart_hints  # on a slow computer: the next click must count all the same
        back.restart_hints = lambda: (time.sleep(.7), hints())[1]
        self.browse(Aikb2JsBridge(back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Assistants')).click()")
        self.until("Boolean(document.getElementById('guides-apply'))")
        self.picture("old-guides-1")
        self.assertFalse(self.cdp.eval("Boolean(document.querySelector('#old-guides [data-guide]'))"))  # the details only when asked for
        self.click("Review the details")
        press = lambda label: self.cdp.eval(f"document.querySelector('button[aria-label={json.dumps(label)}]').click()")
        press("Look at them: Claude Code")
        self.until("document.querySelectorAll('#old-guides pre.gone').length === 2")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)
        self.picture("old-guides-2")
        go = "[...document.querySelectorAll('#old-guides button')].find(b => b.textContent === 'Take these lines out')"
        for box in ("[0]", "[1]"):
            self.cdp.eval(f"document.querySelectorAll('.guide-pick input'){box}.click()")
        self.assertTrue(self.cdp.eval(go + ".disabled"))  # nothing chosen
        self.cdp.eval("document.querySelectorAll('.guide-pick input')[1].click()")
        self.picture("old-guides-2b")
        self.click("Take these lines out")
        self.until("Boolean(document.querySelector('button[aria-label=\"Put back: Claude Code\"]'))")
        self.assertIn("wake-up", self.claude.read_text("utf-8"))
        press("Look at them: Claude Code")
        self.until("document.querySelectorAll('#old-guides pre.gone').length === 1")
        self.click("Take these lines out")
        self.until("Boolean(document.querySelector('button[aria-label=\"What changed: Claude Code\"]'))")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE_AFTER)
        press("What changed: Claude Code")
        self.until("Boolean(document.querySelector('#old-guides details'))")
        self.cdp.eval("document.querySelector('#old-guides details').open = true")
        self.picture("old-guides-2c")
        press("Look at them: Your AIKB")
        self.until("document.querySelectorAll('#old-guides pre.gone').length === 2")
        self.picture("old-guides-3")
        self.click("Take these lines out")
        self.until("Boolean(document.querySelector('button[aria-label=\"Put back: Your AIKB\"]'))")
        self.assertEqual((self.aikb / "_agents/shared/core-min.md").read_text(), CORE_AFTER)
        press("Put back: Claude Code")
        self.until("Boolean(document.querySelector('button[aria-label=\"Look at them: Claude Code\"]'))")
        self.assertEqual(self.claude.read_bytes().decode(), CLAUDE)
        press("Remove it Claude Desktop")
        self.until("!document.querySelector('.old-search')")
        self.picture("old-guides-4")


del Browser, name
