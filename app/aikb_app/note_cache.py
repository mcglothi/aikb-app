"""Find Markdown files with few system calls, and remember what was read from unchanged ones.

Opening a file and resolving its path are slow on Windows, where every open may be scanned. A folder
listing already says which entries are links and gives their size and modified time, so a repeat
search needs one listing per folder and opens only what changed.

Everything is kept in memory for the life of the process and never written to disk, because a copy
of the notes on disk would outlive deletions and edits, and would need its own protection. The cache
holds only text that passed screening. It never decides access: callers list the folders that the
current grant allows on every search, and only files found in that listing are looked up.
"""

from __future__ import annotations

import heapq
import os
import stat
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

SETTLE_NS = 2_000_000_000  # a file changed this recently may change again without a new modified time
RECHECK_SECONDS = 600      # reread a file this long after its last reading, even if it looks unchanged,
RECHECK_FILES = 25         # but only this many in one search, longest unread first
MAX_CHARACTERS = 200_000_000
MAX_ENTRIES = 100_000


DETAILS_TELL = os.name != "nt"  # whether a changed file always has another signature


def signature(info: os.stat_result) -> tuple[int, ...]:
    """Changes when the file does. Elsewhere than Windows it includes the change time, which no
    program can set, and the file's identity. Windows listings have neither."""
    if os.name == "nt":
        return info.st_size, info.st_mtime_ns, getattr(info, "st_birthtime_ns", 0)
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino, info.st_dev


def is_link(info: os.stat_result) -> bool:
    """Symlinks, and on Windows everything that stands for another place, such as a junction. OneDrive
    files are reparse points too, but they are the real files, so the tag's "name surrogate" bit decides."""
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        and getattr(info, "st_reparse_tag", 0x20000000) & 0x20000000
    )


def _entries(folder: Path) -> Iterator[tuple[os.DirEntry, os.stat_result]]:
    """Entries of a folder that are not links, sorted by name."""
    try:
        with os.scandir(folder) as listing:
            found = sorted(listing, key=lambda entry: entry.name)
    except OSError:
        return
    for entry in found:
        try:
            info = entry.stat(follow_symlinks=False)
        except OSError:
            continue
        if not is_link(info):
            yield entry, info


def walk(root: Path, folder: Path, safe: Callable[[Path, Path], bool], enter: Callable[[str], bool]) -> Iterator[tuple[Path, tuple[int, ...]]]:
    """Check each folder before listing it and reject linked entries without resolving each file."""
    folders = [folder]
    while folders:
        folder = folders.pop()
        if not safe(root, folder):
            continue
        below = []
        for entry, info in _entries(folder):
            if stat.S_ISDIR(info.st_mode):
                if enter(entry.name):
                    below.append(Path(entry.path))
            elif stat.S_ISREG(info.st_mode):
                yield Path(entry.path), signature(info)
        folders.extend(reversed(below))


class Reader:
    """Values computed from files, reused while the file's signature stays the same."""

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.read_locks = [threading.Lock() for _ in range(64)]
        self.groups: dict[Any, dict[Path, tuple[tuple[int, ...] | None, float, int, Any]]] = {}
        self.characters = 0
        self.entries = 0

    def due(self, files: Iterable[tuple[Any, Path]]) -> set[Path]:
        """Which of these files to reread in this search although they look unchanged."""
        now = time.monotonic()
        with self.lock:
            read = ((known[1], file) for group, file in files if (known := self.groups.get(group, {}).get(file)))
            return {file for _, file in heapq.nsmallest(RECHECK_FILES, (item for item in read if now - item[0] >= RECHECK_SECONDS))}

    def cached(self, group: Any, file: Path, found: tuple[int, ...], due: set[Path]) -> bool:
        with self.lock:
            known = self.groups.get(group, {}).get(file)
            return bool(known and known[0] == found and file not in due)

    def get(self, group: Any, file: Path, found: tuple[int, ...], read: Callable[[], tuple[int, Any]], *,
            due: set[Path], fresh: set[Path] | None = None, usable=None) -> Any:
        """The value for `file`, reading it only if needed. `read` returns its size in characters and the value."""
        # Serialize reads of the same file, while unrelated file opens can overlap.
        with self.read_locks[hash((group, file)) % len(self.read_locks)]:
            with self.lock:
                known = self.groups.get(group, {}).get(file)
                if known and known[0] == found and file not in due and (usable is None or usable(known[3])):
                    return known[3]
            # The signature was taken before reading. If the file changes meanwhile, the next one differs.
            unsettled = abs(time.time_ns() - found[1]) < SETTLE_NS
            try:
                size, value = read()
            except (OSError, UnicodeError):
                self._store(group, file, None)
                raise
            self._store(group, file, (None if unsettled else found, time.monotonic(), size, value))
            if fresh is not None:
                fresh.add(file)
            return value

    def _store(self, group: Any, file: Path, entry: tuple[tuple[int, ...] | None, float, int, Any] | None) -> None:
        with self.lock:
            files = self.groups.get(group, {})
            old = files.pop(file, None)
            self.characters -= old[2] if old else 0
            self.entries -= int(old is not None)
            if entry and self.entries < MAX_ENTRIES and self.characters + entry[2] <= MAX_CHARACTERS:
                self.groups[group] = files
                files[file] = entry
                self.characters += entry[2]
                self.entries += 1
            if not files:
                self.groups.pop(group, None)

    def forget(self, group: Any, file: Path) -> None:
        self._store(group, file, None)

    def keep_only(self, group: Any, files: set[Path]) -> None:
        """Drop files that are gone, after a complete walk."""
        with self.lock:
            for file in self.groups.get(group, {}).keys() - files:
                self.forget(group, file)
