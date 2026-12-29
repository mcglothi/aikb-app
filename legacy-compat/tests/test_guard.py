"""Tests run against throwaway copies of the 1.x tools; the source checkout is only read.

AIKB_1X_SOURCE selects the 1.x checkout to copy (default ~/code/AIKB). External git
is replaced by a logging shim, so no commit, push or network call can happen.
Standard library only.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))
import aikb_legacy_guard as guard  # noqa: E402
import install  # noqa: E402

SOURCE = Path(os.environ.get("AIKB_1X_SOURCE", Path.home() / "code" / "AIKB"))
HAVE_SOURCE = (SOURCE / install.RUNTIME).is_file()
TOOL_DIRS = ["_tools/memory-pipeline", "_tools/aikb-search", "_tools/runtime",
             "_tools/idea-shortlist", "_tools/aikb-links"]
TOOL_FILES = ["_tools/drift-check.py", "_tools/health-check.py", "sync.sh"]

MARKERS = {  # name: (file content, expected read-only)
    "absent": (None, False),
    "v1": ('{"format_version": 1}', False),
    "v2": ('{"format": "aikb.workspace/2", "format_version": 2}', True),
    "v2_format_only": ('{"format": "aikb.workspace/2"}', True),
    "v3": ('{"format_version": 3, "workspace_id": "x"}', True),
    "v99": ('{"format_version": 99}', True),
    "string": ('{"format_version": "1"}', True),
    "bool": ('{"format_version": true}', True),
    "no_version": ("{}", True),
    "list": ("[1]", True),
    "garbage": ("<<<<<<< HEAD", True),
    "empty": ("", True),
}

CAPTURE = ("capture", "--agent", "t", "--session-id", "s", "--type", "observation",
           "--project", "general", "--summary", "synthetic")
RUNTIME_WRITES = [
    CAPTURE,
    ("claim-session", "--agent", "t", "--repo", "r", "--scope", "s", "--task", "x"),
    ("release-session", "--agent", "t"),
    ("closeout", "--agent", "t", "--session-id", "s", "--phrase", "p", "--note", "n"),
    ("im", "send", "--from", "Claude Code", "--to", "Claude Code", "--summary", "s", "--body", "b"),
    ("im", "gc"),
    ("idea", "add", "--source", "t", "--text", "x"),
    ("focus", "clear"),
    ("template-sync",),
]
RUNTIME_SHARED = [a for a in RUNTIME_WRITES if a[0] in guard.RUNTIME_SHARED]
RUNTIME_READS = [
    ("status",), ("hud",), ("prompt",), ("wake-up", "--agent", "Claude Code"),
    ("im", "peek", "--agent", "Claude Code", "--mark-seen"), ("idea", "list"), ("focus", "show"),
]

ACTIVE = ("# Active\n\nuser edit\n\n| Agent | Host | Repo | Scope | Task | Last Write | Mode |\n"
          "|---|---|---|---|---|---|---|\n")

# Fake git. With FAKE_UPGRADE set, the push is rejected and the following
# pull --rebase delivers a 2.0 marker.
FAKE_GIT = r"""#!/bin/sh
echo "$@" >> "$FAKE_GIT_LOG"
case "$*" in
  *"status --porcelain -b"*) echo "## main...origin/main [ahead 1]";;
  *"status --porcelain"*) echo " M _agents/active.md";;
  *"branch --show-current"*) echo main;;
  *"pull --rebase"*)
    if [ -n "$FAKE_UPGRADE" ]; then
      mkdir -p "$FAKE_UPGRADE/.aikb"
      echo '{"format_version": 2}' > "$FAKE_UPGRADE/.aikb/workspace.json"
    fi;;
  *push*) if [ -n "$FAKE_UPGRADE" ]; then exit 1; fi;;
esac
exit 0
"""

# Runs the patched MCP server with its third-party imports stubbed.
STUB = r"""
import sys, types, json, runpy, pathlib
class FastMCP:
    def __init__(self, *a, **k): pass
    def tool(self, *a, **k): return lambda f: f
    def run(self): pass
def module(name, **attrs):
    m = types.ModuleType(name); m.__dict__.update(attrs); sys.modules[name] = m
class Redaction:
    def __init__(self, t): self.text, self.redactions = t, []
