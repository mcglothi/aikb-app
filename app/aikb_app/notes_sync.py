"""The person's own notes, synced on their yes: list what changed since the last commit, then commit exactly the files they agreed to.

Notes and memories are both first-class. AIKB commits memories by itself; a note is committed after the person has seen its name here, or by automatic sync, which
the person can turn off and which leaves out everything that needs a decision.
"""
import hashlib
import json
import os
import stat
import subprocess
from contextlib import contextmanager, suppress
from pathlib import Path

from aikb_app import hidden_values, sync_exclude
from aikb_app import app_settings, filelock, memory_store, note_list, platform_dirs, record_sync
from aikb_app.backup_window import _backup_action
from aikb_app.m1.screening import SECRET_PATTERNS
from aikb_app.record_sync import ATTRIBUTES, Stop
from aikb_app.storage import ledger

NOTES = (".md", ".markdown", ".txt")
LFS_POINTER = b"version https://git-lfs.github.com/spec/v1"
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
    return _file_risk(file)


def _file_risk(file, checking=True):
    with file.open("rb") as stream:
        return _content_risk(stream.read(LARGE + 1), checking)


def _content_risk(raw, checking=True):
    if len(raw) > LARGE or raw.startswith(LFS_POINTER):
        return "unchecked"
    encoding = "utf-8-sig"
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        encoding = "utf-16"
    elif b"\0" in raw and len(raw) % 2 == 0:
        even, odd = raw[::2].count(0), raw[1::2].count(0)
        if even != odd:
            encoding = "utf-16-be" if even > odd else "utf-16-le"
    try:
        text = raw.decode(encoding)
    except UnicodeError:
        return "unchecked"
    if any(ord(char) < 32 and char not in "\t\n\r\f" for char in text):
        return "unchecked"
    if checking and (any(pattern.search(text) for _, pattern in SECRET_PATTERNS) or hidden_values.hide(text)[1]):
        return "secret"
    return None


def _changes(repo, details=None):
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
        change = "removed" if removed else "new" if state in ("??", "A ") else "edited"
        if details is not None:
            details.setdefault(path, change)
        if path in found or "U" in state or "T" in state or path.endswith("/") or "\n" in path or "\r" in path or (state[0] not in " ?" and state[1] != " ") or (
                not removed and (ledger.is_link(file) or not file.is_file())):
            left.add(path)
        else:
            found[path] = change
    # A file where a folder was, or the other way round, cannot be saved without the other half.
    gone = {path for path, change in found.items() if change == "removed"}
    folders = {}
    for path in gone:
        for i in range(1, path.count("/") + 1):
            folders.setdefault("/".join(path.split("/")[:i]), set()).add(path)
    for path in found.keys() - gone:
        parts = path.split("/")
        clash = {"/".join(parts[:i]) for i in range(1, len(parts))} & gone | folders.get(path, set())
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
    return stop.more.get("message") or record_sync.WORDS.get(stop.status) or memory_store.WORDS.get(stop.status) or record_sync.WORDS["git_unavailable"]


def save(root, chosen):
    """Commit the chosen files as they were shown: [{path, blob}]."""
    root = Path(root).resolve()
    wanted = {one["path"]: one["blob"] and one["blob"].encode() for one in chosen}
    if not wanted:
        return dict(status="ok", saved=0)
    try:
        with _saving(root) as (repo, store):
            changes, _ = _changes(repo)
            there = [path for path, blob in wanted.items() if blob]
            if any(path not in changes or (changes[path] == "removed") != (not blob) for path, blob in wanted.items()):
                raise Stop("notes_changed")
            if any((root / path).stat().st_size > LARGE_FILE for path in there):
                raise Stop("too_large")
            setting = app_settings.read()["secret_check"]
            if setting == "refuse" and any(_problem(root / path) for path in there):
                raise Stop("secret_note")
            stored = _blobs(repo, there, "-w")  # what is stored here is what is committed, whatever happens to the file now
            if any(stored[path] != wanted[path] for path in there):
                raise Stop("notes_changed")
            _commit(repo, store, wanted)
    except FileNotFoundError:
        return dict(status="notes_changed", message=record_sync.WORDS["notes_changed"])
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop))
    warned = {one["path"] for one in chosen if setting == "ask" and one.get("problem") in ("secret", "large", "unchecked")}
    _remember_selected(repo, wanted, warned)
    return dict(status="ok", saved=len(wanted))


