#!/usr/bin/env python3
"""Fail-closed write guard for AIKB 1.x tooling.

Writes are allowed only when <root>/.aikb/workspace.json is absent, or is a JSON
object whose format_version is the integer 1. Everything else (2 or newer,
unreadable, malformed, unrecognised) is read-only.

An upgraded workspace (format 3) locks notes and memories only. Agents that still
run on 1.x keep their search, startup briefing, messages, session claims and
handoffs. On a computer where 2.0 access rules exist, 1.x search and briefing stop,
because they would show an assistant more than those rules allow.

CLI:  check ROOT [shared]      exit 0 writable (or, with "shared", upgraded), 3 read-only
      git-check ROOT GIT_ARGS  exit 3 if this git command would write while read-only
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

LOCKED_EXIT = 3


UPGRADED = "notes and memories in this AIKB were upgraded to 2.0"


def locked_reason(root) -> str | None:
    """Return why the workspace is read-only for 1.x tools, or None if writable."""
    meta_dir = os.path.join(str(root), ".aikb")
    marker = os.path.join(meta_dir, "workspace.json")
    try:
        if os.path.lexists(meta_dir) and not os.path.isdir(meta_dir):
            return ".aikb is not a readable directory"
        try:
            os.lstat(marker)
        except FileNotFoundError:
            return None
        with open(marker, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError) as exc:
        return f"workspace marker cannot be read ({type(exc).__name__})"
    version = data.get("format_version") if isinstance(data, dict) else None
    if type(version) is int and version == 1:
        return None
    if type(version) is int and version == 3:
        return UPGRADED
    if type(version) is int:
        return f"workspace format {version} is not supported by 1.x tools"
    return "workspace format is unknown"


def refusal(*roots, need="write") -> str | None:
    """Message for the first root that refuses, else None.

    need: "write" for notes and memories, "shared" for messages, claims and handoffs,
    "read" for search and briefings.
    """
    for root in roots:
        reason = locked_reason(root)
        if not reason:
            continue
        rules = os.path.lexists(os.path.join(str(root), ".aikb", "grants.json"))
        if reason != UPGRADED:
            return (f"Refused: {reason}. This 1.x tool is read-only here; "
                    "use AIKB 2.0 to write and for assistant retrieval.")
        if need == "shared":
            continue
        if need == "read":
            if not rules:
                continue
            return ("Refused: this computer has AIKB 2.0 access rules, and 1.x tools do not follow them. "
                    "Connect this assistant in the AIKB app.")
        return (f"Refused: {reason}, so AIKB 1.x can no longer change them. Install AIKB 2.0 on this "
                "computer to save. " + ("Messages between agents still work." if rules else
                                        "Reading and messages between agents still work."))
    return None


# -- git ----------------------------------------------------------------------
_VALUE_OPTS = {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--exec-path", "--config-env"}
_WRITES = {"add", "am", "apply", "checkout", "cherry-pick", "clean", "commit", "commit-tree",
           "merge", "mv", "pull", "push", "rebase", "reset", "restore", "revert", "rm",
           "stash", "switch", "update-index", "update-ref"}


def git_writes(args) -> bool:
    """True if `git <args>` changes the work tree, history or a remote."""
    rest = [str(a) for a in args]
    while rest and rest[0].startswith("-"):
        option = rest.pop(0)
        if option in _VALUE_OPTS and rest:
            rest.pop(0)
    if not rest or rest[0] not in _WRITES:
        return False
    command, tail = rest[0], rest[1:]
    # Backing out of a half-finished operation must stay possible.
    if command in {"rebase", "merge", "cherry-pick", "am", "revert"} and "--abort" in tail:
        return False
    # Fast-forward pull only refreshes what there is to read.
    if command == "pull" and "--ff-only" in tail and not any(a.startswith("--rebase") for a in tail):
        return False
    return True


def _is_shared(path: str) -> bool:
    path = path.rstrip("/")
    return ".." not in path.split("/") and (path == "_agents/active.md" or path.split("/")[0] == "_runtime")


def _git_names(root, *args):
    """Paths that a git command lists, or None if it fails."""
    done = subprocess.run(["git", "-C", str(root), *args, "-z"], capture_output=True)
    return None if done.returncode else {os.fsdecode(n) for n in done.stdout.split(b"\0") if n}


def _only_messages_to_send(root, remote="@{u}") -> bool:
    """No commit that this computer still has to upload touches a note, whoever made it."""
    names = _git_names(root, "log", "--format=", "--name-only", "--no-renames", "-m", f"{remote}..HEAD")
    return names is not None and all(map(_is_shared, names))


def _safe_to_pull(root) -> bool:
    """Taking in the remote's changes meets no unsaved or unsent note of the person's."""
    if subprocess.run(["git", "-C", str(root), "fetch", "-q"], capture_output=True).returncode:
        return True  # offline: the pull itself fails and changes nothing
    if not _only_messages_to_send(root):
        return False
    dirty = _git_names(root, "diff", "--name-only", "--no-renames", "HEAD")
    coming = _git_names(root, "diff", "--name-only", "--no-renames", "HEAD...@{u}")
    return dirty is not None and coming is not None and not any(not _is_shared(p) for p in dirty & coming)


def shared_git(root, args) -> bool:
    """True if this git write can only save or exchange agent messages, claims and handoffs."""
    rest = [str(a) for a in args]
    while rest and rest[0].startswith("-"):
        option = rest.pop(0)
        value = rest.pop(0) if option in _VALUE_OPTS and rest else ""
        if option != "-C" or os.path.realpath(value) != os.path.realpath(str(root)):
            return False  # it could act on something else than this workspace
    command, tail = (rest[0], rest[1:]) if rest else ("", [])
    if command == "add":
        tail = tail[1:] if tail[:1] == ["--"] else tail
        paths = [a for a in tail if not a.startswith(":(exclude)")]
        return bool(paths) and all(map(_is_shared, paths))
    if command == "commit":
        if len(tail) != 2 or tail[0] != "-m":
            return False
        staged = subprocess.run(["git", "-C", str(root), "diff", "--cached", "--name-only", "--no-renames", "-z"],
                                capture_output=True)
        names = [os.fsdecode(n) for n in staged.stdout.split(b"\0") if n]
        return staged.returncode == 0 and bool(names) and all(map(_is_shared, names))
    if command == "push":
        branch = subprocess.run(["git", "-C", str(root), "symbolic-ref", "-q", "--short", "HEAD"], capture_output=True, text=True).stdout.strip()
        return bool(branch) and tail in (["origin", "HEAD"], ["origin", branch]) and _only_messages_to_send(root, f"origin/{branch}")
    return command == "pull" and set(tail) in ({"--rebase"}, {"--rebase", "--autostash"}) and _safe_to_pull(root)


def guard_subprocess_git(*roots) -> None:
    """Re-check before every git write; a pull/rebase can deliver a 2.0 marker mid-run."""
    if getattr(subprocess.Popen, "_aikb_guarded", False):
        return
    original = subprocess.Popen

    class GuardedPopen(original):  # type: ignore[misc, valid-type]
        _aikb_guarded = True

        def __init__(self, args, *a, **kw):
            if (isinstance(args, (list, tuple)) and args
                    and os.path.basename(str(args[0])) == "git" and git_writes(args[1:])):
                message = refusal(*roots)
                if message:
                    raise PermissionError(message)
            super().__init__(args, *a, **kw)

    subprocess.Popen = GuardedPopen


# -- entry points -------------------------------------------------------------
def _argv_roots(argv) -> list:
    found = []
    for i, arg in enumerate(argv):
        if arg == "--root" and i + 1 < len(argv):
            found.append(argv[i + 1])
        elif arg.startswith("--root="):
            found.append(arg.split("=", 1)[1])
    return found


def enforce(*roots) -> None:
    """For write-only scripts: exit before doing anything if read-only."""
    roots = [r for r in roots if r] + _argv_roots(sys.argv[1:])
    message = refusal(*roots)
    if message:
        if os.environ.get("AIKB_GUARD_SHARED") and not refusal(*roots, need="shared"):
            raise SystemExit(0)  # a session-stop hook goes on to save the agents' messages
        print(message, file=sys.stderr)
        raise SystemExit(LOCKED_EXIT)
    guard_subprocess_git(*roots)


RUNTIME_READ = {"status", "hud", "prompt", "check-repo", "wake-up"}
RUNTIME_READ_SUB = {"im": ("im_command", {"peek", "interpret"}),
                    "idea": ("idea_command", {"list"}),
                    "focus": ("focus_command", {"show"})}
# Messages, claims and handoffs. They stay possible on an upgraded workspace.
RUNTIME_SHARED = {"im", "claim-session", "release-session", "closeout", "focus"}
# Side effects that read commands perform; replaced with no-ops when read-only.
RUNTIME_SIDE_EFFECTS = ("_save_state", "_ensure_im_dirs", "_ensure_idea_dirs",
                        "save_template_sync_state")


def runtime_cli_gate(namespace: dict, args) -> int | None:
    """Return an exit code to refuse the command, or None to let it run."""
    root = namespace["ROOT"]
    guard_subprocess_git(root)
    message = refusal(root)
    if not message:
        return None
    command = args.command
    reading = refusal(root, need="read")
    if command == "wake-up" and reading and locked_reason(root) == UPGRADED:  # it shows notes
        print(reading, file=sys.stderr)
        return LOCKED_EXIT
    if command in RUNTIME_SHARED and not refusal(root, need="shared"):
        return None
    allowed = command in RUNTIME_READ
    if command in RUNTIME_READ_SUB:
        attribute, names = RUNTIME_READ_SUB[command]
        allowed = getattr(args, attribute, None) in names
    if not allowed:
        print(message, file=sys.stderr)
        return LOCKED_EXIT
    for name in RUNTIME_SIDE_EFFECTS:
        if name in namespace:
            namespace[name] = lambda *a, **kw: None
    return None


def main(argv) -> int:
    if len(argv) >= 2 and argv[0] in ("check", "git-check"):
        need = "shared" if argv[0] == "check" and argv[2:] == ["shared"] else "write"
        if argv[0] == "git-check":
            if not git_writes(argv[2:]):
                return 0
            if (os.environ.get("AIKB_GUARD_SHARED") and not refusal(argv[1], need="shared")
                    and shared_git(argv[1], argv[2:])):
                return 0
        message = refusal(argv[1], need=need)
        if message:
            print(f"[aikb-guard] {message}", file=sys.stderr)
            return LOCKED_EXIT
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