module("fastmcp", FastMCP=FastMCP)
module("yaml", safe_load=json.loads, safe_dump=lambda *a, **k: "[]", YAMLError=ValueError)
module("indexer", DB_PATH=pathlib.Path(sys.argv[1]), build_index=lambda **k: None)
module("redaction", redact_text=Redaction)
ROWS = [{"file": f} for f in (
    "work/projects/alpha.md", "work/projects/beta.md", "private/diary.md", "_index.md",
    "work/_history/x.md", "work/claims.md", "work/gone.md")]
module("search", search=lambda *a, **k: list(ROWS),
       format_results=lambda rows, **k: "READ-OK " + ",".join(r["file"] for r in rows),
       relationship_query=lambda q: False, intent_routing_enabled=lambda: False)
module("code_search", code_search=lambda q: [], format_code_results=lambda r: "")
s = runpy.run_path(sys.argv[1])
print(json.dumps({
    "remember": s["aikb_remember"]("x", "general"),
    "forget": s["aikb_forget"]("_state.yaml", "r"),
    "feedback": s["aikb_feedback"]("_state.yaml", "stale"),
    "handoff": s["aikb_handoff_send"]("Claude Code", "s", "b"),
    "claim": s["aikb_session_claim"]("r", "s", "t"),
    "release": s["aikb_session_release"](),
    "closeout": s["aikb_session_closeout"](),
    "search": s["aikb_search"]("q"),
    "startup": s["aikb_startup_context"](),
}))
"""


def mark(root: Path, name: str) -> None:
    text = MARKERS[name][0]
    marker = root / ".aikb" / "workspace.json"
    if text is None:
        marker.unlink(missing_ok=True)
        return
    marker.parent.mkdir(exist_ok=True)
    marker.write_text(text)


def copy_tools(root: Path) -> None:
    for rel in TOOL_DIRS:
        if not (SOURCE / rel).exists():  # the public template has fewer tools
            continue
        shutil.copytree(SOURCE / rel, root / rel, ignore=shutil.ignore_patterns(
            ".venv", "__pycache__", "*.db", "*.log", "node_modules"))
    for rel in TOOL_FILES:
        if not (SOURCE / rel).exists():  # the public template has fewer tools
            continue
        shutil.copy2(SOURCE / rel, root / rel)


def quiet_install(args) -> int:
    sink = io.StringIO()
    with contextlib.redirect_stdout(sink), contextlib.redirect_stderr(sink):
        return install.main(args)


def tree(root: Path) -> dict:
    return {str(p.relative_to(root)): p.read_bytes() if p.is_file() else None
            for p in root.rglob("*") if "__pycache__" not in p.parts}


class Temp(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()


class GuardUnit(Temp):
    def test_marker_states(self):
        for name, (_, locked) in MARKERS.items():
            with self.subTest(name):
                mark(self.tmp, name)
                self.assertIs(guard.locked_reason(self.tmp) is not None, locked)

    def test_odd_markers_fail_closed(self):
        (self.tmp / ".aikb").write_text("not a directory")
        self.assertTrue(guard.locked_reason(self.tmp))
        (self.tmp / ".aikb").unlink()
        (self.tmp / ".aikb").mkdir()
        (self.tmp / ".aikb" / "workspace.json").symlink_to(self.tmp / "missing")
        self.assertTrue(guard.locked_reason(self.tmp))

    def test_git_classification(self):
        for command, expected in [
            ("push origin HEAD", True), ("-C /x commit -m m", True),
            ("-c core.hooksPath=/dev/null commit", True), ("pull --rebase --autostash", True),
            ("pull --ff-only origin main", False), ("rebase --abort", False), ("add -A .", True),
            ("commit-tree abc", True), ("status --porcelain", False), ("diff --cached", False),
            ("fetch origin", False),
        ]:
            with self.subTest(command):
                self.assertIs(guard.git_writes(command.split()), expected)


@unittest.skipUnless(HAVE_SOURCE, f"no 1.x source at {SOURCE}")
class Copies(Temp):
    """A guarded synthetic workspace (copy of the real tools) with a logging fake git."""

    def setUp(self):
        super().setUp()
        root = self.ws = self.tmp / "ws"
        copy_tools(root)
        self.assertEqual(quiet_install(["--root", str(root), "--apply"]), 0)
        (root / ".git").mkdir()
        (root / "_agents").mkdir()
        (root / "_agents" / "active.md").write_text(ACTIVE)
        (root / "_state.yaml").write_text("pending: []\n")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text(FAKE_GIT)
        (bin_dir / "git").chmod(0o755)
        (self.tmp / "home").mkdir()
        stubs = self.tmp / "stubs"  # PyYAML is a 1.x dependency this interpreter may lack
        stubs.mkdir()
        if importlib.util.find_spec("yaml") is None:
            (stubs / "yaml.py").write_text("def safe_load(*a):\n    return {}\n")
        env = mock.patch.dict(os.environ, {
            "PYTHONPATH": str(stubs),
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(self.tmp / "home"), "AIKB_ROOT": str(root), "PY_BIN": sys.executable,
            "FAKE_GIT_LOG": str(self.tmp / "git.log"), "PYTHONDONTWRITEBYTECODE": "1"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("AIKB_AGENT", "GROK_SESSION_ID", "GROK_HOOK_EVENT", "FAKE_UPGRADE"):
            os.environ.pop(name, None)

    def run_in_ws(self, *command, stdin=""):
        return subprocess.run([str(c) for c in command], cwd=self.ws, input=stdin, text=True,
                              capture_output=True, timeout=120)

    def cli(self, *args):
        return self.run_in_ws(sys.executable, self.ws / install.RUNTIME, *args)

    def stop_hook(self, *args):
        return self.run_in_ws("bash", self.ws / install.MP / "aikb-session-stop.sh", *args,
                              stdin="{}\n")

    def git_calls(self) -> list:
        log = self.tmp / "git.log"
        return log.read_text().splitlines() if log.exists() else []

    def git_write_calls(self, calls=None) -> list:
        calls = self.git_calls() if calls is None else calls
        return [c for c in calls if guard.git_writes(c.split())]

    def mcp(self) -> dict:
        result = self.run_in_ws(sys.executable, "-c", STUB, self.ws / install.SERVER)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)


class Runtime(Copies):
    def test_writes_refused(self):
        for marker in ("v2", "v99", "garbage"):
            mark(self.ws, marker)
            before = tree(self.ws)
            for args in RUNTIME_WRITES:
                with self.subTest(marker=marker, command=args[:2]):
                    result = self.cli(*args)
                    self.assertEqual(result.returncode, 3, result.stderr)
                    self.assertIn("Refused", result.stderr)
                    self.assertEqual(tree(self.ws), before)

    def test_writes_still_work_on_1x(self):
        for marker in ("absent", "v1"):
            with self.subTest(marker):
                mark(self.ws, marker)
                result = self.cli("claim-session", "--agent", "t", "--repo", "r",
                                  "--scope", "s", "--task", "x")
                self.assertEqual(result.returncode, 0, result.stderr)
                active = (self.ws / "_agents" / "active.md").read_text()
                self.assertIn("user edit", active)
                self.assertIn("| t |", active)

    def test_reads_work_and_write_nothing(self):
        mark(self.ws, "v2")
        before = tree(self.ws)
        for args in RUNTIME_READS:
            with self.subTest(args[:2]):
                result = self.cli(*args)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(tree(self.ws), before)


    def test_upgraded_workspace_keeps_messages_and_locks_notes(self):
        mark(self.ws, "v3")
        self.assertEqual(len(RUNTIME_SHARED), 6)
        for args in RUNTIME_WRITES:
            with self.subTest(args[:2]):
                before = tree(self.ws)
                result = self.cli(*args)
                if args in RUNTIME_SHARED:
                    self.assertEqual(result.returncode, 0, result.stderr)
                else:
                    self.assertEqual(result.returncode, 3, result.stdout)
                    self.assertIn("Install AIKB 2.0", result.stderr)
                    self.assertEqual(tree(self.ws), before)
        self.assertIn('"body": "b"', (self.ws / "_runtime/im/inbox/claude-code.ndjson").read_text())
        for args in RUNTIME_READS:
            with self.subTest(args[:2]):
                self.assertEqual(self.cli(*args).returncode, 0)


class Scripts(Copies):
    def test_every_script_refuses(self):
        mark(self.ws, "v2")
        before = tree(self.ws)
        present = [r for r in install.SCRIPTS + install.MODULES if (self.ws / r).is_file()]
        self.assertGreater(len(present), 15)  # the public template has 19
        for rel in present:
            with self.subTest(rel):
                result = self.run_in_ws(sys.executable, self.ws / rel)
                self.assertEqual(result.returncode, 3, result.stdout + result.stderr)
                self.assertEqual(tree(self.ws), before)

    def test_write_gateway_checks_its_root_argument(self):
        other = self.tmp / "other"
        other.mkdir()
        mark(other, "v2")
        result = self.run_in_ws(sys.executable, self.ws / install.MP / "write_gateway.py",
                                "--root", other)
        self.assertEqual(result.returncode, 3, result.stderr)


class Shell(Copies):
    def test_entry_points_write_nothing(self):
        payload = json.dumps({"session_id": "s", "hook_event_name": "SessionEnd"}) + "\n"
        for marker in ("v2", "garbage"):
            mark(self.ws, marker)
            before = tree(self.ws)
            present = [r for r in install.SHELL if (SOURCE / r).is_file()]
            self.assertTrue(present)
            for rel in present:
                with self.subTest(marker=marker, script=rel):
                    result = self.run_in_ws("bash", self.ws / rel, stdin=payload)
                    self.assertEqual(result.returncode, install.SHELL[rel][3], result.stderr)
                    self.assertIn("nothing written", result.stderr)
                    self.assertEqual(tree(self.ws), before)
                    self.assertEqual(self.git_calls(), [])

    def test_missing_guard_fails_closed(self):
        mark(self.ws, "v1")
        (self.ws / install.GUARD_REL).unlink()
        before = tree(self.ws)
        self.assertNotEqual(self.cli(*CAPTURE).returncode, 0)
        stop = self.stop_hook()
        self.assertEqual(stop.returncode, 0)
        self.assertIn("nothing written", stop.stderr)
        self.assertEqual(tree(self.ws), before)

    def test_stop_hook_unchanged_on_1x(self):
        result = self.stop_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(any("push" in c for c in self.git_write_calls()), self.git_calls())
        self.assertTrue(list((self.ws / "_runtime" / "events").glob("*.ndjson")))

    def test_stop_hook_stops_writing_git_when_pull_delivers_2_0(self):
        os.environ["FAKE_UPGRADE"] = str(self.ws)
        result = self.stop_hook("--turn")
        calls = self.git_calls()
        pulled = next(i for i, c in enumerate(calls) if "pull --rebase" in c)
        self.assertEqual(self.git_write_calls(calls[pulled + 1:]), [])
        self.assertEqual(result.returncode, 1)

    def test_python_git_writes_recheck_midrun(self):
        with mock.patch.object(subprocess, "Popen", subprocess.Popen):
            guard.guard_subprocess_git(self.ws)
            subprocess.run(["git", "commit", "-m", "ok"], check=True)
            mark(self.ws, "v2")
            with self.assertRaises(PermissionError):
                subprocess.run(["git", "push"])
            subprocess.run(["git", "status"], check=True)
        self.assertFalse(any("push" in c for c in self.git_calls()))


class Mcp(Copies):
    MIGRATED = '{"format_version": 2, "migrated_from_format": 1}'

    def setUp(self):
        super().setUp()
        os.environ.pop("AIKB_MCP_ASSISTANT", None)
        for rel in ("work/projects/alpha.md", "work/projects/beta.md", "private/diary.md",
                    "_index.md", "work/_history/x.md", "work/claims.md"):
            (self.ws / rel).parent.mkdir(parents=True, exist_ok=True)
            (self.ws / rel).write_text("<!-- aikb:claim=1 -->" if "claims" in rel else "note")
        (self.ws / ".aikb").mkdir()
        (self.ws / ".aikb" / "workspace.json").write_text(self.MIGRATED)

    def grant(self, assistant="claude-code", **fields):
        entry = {"mode": "read-only", "domains": ["work"], **fields}
        (self.ws / ".aikb" / "grants.json").write_text(
            json.dumps({"format": "aikb.grants/1", "assistants": {assistant: entry}}))
        os.environ["AIKB_MCP_ASSISTANT"] = "claude-code"

    def test_writes_refused_and_nothing_written(self):
        self.grant()
        before = tree(self.ws)
        answers = self.mcp()
        del answers["search"]
        for name, answer in answers.items():
            self.assertTrue(answer.startswith("Refused: "), (name, answer))
        self.assertEqual(tree(self.ws), before)

    def test_even_granted_search_requires_2x_connector(self):
        self.grant()
        self.assertTrue(self.mcp()["search"].startswith("Refused: "))
        self.grant(projects=["alpha"])
        self.assertTrue(self.mcp()["search"].startswith("Refused: "))

    def test_search_refused_without_a_valid_grant(self):
        grants = self.ws / ".aikb" / "grants.json"
        cases = {
            "no grants file": lambda: os.environ.update(AIKB_MCP_ASSISTANT="claude-code"),
            "malformed": lambda: (self.grant(), grants.write_text("{")),
            "wrong format": lambda: (self.grant(), grants.write_text("{}")),
            "other assistant": lambda: self.grant("codex"),
            "mode none": lambda: self.grant(mode="none"),
            "paused": lambda: self.grant(paused=True),
            "no identity": lambda: (self.grant(), os.environ.pop("AIKB_MCP_ASSISTANT")),
            "not migrated": lambda: (self.grant(), mark(self.ws, "v2")),
            "newer format": lambda: (self.grant(), mark(self.ws, "v99")),
        }
        for name, arrange in cases.items():
            with self.subTest(name):
                grants.unlink(missing_ok=True)
                os.environ.pop("AIKB_MCP_ASSISTANT", None)
                (self.ws / ".aikb" / "workspace.json").write_text(self.MIGRATED)
                arrange()
                self.assertTrue(self.mcp()["search"].startswith("Refused: "))

    def test_upgraded_workspace(self):
        """Another computer on 1.x still reads. Where 2.0 access rules exist, 1.x does not go around them."""
        mark(self.ws, "v3")
        answers = self.mcp()
        self.assertIn("work/projects/alpha.md", answers["search"])
        for name in ("search", "startup", "handoff", "claim", "release", "closeout"):
            self.assertFalse(answers[name].startswith("Refused: "), (name, answers[name]))
        for name in ("remember", "forget", "feedback"):
            self.assertTrue(answers[name].startswith("Refused: "), (name, answers[name]))
        self.grant()
        answers = self.mcp()
        for name in ("search", "startup"):
            self.assertIn("access rules", answers[name])
        self.assertFalse(answers["handoff"].startswith("Refused: "))

    def test_1x_needs_no_grant(self):
        mark(self.ws, "v1")
        answers = self.mcp()
        self.assertTrue(answers["remember"].startswith("Remembered:"))
        self.assertIn("private/diary.md", answers["search"])


class RealGit(Copies):
    """The session-stop hooks on an upgraded workspace, with a real Git and a local remote."""

    def setUp(self):
        super().setUp()
        os.environ["PATH"] = os.environ["PATH"].split(os.pathsep, 1)[1]  # without the fake git
        os.environ.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", GIT_AUTHOR_NAME="t", GIT_COMMITTER_NAME="t",
                          GIT_AUTHOR_EMAIL="t@example.invalid", GIT_COMMITTER_EMAIL="t@example.invalid")
        (self.ws / ".git").rmdir()
        mark(self.ws, "v3")
        (self.ws / "note.md").write_text("one\n")
        (self.ws / ".gitignore").write_text("__pycache__/\n_runtime/maintenance/*.log\n")
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "start")
        self.git("clone", "-q", "--bare", ".", self.tmp / "remote.git")
        self.git("remote", "add", "origin", self.tmp / "remote.git")
        self.git("fetch", "-q")
        self.git("branch", "-q", "-u", "origin/main")

    def git(self, *args, at=None):
        return subprocess.run(["git", *map(str, args)], cwd=at or self.ws, check=True, capture_output=True, text=True).stdout

    def sent(self):
        return self.git("diff", "--name-only", "origin/main~1", "origin/main").split() if self.git("rev-list", "--count", "origin/main").strip() != "1" else []

    def test_stop_hook_shares_messages_and_never_notes(self):
        self.assertEqual(self.cli("im", "send", "--from", "A", "--to", "B", "--summary", "s", "--body", "hello").returncode, 0)
        (self.ws / "note.md").write_text("changed\n")
        result = self.stop_hook()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("_runtime/im/inbox/b.ndjson", self.sent())
        self.assertTrue(all(guard._is_shared(p) for p in self.sent()), self.sent())
        self.assertEqual(self.git("show", "origin/main:note.md"), "one\n")
        self.assertEqual((self.ws / "note.md").read_text(), "changed\n")

    def test_messages_from_another_computer_meet(self):
        other = self.tmp / "other"
        self.git("clone", "-q", self.tmp / "remote.git", other)
        (other / "note.md").write_text("from 2.0\n")
        self.git("commit", "-qam", "note", at=other)
        self.git("push", "-q", "origin", "main", at=other)
        self.cli("im", "send", "--from", "A", "--to", "B", "--summary", "s", "--body", "hello")
        self.assertEqual(self.stop_hook().returncode, 0)
        self.assertEqual((self.ws / "note.md").read_text(), "from 2.0\n")
        self.git("pull", "-q", at=other)
        self.assertIn("hello", (other / "_runtime/im/inbox/b.ndjson").read_text())

    def test_a_note_that_was_never_sent_stays_here(self):
        (self.ws / "note.md").write_text("mine\n")
        self.git("commit", "-qam", "my own")
        self.cli("im", "send", "--from", "A", "--to", "B", "--summary", "s", "--body", "hello")
        self.stop_hook()
        self.git("fetch", "-q")
        self.assertEqual(self.git("show", "origin/main:note.md"), "one\n")
        self.assertEqual((self.ws / "note.md").read_text(), "mine\n")

    def test_a_hook_cannot_slip_a_note_in(self):
        hook = self.ws / ".git/hooks/pre-commit"
        hook.write_text("#!/bin/sh\ngit add note.md\n")
        hook.chmod(0o755)
        (self.ws / "note.md").write_text("mine\n")
        self.cli("im", "send", "--from", "A", "--to", "B", "--summary", "s", "--body", "hello")
        self.stop_hook()
        self.git("fetch", "-q")
        self.assertEqual(self.git("show", "origin/main:note.md"), "one\n")

    def test_an_unsaved_note_never_gets_conflict_marks(self):
        other = self.tmp / "other"
        self.git("clone", "-q", self.tmp / "remote.git", other)
        (other / "note.md").write_text("theirs\n")
        self.git("commit", "-qam", "note", at=other)
        self.git("push", "-q", "origin", "main", at=other)
        (self.ws / "note.md").write_text("mine\n")
        self.cli("im", "send", "--from", "A", "--to", "B", "--summary", "s", "--body", "hello")
        self.stop_hook()
        self.assertEqual((self.ws / "note.md").read_text(), "mine\n")
        self.assertEqual(self.git("stash", "list"), "")

    def test_another_branch_is_not_uploaded(self):
        (self.ws / "note.md").write_text("mine\n")
        self.git("commit", "-qam", "my own")
        self.git("checkout", "-q", "-b", "clean", "origin/main")
        with unittest.mock.patch.dict(os.environ, {"AIKB_GUARD_SHARED": "1"}):
            for ref in ("main", "HEAD"):
                self.assertEqual(self.run_in_ws(sys.executable, self.ws / install.GUARD_REL, "git-check", self.ws, "push", "origin", ref).returncode, 3)

    def test_messages_that_disagree_leave_an_unsaved_note_alone(self):
        other = self.tmp / "other"
        self.git("clone", "-q", self.tmp / "remote.git", other)
        for at, text in ((other, "theirs"), (self.ws, "ours")):
            (at / "_runtime").mkdir(exist_ok=True)
            (at / "_runtime/same.md").write_text(text)
        self.git("add", "_runtime/same.md", at=other)
        self.git("commit", "-qm", "message", at=other)
        self.git("push", "-q", "origin", "main", at=other)
        (self.ws / "note.md").write_text("mine\n")
        self.stop_hook()
        self.assertEqual((self.ws / "note.md").read_text(), "mine\n")
        self.assertEqual(self.git("stash", "list"), "")

    def test_briefing_follows_the_access_rules(self):
        self.assertEqual(self.cli("wake-up", "--agent", "Claude Code").returncode, 0)
        (self.ws / ".aikb/grants.json").write_text("{}")
        done = self.cli("wake-up", "--agent", "Claude Code")
        self.assertEqual(done.returncode, 3)
        self.assertIn("access rules", done.stderr)
        self.assertNotIn("Reading", guard.refusal(self.ws))

    def test_staged_notes_are_not_committed(self):
        (self.ws / "note.md").write_text("staged\n")
        self.git("add", "note.md")
        self.cli("im", "send", "--from", "A", "--to", "B", "--summary", "s", "--body", "hello")
        self.assertEqual(self.stop_hook().returncode, 1)
        self.assertEqual(self.git("rev-list", "--count", "HEAD").strip(), "1")

    def test_only_these_git_commands_pass(self):
        os.environ["AIKB_GUARD_SHARED"] = "1"
        for command, code in [("add -A", 3), ("add .", 3), ("add note.md", 3), ("add -- _runtime/../note.md", 3), ("add -f _runtime/x", 3),
                              ("add -- _runtime/ _agents/active.md :(exclude)_runtime/dreams", 0), ("commit -am x", 3), ("commit -m x", 3),
                              ("push --force origin HEAD", 3), ("push origin HEAD", 0), ("pull", 3), ("pull --rebase --autostash", 0),
                              ("reset --hard", 3), ("status", 0), ("-C /tmp push origin HEAD", 3), ("--git-dir=/tmp/x push origin HEAD", 3),
                              (f"-C {self.ws} push origin HEAD", 0)]:
            with self.subTest(command):
                self.assertEqual(self.run_in_ws(sys.executable, self.ws / install.GUARD_REL, "git-check", self.ws, *command.split()).returncode, code)
        del os.environ["AIKB_GUARD_SHARED"]
        self.assertEqual(self.run_in_ws(sys.executable, self.ws / install.GUARD_REL, "git-check", self.ws, "push", "origin", "HEAD").returncode, 3)


@unittest.skipUnless(HAVE_SOURCE, f"no 1.x source at {SOURCE}")
class Installer(Temp):
    def setUp(self):
        super().setUp()
        self.ws = self.tmp / "ws"
        copy_tools(self.ws)
        self.args = ["--root", str(self.ws)]

    def test_preserves_edits_and_config_and_reverses(self):
        stop = self.ws / install.MP / "aikb-session-stop.sh"
        stop.write_text(stop.read_text() + "# user customisation\n")
        hook = self.ws / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(parents=True)
        hook.write_text("#!/bin/sh\n# user hook\n")
        mode = stop.stat().st_mode
        before = tree(self.ws)
        self.assertEqual(quiet_install(self.args), 0)
        self.assertEqual(tree(self.ws), before)  # dry run
        self.assertEqual(quiet_install(self.args + ["--verify"]), 1)
        self.assertEqual(quiet_install(self.args + ["--apply"]), 0)
        applied = tree(self.ws)
        self.assertEqual(quiet_install(self.args + ["--apply"]), 0)
        self.assertEqual(tree(self.ws), applied)  # idempotent
        self.assertEqual(quiet_install(self.args + ["--verify"]), 0)
        self.assertIn("# user customisation", stop.read_text())
        self.assertEqual(hook.read_text(), "#!/bin/sh\n# user hook\n")
        self.assertEqual(stop.stat().st_mode, mode)
        self.assertEqual(quiet_install(self.args + ["--remove"]), 0)
        self.assertEqual(tree(self.ws), before)

    def test_unrecognised_tool_version_changes_nothing(self):
        for rel, old, new in [
            (install.MP + "aikb-session-stop.sh", '\nPY="', '\nPYTHON_X="'),
            (install.SERVER, "def aikb_forget(", "def aikb_delete("),
            (install.RUNTIME, "def main(", "def start("),
        ]:
            with self.subTest(rel):
                path = self.ws / rel
                original = path.read_text()
                path.write_text(original.replace(old, new))
                before = tree(self.ws)
                self.assertEqual(quiet_install(self.args + ["--apply"]), 1)
                self.assertEqual(tree(self.ws), before)
                path.write_text(original)


if __name__ == "__main__":
    unittest.main()