@contextmanager
def _saving(root):
    if memory_store.upgrading(root):
        raise Stop("upgrading")
    store, repo = memory_store._store(root), record_sync._Repo(root)
    with memory_store._app_lock(store.local, wait=True):
        platform_dirs.require_save(root)
        if not repo.branch():
            raise Stop("no_branch")
        record_sync.finish_merge(repo, store)
        yield repo, store


def _commit(repo, store, wanted, stats=None):
    if not wanted:
        return
    head = repo.head()
    old = repo.entries("ls-tree", "-r", "-z", head) if head else {}
    modes = os.name != "nt" and repo.run("config", "--bool", "core.filemode").stdout.strip() != b"false"

    def mode(path):
        if modes:
            info = (repo.root / path).stat() if stats is None else stats[path]
            return b"100755" if info.st_mode & 0o100 else b"100644"
        return old[path][0] if path in old and old[path][0] in (b"100644", b"100755") else b"100644"

    record_sync.commit_exactly(repo, {path: (mode(path), blob) if blob else None for path, blob in wanted.items()}, "AIKB: save notes")
    with suppress(OSError):
        (store.local / SAVED).touch()


def _digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def _tool_folder(parts, environments=()):
    """The program folder, or the whole path for a loose file made by a program."""
    for i, part in enumerate(parts[:-1], 1):
        folder = "/".join(parts[:i])
        if part in ("__pycache__", ".pytest_cache", "node_modules", "site-packages") or folder in environments:
            return folder
    if parts[:3] == ["_tools", "aikb-search", ".venv"] and len(parts) > 3:
        return "/".join(parts[:3])
    if parts[:2] == ["_tools", "aikb-search"] and len(parts) == 3:
        if parts[2].startswith("aikb_index.db") or parts[2] == "index.log":
            return "/".join(parts)
    return None


def _environments(root, paths):
    folders = {parent.as_posix() for path in paths for parent in Path(path).parents if parent != Path(".")}
    return ({folder for folder in folders if (root / folder / "pyvenv.cfg").is_file()}
            | {path.rpartition("/")[0] for path in paths if path.endswith("/pyvenv.cfg")})


def _stat(file):
    try:
        return file.lstat()
    except OSError:
        return None


def _signature(info):
    return (info.st_size, info.st_mtime_ns, info.st_mode, info.st_ctime_ns) if info else None


def _reason(file, parts, kind, change, info, checking, environments=()):
    if _tool_folder(parts, environments):
        return "tool_files"
    if change == "removed":
        return "removed"
    if not info or not stat.S_ISREG(info.st_mode):
        return "git_only"
    if info.st_size > LARGE_FILE:
        return "too_large"
    if kind == "other":
        return "unknown_folder"
    if info.st_size > LARGE:
        return "unchecked"
    try:
        return _file_risk(file, checking) or "ready"
    except OSError:
        return "git_only"


def _groups(repo, checking):
    details = {}
    changes, left = _changes(repo, details)
    groups = {}
    from aikb_app.auto_sync import approved_notes

    approved = approved_notes(repo.root) if details else set()
    accepts_secret = checking and app_settings.read()["secret_check"] == "ask"
    environments = _environments(repo.root, details)
    for path in sorted(changes.keys() | left):
        file = repo.root / path
        parts = path.split("/")
        kind = "note" if _is_note(path) else "other"
        folder = "/".join(parts[:-1][:2])
        change = changes.get(path, details[path])
        info = _stat(file) if change != "removed" or path in left else None
        if path in left and change == "new" and _tool_folder(parts, environments):  # such as the links in a Python environment
            reason = "tool_files"
        else:
            reason = "git_only" if path in left else _reason(file, parts, kind, change, info, checking, environments)
        if approved and (reason == "unchecked" or reason == "secret" and accepts_secret):
            with suppress(Stop, OSError, subprocess.SubprocessError):
                if _blobs(repo, [path])[path].decode() in approved:
                    reason = "ready"
        if reason == "tool_files" and kind == "note":  # the README of a downloaded package is not the person's note
            folder, kind = "/".join(parts[:-1][:2]), "other"
        groups.setdefault((folder, kind, reason), []).append((path, change, info))
    return {"group-" + _digest(key): (key, rows) for key, rows in groups.items()}


def _seen(rows):
    return _digest([(path, change, _signature(info)) for path, change, info in rows])


def _group_view(id, key, rows):
    folder, kind, reason = key
    counts = dict(new=0, edited=0, removed=0)
    size = 0
    for _, change, info in rows:
        counts[change] += 1
        if info and stat.S_ISREG(info.st_mode):
            size += info.st_size
    return dict(id=id, title=folder, kind=kind, reason=reason, changes=counts, count=len(rows),
                bytes=size, sample=[path for path, _, _ in rows[:5]])


