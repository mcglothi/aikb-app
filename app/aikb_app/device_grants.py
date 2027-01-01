"""Keep device-local assistant grants out of ordinary Git commits and sync."""

from __future__ import annotations

import os
import re
import stat
import subprocess
import time
import unicodedata
from pathlib import Path

from aikb_app import filelock, legacy_markdown
from aikb_app.storage import ledger

GRANTS = ".aikb/grants.json"
EXCLUSION = "/" + GRANTS
NOT_IGNORED = (f"A rule in your .gitignore lets AIKB's private access list into Git. Add the line {EXCLUSION} at the end of the .gitignore file "
               "in your AIKB folder, then try again.")
KEPT = 60  # seconds a clean answer is used again at most
_CLEAN: dict[Path, tuple] = {}  # folder: what the last clean answer rested on, and when it was given
# Settings that point Git at files other than the ones looked at here.
_ELSEWHERE = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR", "GIT_CONFIG", "GIT_NAMESPACE", "GIT_LITERAL_PATHSPECS")


def same_name(path: str) -> str:
    """Equal for names that a Mac or Windows may take for the same file."""
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", path).casefold())


def loosest_name(path: str) -> str:
    """As the least exact disk reads it: older Macs skip characters nobody sees, Windows skips dots and spaces at the end."""
    path = same_name(path)
    if not path.isascii():
        path = "".join(c for c in path if unicodedata.category(c) != "Cf")
    return "/".join(part.rstrip(". ") for part in path.split("/"))


def is_private(path: str) -> bool:
    """Whether a name could land in Git's folder, AIKB's own or the one with the memories, also by its short Windows name."""
    return re.fullmatch(r"\.git|\.aikb|_records|(git|aikb|_recor|_[0-9a-f]{5}|gi[0-9a-f]{4}|ai[0-9a-f]{4}|_r[0-9a-f]{4})~\d+", loosest_name(path).split("/")[0]) is not None


def is_grants(path: str) -> bool:
    """Whether a name from a repository could land on this computer's access list, also under a spelling that only some disks take for it."""
    parts = loosest_name(path).split("/")
    return len(parts) > 1 and re.fullmatch(r"\.aikb|aikb~\d+", parts[0]) is not None and re.fullmatch(r"grants\.json|grants~\d+\.jso", parts[1]) is not None


def _ask_git(git: str, root: Path) -> str | None:
    from aikb_app import record_sync

    def run(*args):
        return record_sync._run_command([git, *args], cwd=root, env=os.environ, timeout=5)

    try:
        tracked = run("ls-files", "-z")
        if tracked.returncode:
            return "Git could not verify that device grants are local."
        if any(is_grants(os.fsdecode(name)) for name in tracked.stdout.split(b"\0")):
            return "The device grants file is tracked by Git. Remove it from the index before granting access or syncing."
        ignored = run("check-ignore", "--no-index", "-q", "--", GRANTS)
        if ignored.returncode != 0:
            return NOT_IGNORED
    except (OSError, subprocess.SubprocessError):
        return "Git could not verify that device grants are local."
    return None


def _rests_on(root: Path) -> tuple | None:
    """Everything a clean answer rests on, or None unless this is the plain case, where that is little.

    In the plain case our own line in info/exclude hides the file and no ignore file lets anything back in,
    so neither the person's settings nor their own excludes file matter. Tracked or not is in the index."""
    dot_git = root / ".git"
    if any(name.upper().startswith(_ELSEWHERE) for name in os.environ):
        return None
    try:
        for folder in (dot_git, dot_git / "info", root / ".aikb"):
            if ledger.is_link(folder) or not stat.S_ISDIR(os.lstat(folder).st_mode):
                return None
        if any(os.path.lexists(dot_git / name) for name in ("commondir", "config.worktree")):
            return None
        texts = []
        for path in (dot_git / "info" / "exclude", root / ".gitignore", root / ".aikb" / ".gitignore", dot_git / "config"):
            try:
                if not stat.S_ISREG(os.lstat(path).st_mode):
                    return None
                texts.append(path.read_bytes())
            except FileNotFoundError:
                texts.append(b"")
        *ignores, config = texts
        if EXCLUSION.encode() not in ignores[0].splitlines() or any(line.startswith(b"!") for text in ignores for line in text.splitlines()):
            return None
        if any(word in config.lower() for word in (b"worktree", b"include")):
            return None
        index = os.lstat(dot_git / "index")
        # Git writes a new index each time. One written a moment ago could be replaced and look the same.
        if not stat.S_ISREG(index.st_mode) or not 2 < time.time() - index.st_mtime:
            return None
    except OSError:
        return None
    return (*texts, index.st_ino, index.st_size, index.st_mtime_ns, index.st_ctime_ns)


def git_problem(root: Path, *, fresh: bool = False) -> str | None:
    """Why the access list could end up in a commit, or nothing.

    Asked at every search and message, and starting Git takes a sixth of a second on Windows. So a clean
    answer is used again while what it rests on is the same, for a minute at most. What is about to commit
    or send asks for a fresh one."""
    git = filelock.git_executable()
    if not git:
        return None
    now, known = _rests_on(root), _CLEAN.get(root)
    if not fresh and now is not None and known and known[0] == (git, now) and 0 <= time.monotonic() - known[1] < KEPT:
        return None
    asked = time.monotonic()
    problem = _ask_git(git, root)
    if problem is None and now is not None:
        _CLEAN[root] = ((git, now), asked)  # as it was before asking: a change since then shows next time
    else:
        _CLEAN.pop(root, None)
    return problem


def ensure_local_exclusion(root: Path) -> str | None:
    dot_git = root / ".git"
    if not dot_git.exists():
        if any((parent / ".git").exists() for parent in root.parents):
            return "The workspace is nested inside a different Git repository. Choose its own folder before granting access."
        return None
    if not dot_git.is_dir() or not legacy_markdown.safe_path(root, dot_git):
        return "Linked Git worktrees need a local grants exclusion before access can be authorized."
    exclude = dot_git / "info" / "exclude"
    if not legacy_markdown.safe_path(root, exclude):
        return "The Git exclusion file points through a link."
    try:
        original = exclude.read_bytes() if exclude.is_file() else b""
        if EXCLUSION.encode() not in original.splitlines():
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with exclude.open("ab") as stream:
                if original and not original.endswith(b"\n"):
                    stream.write(b"\n")
                stream.write(EXCLUSION.encode() + b"\n")
    except OSError:
        return "The Git exclusion file couldn't be updated for device grants."
    return git_problem(root, fresh=True)
