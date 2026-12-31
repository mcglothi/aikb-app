"""The person's own notes, synced on their yes: list what changed since the last commit, then commit exactly the files they agreed to.

Notes and memories are both first-class. AIKB commits memories by itself; a note is only committed after the person has seen its name here.
"""
import os
from contextlib import suppress
from pathlib import Path

from aikb_app import app_settings, filelock, memory_store, platform_dirs, record_sync
from aikb_app.backup_window import _backup_action
from aikb_app.m1.screening import SECRET_PATTERNS
from aikb_app.record_sync import ATTRIBUTES, Stop
from aikb_app.storage import ledger

NOTES = (".md", ".markdown", ".txt")
LARGE = 2_000_000  # not checked for passwords
LARGE_FILE = 95_000_000  # GitHub refuses 100 MB, and the whole upload with it
MOST = 300  # files in one list
MANY = 10  # so many at the first save are likely old edits: the person selects them
SAVED = "notes-saved"  # there once notes were saved from this computer


def _problem(file):
    """Raises OSError when the file cannot be read."""
    if app_settings.read()["secret_check"] == "off":
        return None
    if file.stat().st_size > LARGE:
        return "large"
    text = file.read_bytes().decode("utf-8", errors="replace")
    return "secret" if any(pattern.search(text) for _, pattern in SECRET_PATTERNS) else None


def _changes(repo):
    """({path: "new", "edited" or "removed"}, files that only Git can finish). Reads no file."""
    repo.check_free()
    rows = repo.out("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames").split(b"\0")
    found, left = {}, set()
    for row in filter(None, rows):
        state, path = row[:2].decode(), os.fsdecode(row[3:])
        top = path.partition("/")[0]
        if path == ATTRIBUTES or top in (".aikb", ledger.DIR) or record_sync._is_log(path):  # the sync saves those itself
            continue
        file, removed = repo.root / path, "D" in state
        if path in found or "U" in state or "T" in state or path.endswith("/") or "\n" in path or "\r" in path or (state[0] not in " ?" and state[1] != " ") or (
                not removed and (ledger.is_link(file) or not file.is_file())):
            left.add(path)
        else:
            found[path] = "removed" if removed else "new" if state in ("??", "A ") else "edited"
    # A file where a folder was, or the other way round, cannot be saved without the other half.
    gone = {path for path, change in found.items() if change == "removed"}
    folders = {"/".join(path.split("/")[:i]): path for path in gone for i in range(1, path.count("/") + 1)}
    for path in found.keys() - gone:
        parts = path.split("/")
        clash = {"/".join(parts[:i]) for i in range(1, len(parts))} & gone | ({folders[path]} if path in folders else set())
        if clash:
            left |= clash | {path}
    return {path: change for path, change in found.items() if path not in left}, left


def _blobs(repo, paths, *more):
    """{path: blob} as Git would store these files. With "-w" they are stored too."""
    if not paths:
        return {}
    def line(path):  # Git reads a line that starts with a quote as a quoted name
        raw = os.fsencode(path)
        return b'"' + raw.replace(b"\\", b"\\\\").replace(b'"', b'\\"') + b'"' if raw.startswith(b'"') else raw
    raw = repo.out("hash-object", *more, "--stdin-paths", data=b"\n".join(map(line, paths)) + b"\n", timeout=120)
    return dict(zip(paths, raw.split(), strict=True))


def _is_note(path):
    return path.lower().endswith(NOTES) and not any(part.startswith(".") for part in path.split("/"))


def look(root):
    root = Path(root).resolve()
    if not filelock.git_executable() or not (root / ".git").exists():
        return dict(status="ok", files=[], left=[], more=0)
    try:
        if memory_store.upgrading(root):
            raise Stop("upgrading")
        store, repo = memory_store._store(root), record_sync._Repo(root)
        with memory_store._app_lock(store.local, wait=True):
            try:
                platform_dirs.require_save(root)
                record_sync.finish_merge(repo, store)
            except platform_dirs.WorkspaceChanged:
                pass
        changes, left = _changes(repo)
        names = sorted(changes, key=lambda path: (not _is_note(path), path))
        files = []
        for path in names[:MOST]:
            try:
                problem = None if changes[path] == "removed" else _problem(root / path)
            except OSError:
                left.add(path)
                continue
            files.append(dict(path=path, change=changes[path], kind="note" if _is_note(path) else "other", problem=problem, blob=None))
        blobs = _blobs(repo, [one["path"] for one in files if one["change"] != "removed"])
        for one in files:
            one["blob"] = blobs[one["path"]].decode() if one["path"] in blobs else None
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop), files=[], left=[], more=0)
    return dict(status="ok", files=files, refuse=app_settings.read()["secret_check"] == "refuse", left=sorted(left), more=max(0, len(names) - MOST),
                first=len(names) > MANY and not (store.local / SAVED).exists())


def _words(stop):
    return record_sync.WORDS.get(stop.status) or memory_store.WORDS.get(stop.status) or record_sync.WORDS["git_unavailable"]


def save(root, chosen):
    """Commit the chosen files as they were shown: [{path, blob}]."""
    root = Path(root).resolve()
    wanted = {one["path"]: one["blob"] and one["blob"].encode() for one in chosen}
    if not wanted:
        return dict(status="ok", saved=0)
    try:
        if memory_store.upgrading(root):
            raise Stop("upgrading")
        store, repo = memory_store._store(root), record_sync._Repo(root)
        with memory_store._app_lock(store.local, wait=True):
            platform_dirs.require_save(root)
            if not repo.branch():
                raise Stop("no_branch")
            record_sync.finish_merge(repo, store)
            changes, _ = _changes(repo)
            there = [path for path, blob in wanted.items() if blob]
            if any(path not in changes or (changes[path] == "removed") != (not blob) for path, blob in wanted.items()):
                raise Stop("notes_changed")
            if any((root / path).stat().st_size > LARGE_FILE for path in there):
                raise Stop("too_large")
            if app_settings.read()["secret_check"] == "refuse" and any(_problem(root / path) for path in there):
                raise Stop("secret_note")
            stored = _blobs(repo, there, "-w")  # what is stored here is what is committed, whatever happens to the file now
            if any(stored[path] != wanted[path] for path in there):
                raise Stop("notes_changed")
            head = repo.head()
            old = repo.entries("ls-tree", "-r", "-z", head) if head else {}
            modes = os.name != "nt" and repo.run("config", "--bool", "core.filemode").stdout.strip() != b"false"
            def mode(path):
                if modes:
                    return b"100755" if (root / path).stat().st_mode & 0o100 else b"100644"
                return old[path][0] if path in old and old[path][0] in (b"100644", b"100755") else b"100644"
            record_sync.commit_exactly(repo, {path: (mode(path), blob) if blob else None for path, blob in wanted.items()}, "AIKB: save notes")
            with suppress(OSError):
                (store.local / SAVED).touch()
    except FileNotFoundError:
        return dict(status="notes_changed", message=record_sync.WORDS["notes_changed"])
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop))
    return dict(status="ok", saved=len(wanted))


class NotesOwner:
    """The window's actions. Assistants have no way to call these."""

    @_backup_action
    def notes_look(self):
        return look(self.workspace_dir)

    @_backup_action
    def notes_save(self, chosen):
        return save(self.workspace_dir, chosen)