def _view_repo(root):
    if memory_store.upgrading(root):
        raise Stop("upgrading")
    return record_sync._Repo(root)


def overview(root, remote="origin"):
    root = Path(root).resolve()
    empty = dict(groups=[], seen={}, total=0, never_count=0, never_rules=0, left_out=0, left_out_sample=[], safe=False)
    if not filelock.git_executable() or not (root / ".git").exists():
        return dict(status="ok", **empty)
    try:
        repo = _view_repo(root)
        setting = app_settings.read()["secret_check"]
        groups = _groups(repo, setting != "off")
        patterns, never_count = sync_exclude.listed(repo)
        left_out = sync_exclude.left_out(repo, [path for path, *_ in note_list._all(root)])  # Git's own list of changes never names these
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop), **empty)
    return dict(status="ok", groups=[_group_view(id, key, rows) for id, (key, rows) in groups.items()],
                seen={id: _seen(rows) for id, (_, rows) in groups.items()}, total=sum(len(rows) for _, rows in groups.values()),
                safe=not groups and not never_count and not left_out and record_sync.safe_in_private_copy(repo, remote),
                never_count=never_count, never_rules=len(patterns), left_out=len(left_out), left_out_sample=left_out[:5], refuse=setting == "refuse",
                first=sum(len(rows) for (_, kind, _), rows in groups.values() if kind == "note") > MANY
                and not (memory_store._store(root).local / SAVED).exists())


def group_files(root, id, offset=0, limit=200):
    try:
        repo = _view_repo(Path(root).resolve())
        _, rows = _groups(repo, app_settings.read()["secret_check"] != "off").get(id, (None, []))
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop), files=[], total=0)
    offset, limit = max(0, offset), max(0, min(200, limit))
    return dict(status="ok", files=[path for path, _, _ in rows[offset:offset + limit]], total=len(rows))


def _store_batch(repo, paths, skipped):
    try:
        return _blobs(repo, paths, "-w")
    except Stop:
        if len(paths) == 1:
            skipped.append(dict(path=paths[0], reason="unreadable"))
            return {}
        middle = len(paths) // 2
        return _store_batch(repo, paths[:middle], skipped) | _store_batch(repo, paths[middle:], skipped)


def _unseen_risk(file, info):
    """What the groups do not tell about a file that is not a note: nobody has looked into it yet."""
    if info.st_size > LARGE:
        return "unchecked"
    try:
        return _file_risk(file)
    except OSError:
        return "unreadable"


def save_groups(root, ids, seen, sure=(), *, with_retry=False):
    """Commit whole groups. `sure`: files the person still wants after AIKB named them as risky."""
    root, sure = Path(root).resolve(), set(sure)
    wanted, stats, skipped, reviewed, warned = {}, {}, [], {}, set()
    try:
        with _saving(root) as (repo, store):
            setting = app_settings.read()["secret_check"]
            groups = _groups(repo, setting != "off")
            for id in dict.fromkeys(ids):
                if id not in groups or seen.get(id) != _seen(groups[id][1]):
                    raise Stop("notes_changed")
                (_, _, reason), rows = groups[id]
                reviewed[id] = rows
                for path, change, info in rows:
                    problem = reason
                    if reason == "tool_files":
                        problem = _reason(root / path, [], "note" if _is_note(path) else "other",
                                          change, info, setting == "refuse")
                    risk = None
                    if (reason in ("unknown_folder", "tool_files") and problem not in ("git_only", "too_large", "removed")
                            and setting != "off" and (setting == "refuse" or path not in sure)):
                        risk = _unseen_risk(root / path, info)
                    if risk:
                        skipped.append(dict(path=path, reason=risk))
                    elif problem in ("git_only", "too_large") or problem == "secret" and setting == "refuse":
                        skipped.append(dict(path=path, reason=problem))
                    elif change == "removed":
                        wanted[path] = None
                    else:
                        stats[path] = info
                        if problem in ("secret", "unchecked") or setting == "ask" and path in sure:
                            warned.add(path)
            paths = list(stats)
            for offset in range(0, len(paths), 256):
                wanted.update(_store_batch(repo, paths[offset:offset + 256], skipped))
            for path, blob in wanted.items():
                if blob and _signature(_stat(root / path)) != _signature(stats[path]):
                    raise Stop("notes_changed")
            _commit(repo, store, wanted, stats)
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop), saved=0, skipped=[])
    _remember_selected(repo, wanted, warned)
    result = dict(status="ok", saved=len(wanted), skipped=skipped)
    if with_retry and setting != "refuse" and setting != "off":
        risky = {one["path"] for one in skipped if one["reason"] in ("secret", "unchecked")}
        # Match only the unchanged remainder of the reviewed group on retry.
        # A fresh overview could silently accept edits made after the warning.
        retry = {id: _seen([row for row in rows if row[0] not in wanted])
                 for id, rows in reviewed.items() if any(row[0] in risky for row in rows)}
        if retry:
            result["retry_seen"] = retry
    return result


