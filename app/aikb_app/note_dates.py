"""The day a note last changed, for the text an assistant gets with a search result.

`.aikb/note-dates.jsonl` keeps it: one line for each note, with Git's name for the note's exact text, so a date never
stands for another text. The upgrade fills the file from the history that is there, and each sync adds what was committed
since. It travels with the notes, so the days outlive a move to a new repository, a copy or a backup, and need no Git.
Of two days for the same text the earlier one is right: the later one is when it was copied, moved or committed again.

A text that is not in the file yet gets its day from Git, read in the background. The first commit of a repository holds
notes that were written at some unknown time before it, and so does the oldest commit of a shortened history: those say
"changed before". Anything else only has the date of its file. A copied file may have got a new one, so the words say so.

Whether a note still has that text is checked here, from its bytes: asking Git would run the filter programs that a
repository can name.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import stat
import subprocess
import threading
import time
import unicodedata
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from aikb_app import filelock, note_cache

KEPT = 300       # seconds after which the history is read again, even if nothing seems to have changed
TIMEOUT = 60     # for Git, in the background
PATIENCE = 1.0   # what a search waits for that
LARGEST = 20_000_000
EARLIEST = 172_800  # a clock that was never set, and days that Windows cannot show
FILE = ".aikb/note-dates.jsonl"
Date = tuple[int, bool]  # seconds since 1970, and whether that is only the latest it can have been
HEADER = re.compile(rb"\x01[0-9a-f]{40,64} (\d+)((?: [0-9a-f]{40,64})*)")


def _git(root: Path, *args: str) -> bytes | None:
    """What Git says, or None. These commands read history only: they take no locks, run no program that the repository
    names, and never go online, where a partial clone would otherwise fetch what is missing."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}
    env.update(GIT_TERMINAL_PROMPT="0", GIT_LITERAL_PATHSPECS="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="none", LC_ALL="C")
    git = filelock.git_executable()
    if not git:
        return None  # on a Mac, trying it anyway would open Apple's installer
    try:
        done = subprocess.run([git, "--no-optional-locks", "-c", "core.fsmonitor=false", "-c", "log.showSignature=false", *args],
                              cwd=root, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=TIMEOUT,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    return None if done.returncode else done.stdout


def _name(path: bytes | str) -> str:
    """macOS may list a name in another Unicode form than Git keeps."""
    return unicodedata.normalize("NFC", os.fsdecode(path))


def _rests_on(root: Path) -> tuple:
    """Changes with a commit, a pull and a switch of branch. Empty if this folder is in no repository."""
    with suppress(OSError, UnicodeError):
        folder = next((p / ".git" for p in (root, *root.parents) if (p / ".git").exists()), None)
        if folder is None:
            return ()
        if folder.is_file():  # a linked worktree
            folder = folder.parent / folder.read_text(encoding="utf-8").partition("gitdir:")[2].strip()
        shared, head = folder, (folder / "HEAD").read_text(encoding="utf-8").strip()
        with suppress(FileNotFoundError):
            shared = folder / (folder / "commondir").read_text(encoding="utf-8").strip()
        seen: list[Any] = [head]
        for file in (folder / "logs/HEAD", shared / "packed-refs", shared / "shallow", shared / "reftable/tables.list",
                     shared / (head.partition("ref: ")[2] or "HEAD")):
            try:
                info = file.stat()
                seen.append((info.st_mtime_ns, info.st_size))
            except OSError:
                seen.append(None)
        return tuple(seen)
    return ()


def _held(root: Path, commit: str) -> dict[bytes, str]:
    """{path: Git's name for what it holds} in this commit."""
    held, listed = {}, _git(root, "ls-tree", "-r", "-z", commit)
    if listed is None:  # not the same as a commit without files, for which every known day would go
        raise OSError("Git did not list the files")
    for row in listed.split(b"\0"):
        about, _, path = row.partition(b"\t")
        if path:
            held[path] = about.split()[2].decode()
    return held


def _history(root: Path, commit: str = "HEAD", held: dict[bytes, str] | None = None, *, stopped=lambda: False) -> dict[tuple[str, str], Date]:
    """{(path, text): when the path last got the text that it has in this commit}"""
    commit = (_git(root, "rev-parse", "--verify", "-q", commit + "^{commit}") or b"").decode().strip()
    if not commit or stopped():
        return {}
    held = _held(root, commit) if held is None else dict(held)
    # -c also lists what a merge itself changed, such as a settled conflict. The names of the texts tell which change
    # counts: a merge may have dropped a newer one.
    if stopped():
        return {}
    out = _git(root, "-c", "log.showRoot=true", "log", "-z", "-c", "--relative", "--format=%x01%H %at %P", "--raw", "--no-abbrev", "--no-renames", commit)
    if out is None:
        raise OSError("Git did not read the history")
    dates: dict[tuple[str, str], Date] = {}
    when, first, text = 0, False, None
    for part in out.split(b"\0"):
        if stopped():
            return {}
        if text is not None:  # the path that belongs to the row before
            if held.get(part) == text:
                del held[part]
                if when >= EARLIEST:
                    dates[_name(part), text] = when, first
            text = None
        elif header := HEADER.fullmatch(part.strip(b" \n")):
            when, first = int(header[1]), not header[2]
        elif (row := part.lstrip(b"\n")).startswith(b":"):
            text = row.split()[-2].decode()
    return dates


# The file

def on_disk(root: Path) -> bytes | None:
    """The file here, or None. A link, or anything else that is not a file of a sensible size, is not opened."""
    with suppress(OSError):
        info = (root / FILE).lstat()
        if stat.S_ISREG(info.st_mode) and info.st_size <= LARGEST and not any(map(note_cache.is_link, (info, (root / FILE).parent.lstat()))):
            return (root / FILE).read_bytes()
    return None


def place(root: Path, raw: bytes | None) -> None:
    """Put these bytes there in one step, or take the file away. A link that is there is replaced, never followed."""
    file = root / FILE
    if raw is None:
        file.unlink(missing_ok=True)
        return
    file.parent.mkdir(exist_ok=True)
    fresh = file.with_name(f"note-dates.{uuid.uuid4().hex}.tmp")
    try:
        fresh.unlink(missing_ok=True)
        with open(fresh, "xb") as out:
            out.write(raw)
            out.flush()
            os.fsync(out.fileno())
        for wait in (0.05, 0.2, 0.5, None):  # Windows refuses while a program has it open
            try:
                os.replace(fresh, file)
                break
            except PermissionError:
                if wait is None:
                    raise
                time.sleep(wait)
    finally:
        fresh.unlink(missing_ok=True)


def renamed(raw: bytes, names: dict[str, str]) -> bytes:
    """The same days for notes that got other names, {old: new}."""
    dates: dict[tuple[str, str], Date] = {}
    for (path, text), date in read(raw).items():
        key = _name(names.get(path, path)), text
        dates[key] = min(date, dates.get(key, date))
    return write(dates)


def read(raw: bytes | None) -> dict[tuple[str, str], Date]:
    """What the file says. A line that is not whole, or that a merge outside AIKB left, is passed over."""
    found: dict[tuple[str, str], Date] = {}
    for line in (raw or b"").splitlines():
        with suppress(ValueError, TypeError, KeyError, OverflowError, RecursionError):
            path, text, day, words = json.loads(line)
            date = int(datetime.strptime(day, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()), {"changed": False, "changed before": True}[words]
            if isinstance(path, str) and isinstance(text, str) and date[0] >= EARLIEST:
                found[path, text] = min(date, found.get((path, text), date))
    return found


def write(dates: dict[tuple[str, str], Date]) -> bytes:
    rows = []
    for (path, text), (at, before) in sorted(dates.items()):
        with suppress(ValueError, OverflowError, OSError, UnicodeError):
            day = datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            rows.append(json.dumps([path, text, day, "changed before" if before else "changed"], ensure_ascii=False).encode() + b"\n")
    return b"".join(rows)


def _is_note(path: str) -> bool:
    return path.lower().endswith(".md") and not any(part.startswith((".", "_")) for part in path.split("/")[:-1])


def _fit(files: tuple[bytes | None, ...], held: dict[bytes, str]) -> tuple[dict[tuple[str, str], Date], set[tuple[str, str]]]:
    """What these files say about the notes that are held now, with the earlier day where they differ, and the notes they say
    nothing about. A text that is no longer at its path takes its day along to where it is: the note was moved, or kept twice."""
    now = {(name, text) for path, text in held.items() if _is_note(name := _name(path))}
    dates: dict[tuple[str, str], Date] = {}
    moved: dict[str, Date] = {}
    for raw in files:
        for key, date in read(raw).items():
            if key in now:
                dates[key] = min(date, dates.get(key, date))
            else:
                moved[key[1]] = min(date, moved.get(key[1], date))
    for key in now - dates.keys():
        if key[1] in moved:
            dates[key] = moved[key[1]]
    return dates, now - dates.keys()


def join(root: Path, tree: str, *files: bytes | None) -> bytes:
    """What the file should say in this merged tree, from what it says on both sides."""
    return write(_fit(files, _held(root, tree))[0])


def has_commits(root: Path) -> bool:
    return bool(_git(root, "rev-parse", "--verify", "-q", "HEAD^{commit}"))


def capture(root: Path, commit: str, *files: bytes | None) -> bytes:
    """What the file should say for the notes in this commit, given what it says already. Git's history is read only if a text is new."""
    held = _held(root, commit)
    dates, new = _fit(files, held)
    if new:
        found = _history(root, commit, held)
        dates |= {key: found[key] for key in new & found.keys()}
    return write(dates)


class _Folder:
    """What is known about one workspace."""

    def __init__(self, root: Path) -> None:
        self.root, self.lock = root, threading.Lock()
        self.dates: dict[tuple[str, str], Date] = {}
        self.rests_on: tuple | None = None
        self.read_at = 0.0
        self.reading: threading.Event | None = None
        self.again = False
        self.paused = False
        self.held: dict[str, tuple[tuple, set[str]]] = {}  # path: (its size and times, what Git would call its bytes)
        self.tried: dict[str, tuple] = {}  # path: the size and times for which the history was read and had no answer
        self.kept: tuple[tuple | None, dict[tuple[str, str], Date]] = None, {}

    def captured(self) -> dict[tuple[str, str], Date]:
        try:
            info = (self.root / FILE).lstat()
            key = info.st_size, info.st_mtime_ns, info.st_ctime_ns
            if self.kept[0] != key:
                self.kept = key, read(on_disk(self.root))
        except OSError:
            self.kept = None, {}
        return self.kept[1]

    def refresh(self, force: bool = False) -> threading.Event | None:
        """Read the history in the background if it may have changed. Returns what to wait for."""
        rests_on = _rests_on(self.root)
        with self.lock:
            if self.paused:
                return None
            if self.reading:
                self.again |= force
                return self.reading
            if not (force or rests_on != self.rests_on or time.monotonic() - self.read_at > KEPT):
                return None
            done = threading.Event()
            threading.Thread(target=self._read, args=(done,), name="aikb-note-dates", daemon=True).start()
            self.reading = done
        return done

    def _read(self, done: threading.Event) -> None:
        while True:
            dates: dict[tuple[str, str], Date] = {}
            cut_short = False

            def stopped() -> bool:
                nonlocal cut_short
                cut_short = cut_short or self.paused  # stays so after a resume: what was read is not the whole history
                return cut_short

            rests_on = _rests_on(self.root)
            with suppress(Exception):
                if rests_on and not stopped():
                    dates = _history(self.root, stopped=stopped)
            with self.lock:
                if not stopped():
                    self.dates, self.rests_on, self.read_at = dates, rests_on, time.monotonic()
                if cut_short or not self.again:
                    self.again = False
                    self.reading = None
                    done.set()
                    break
                self.again = False

    def holds(self, path: str, info: os.stat_result) -> tuple[tuple, set[str]]:
        """This file's size and times, and what Git would call its bytes, with its line endings as they are and as Git may store them."""
        key = (info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        known = self.held.get(path)
        if known and known[0] == key:
            return known
        names: set[str] = set()
        if stat.S_ISREG(info.st_mode) and info.st_size <= LARGEST:
            with suppress(OSError):
                data = (self.root / path).read_bytes()
                for text in {data, data.replace(b"\r\n", b"\n")}:
                    whole = b"blob %d\0" % len(text) + text
                    names |= {hashlib.sha1(whole, usedforsecurity=False).hexdigest(), hashlib.sha256(whole).hexdigest()}
        self.held[path] = key, names
        return key, names


_folders: dict[Path, _Folder] = {}


def _folder(root: Path) -> _Folder:
    return _folders.setdefault(Path(root), _Folder(Path(root)))


def pause(root: Path, wait: float) -> bool:
    """Stop reading the history. The Git command that is running ends first. False: it had not ended in time."""
    folder = _folder(root)
    with folder.lock:
        folder.paused = True
        done = folder.reading
    return done is None or done.wait(wait)


def resume(root: Path) -> None:
    folder = _folder(root)
    with folder.lock:
        folder.paused = False


def warm(root: Path) -> None:
    """Start reading the history before the first search needs it, if it will."""
    with suppress(Exception):
        folder = _folder(root)
        if not folder.captured():
            folder.refresh()


def _day(at: float) -> str:
    return datetime.fromtimestamp(at).date().isoformat()


def label(root: Path, matches: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The same results, where each note also has `changed`, such as " | changed 2026-10-03"."""
    words: dict[str, str] = {}
    try:
        folder, until = _folder(root), time.monotonic() + PATIENCE
        files = {}
        for path in {m["target_file"] for m in matches if m.get("kind") == "legacy-markdown"}:
            with suppress(OSError):
                files[path] = (folder.root / path).stat()

        held = {path: folder.holds(path, info) for path, info in files.items()}
        found: dict[str, Date] = {}

        def look(dates: dict[tuple[str, str], Date]) -> list[str]:
            """Take what these dates say. Returns the notes that still have none."""
            for path in held.keys() - found.keys():
                options = [dates[key] for text in held[path][1] if (key := (_name(path), text)) in dates]
                if options:
                    found[path] = min(options)
            return [path for path in held if path not in found]

        def wait(reading: threading.Event | None) -> bool:
            return reading is None or reading.wait(max(0.0, until - time.monotonic()))

        if look(folder.captured()):
            wait(folder.refresh())
            left = look(folder.dates)
            if any(folder.tried.get(path) != held[path][0] for path in left):  # perhaps a commit that left no other trace
                if wait(folder.refresh(force=True)):
                    left = look(folder.dates)
                    folder.tried.update({path: held[path][0] for path in left})
        for path, info in files.items():
            with suppress(ValueError, OverflowError, OSError):
                words[path] = (f" | changed {'before ' if found[path][1] else ''}{_day(found[path][0])}" if path in found else
                               f" | file dated {_day(info.st_mtime)}")
    except Exception:
        pass  # a search never fails for want of a date
    return [{**m, "changed": words[m["target_file"]]} if m.get("kind") == "legacy-markdown" and m.get("target_file") in words else m for m in matches]