def _remember_selected(repo, wanted, warned):
    if wanted:
        from aikb_app.auto_sync import remember_selected

        with suppress(OSError, Stop, subprocess.SubprocessError):
            remember_selected(repo, wanted, warned)


def _whole_folders(title, chosen, rest, ignore_case):
    """The same choice in as few names as possible: the folder the person saw, or one inside it, stands for its files,
    also later ones, when it holds nothing else. Never a folder above it."""
    if not title:
        return sorted(chosen)
    key = record_sync.device_grants.same_name if ignore_case else str
    mixed = {key(parent.as_posix()) for path in rest for parent in Path(path).parents}
    names = set()
    for path in chosen:
        parts = path.split("/")
        names.add(next((folder + "/" for i in range(title.count("/") + 1, len(parts)) if key(folder := "/".join(parts[:i])) not in mixed), path))
    return sorted(names)


def never_sync(root, paths=(), group_ids=(), seen=None):
    root = Path(root).resolve()
    try:
        repo = _view_repo(root)
        store = memory_store._store(root)
        with memory_store._app_lock(store.local, wait=True):
            platform_dirs.require_save(root)
            if group_ids:
                groups = _groups(repo, app_settings.read()["secret_check"] != "off")
                if any(id not in groups or (seen or {}).get(id) != _seen(groups[id][1]) for id in group_ids):
                    raise Stop("notes_changed")
                tool_groups = [id for id in group_ids if groups[id][0][2] == "tool_files"]
                if tool_groups:
                    tracked = set(repo.paths("ls-files", "-z"))
                    everything = {path for _, rows in groups.values() for path, _, _ in rows}
                    ignore_case = repo.run("config", "--bool", "core.ignorecase").stdout.strip() == b"true"
                    ignored = set(repo.paths("ls-files", "-z", "--others", "--ignored", "--exclude-standard"))
                    environments = _environments(root, everything)
                paths = list(paths)
                for id in group_ids:
                    chosen = {path for path, _, _ in groups[id][1]}
                    if id in tool_groups:
                        rest = everything - chosen | tracked | ignored
                        by_folder = {}
                        for path in sorted(chosen):
                            folder = _tool_folder(path.split("/"), environments)
                            by_folder.setdefault(folder, set()).add(path)
                        for folder, names in by_folder.items():
                            paths.extend(_whole_folders(folder, names, rest, ignore_case))
                    else:
                        paths.extend(sorted(chosen))
            return sync_exclude.add(repo, paths)
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop))


def never_synced(root):
    try:
        repo = _view_repo(Path(root).resolve())
        patterns, count = sync_exclude.listed(repo)
        return dict(status="ok", patterns=patterns, count=count)
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop), patterns=[], count=0)


def sync_again(root, patterns):
    root = Path(root).resolve()
    try:
        repo = _view_repo(root)
        store = memory_store._store(root)
        with memory_store._app_lock(store.local, wait=True):
            platform_dirs.require_save(root)
            return sync_exclude.remove(repo, patterns)
    except Stop as stop:
        return dict(status=stop.status, message=_words(stop))


class NotesOwner:
    """The window's actions. Assistants have no way to call these."""

    @_backup_action
    def notes_look(self):
        return look(self.workspace_dir)

    @_backup_action
    def notes_save(self, chosen):
        return save(self.workspace_dir, chosen)


    @_backup_action
    def sync_overview(self, remote="origin"):
        return overview(self.workspace_dir, remote)

    @_backup_action
    def sync_group_files(self, id, offset=0, limit=200):
        return group_files(self.workspace_dir, id, offset, limit)

    @_backup_action
    def sync_save_groups(self, ids, seen, sure=()):
        return save_groups(self.workspace_dir, ids, seen, sure, with_retry=True)

    @_backup_action
    def sync_never(self, paths=(), group_ids=(), seen=None):
        return never_sync(self.workspace_dir, paths, group_ids, seen)

    @_backup_action
    def sync_never_list(self):
        return never_synced(self.workspace_dir)

    @_backup_action
    def sync_again(self, patterns):
        return sync_again(self.workspace_dir, patterns)
