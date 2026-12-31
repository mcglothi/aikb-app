"""The app's boundary to format 4 records in a format 3 workspace."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from collections import Counter
import errno
import hashlib
import json
import os
import sqlite3
from pathlib import Path
import time
import threading
import tempfile

from aikb_app import filelock, legacy_markdown, memory_sources, platform_dirs
from aikb_app.scope_names import Said
from aikb_app.storage import Store, tips
from aikb_app.storage.ledger import ReviewRequired, content, is_link, sync_dir, workspace_in, write_file
from aikb_app.storage.records import EXT, ID, REVISION, SCOPE, LATEST_VERSION, TAG_FIELDS, candidate, candidate_fields, candidates_of, encode, new_id, read, scopes_of, tag_key, topic_fields

tips.git_program = lambda: filelock.git_executable()

WORDS = {
    "access_changed": "This change was interrupted, and assistant access has changed since. Check who can read these memories, then finish or discard it.",
    "write_access_denied": "This assistant no longer has permission to propose in this scope.",
    "upgrading": "AIKB is being upgraded, or taken back to 1.x. Open the AIKB window to finish that first.",
    "disputed": "Two versions of this memory disagree. Open it and choose which one is right.",
    "rejected": "A memory still contains text that you rejected. Open it to edit or delete it.",
    "missing_parent": "Part of this memory's history has not arrived from your other computer yet. Sync again there, then here.",
    "missing_file": "The file of this memory is missing from the folder. AIKB can put it back.",
    "waiting_for_merge": "A change from another computer has arrived and is waiting for the next sync.",
    "damaged_record": "A memory file is damaged, so AIKB left it out. A backup may still have a good copy.",
    "unreadable_record": "A memory file cannot be opened. Another program may be using it. Close that program, then try again.",
    "invalid_record": "A memory file holds a change that AIKB does not accept, so it was left out.",
    "newer_version": "A newer AIKB saved this. Update AIKB on this computer to see it.",
    "unread_fetch": "Changes from your repository were downloaded but cannot be read yet. Sync again.",
    "records_folder_unavailable": "The folder with your memories cannot be found. If it is on another drive, connect it. Otherwise restore a backup.",
    "workspace_mismatch": "This folder's files belong to different AIKBs, so AIKB changed nothing. Restore a backup, or open the right folder.",
    "history_lost": "AIKB lost its private record of this folder on this computer, so it saves nothing here: a deleted memory could come back. Your files are still there. Open a fresh copy of your repository, or restore a backup into a new folder.",
    "busy": "AIKB is busy with another save. Try again in a moment.",
    "disk_full": "The disk is full, so AIKB could not finish this. Free some space, then try again.",
    "save_unavailable": "AIKB could not write to its folder, so it could not finish this. Check that the folder is there and that you may change it, then try again.",
    "unfinished": "This save has not finished.",
    "abandoned": "The save could not be cancelled. Look for the memory in your list to see whether it was saved.",
    "internal_error": "AIKB could not read your memories. The files were not changed. Close AIKB, open it again, and restore a backup if it happens twice.",
    "other_workspace": "Files from a different AIKB were found and left out.",
    "partial_operation": "Only part of a larger change has arrived. Sync again to get the rest.",
    "waiting_addition": "New memories have arrived. Sync once more to see them.",
}

# Memories in one bulk file. Each adds 11 letters to the file's name, and Windows stops at 259 for the whole path.
BULK_FILE = 4


def _bulk_file(folder, windows=os.name == "nt"):
    """How many memories a bulk file in this folder can hold, so that its path is not too long."""
    used = len(str(folder).encode("utf-16-le", "surrogatepass")) // 2  # Windows counts an emoji as two
    return max(1, min(BULK_FILE, (259 - used - len("/" + "x" * 26 + EXT)) // 11)) if windows else BULK_FILE


class Unavailable(ValueError):
    pass


class SaveUncertain(Exception):
    pass


def _format3_marker(workspace):
    try:
        return json.loads((Path(workspace) / ".aikb/workspace.json").read_text(encoding="utf-8")).get("format_version") == 3
    except (OSError, ValueError, AttributeError, RecursionError):
        return False


def upgrading(workspace):
    """Whether an upgrade, or going back, has started and is not finished. Nothing is saved or synced meanwhile."""
    return os.path.lexists(Path(workspace) / ".git/aikb-upgrade.json")


def is_format3(workspace):
    """AIKB's own records folder prevents a fallback to Markdown when the app marker is damaged.
    A folder that only shares the name, as in someone's 1.x notes, does not."""
    if _format3_marker(workspace):
        return True
    folder = Path(workspace) / "_records"
    try:
        return os.path.lexists(folder / "workspace.json") or any(p.suffix == EXT for p in folder.iterdir())
    except FileNotFoundError:
        return False
    except OSError:
        return True  # it cannot be read, so it cannot be ruled out


def _workspace_id(workspace):
    folder = Path(workspace) / "_records"
    marker = folder / "workspace.json"
    if not folder.is_dir() or is_link(folder) or not marker.is_file() or is_link(marker):
        return None
    with suppress(OSError):
        raw = content(marker)
        if raw is not None:
            return workspace_in(raw)
    return None


def _location(workspace, workspace_id=None):
    path = Path(workspace).resolve()
    try:
        info = path.stat()
        directory = [info.st_dev, info.st_ino]
    except FileNotFoundError:
        directory = [0, 0]
    loc = {"path": os.path.normcase(str(path)), "directory": directory}
    if workspace_id is None:
        workspace_id = _workspace_id(path)
    if workspace_id is not None:
        loc["workspace"] = workspace_id
    return loc


def local_dir(workspace):
    """A short app-data path, retaining state when the directory is renamed."""
    location = _location(workspace)
    workspace_id = location.get("workspace")
    root = platform_dirs.state_dir() / "records"
    key = hashlib.sha256(os.fsencode(location["path"])).hexdigest()[:32]
    default = root / key
    if workspace_id is not None:
        moved = None
        for marker in root.glob("*/location.json"):
            try:
                prior = json.loads(marker.read_text(encoding="utf-8"))
                if prior.get("workspace") != workspace_id:
                    continue
                if prior["path"] == location["path"]:
                    return marker.parent
                if (location["directory"][1] and prior["directory"] == location["directory"]
                        and (not Path(prior["path"]).exists() or _workspace_id(prior["path"]) != workspace_id)):
                    moved = marker.parent
            except (OSError, ValueError, KeyError, TypeError):
                continue
        if moved is not None:
            return moved
    if (default / "location.json").exists():
        # Another workspace owns the default state folder for this path.
        extra = workspace_id.encode("ascii") if workspace_id is not None else repr(location["directory"]).encode()
        candidate_dir = root / hashlib.sha256(os.fsencode(location["path"]) + b"\0" + extra).hexdigest()[:32]
        if (candidate_dir / "location.json").exists():
            candidate_dir = root / hashlib.sha256(
                os.fsencode(location["path"]) + b"\0" + extra + repr(location["directory"]).encode()
            ).hexdigest()[:32]
        return candidate_dir
    return default


def local_origin(workspace):
    """Keep older device-local files keyed by the same path after a move."""
    marker = local_dir(workspace) / "location.json"
    with suppress(OSError, ValueError, AttributeError, TypeError):
        origin = json.loads(marker.read_bytes()).get("origin")
        if isinstance(origin, str):
            return Path(origin)
    return Path(workspace).resolve()


_stores = {}
_stores_lock = threading.Lock()


def _directory_id(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def _store(workspace):
    workspace = Path(workspace).resolve()
    platform_dirs.require_workspace(workspace)
    folder = workspace / "_records"
    with _stores_lock:
        try:
            if not is_format3(workspace):
                raise ValueError("Format 3 workspace required")
            marker = folder / "workspace.json"
            if not folder.is_dir() or is_link(folder) or not marker.is_file() or is_link(marker):
                raise Unavailable("records_folder_unavailable")
            try:
                raw_marker = content(marker)
            except FileNotFoundError:
                raw_marker = None
            if raw_marker is None:
                raise Unavailable("records_folder_unavailable")
            workspace_id = workspace_in(raw_marker)
            if not workspace_id or not _format3_marker(workspace):
                raise Unavailable("workspace_mismatch")
            local = local_dir(workspace).resolve()
            key = (workspace, local)
            if local.is_relative_to(workspace):
                raise Unavailable("workspace_mismatch")
            local.mkdir(parents=True, exist_ok=True)
            identity = (_directory_id(workspace), _directory_id(folder), _directory_id(local))
        except (OSError, ValueError):
            for k in [k for k in _stores if k[0] == workspace]:
                _stores.pop(k, None)
            raise
        cached = _stores.get(key)
        if cached is None or cached[0] != identity:
            store = Store(workspace, local)
            store.abandoned_preparations = set()
            _stores[key] = (identity, store)
        else:
            store = cached[1]
        # Remember moves without making reads depend on writing app data.
        location = local / "location.json"
        current = _location(workspace, workspace_id)
        current["origin"] = str(workspace)
        with suppress(OSError, ValueError, AttributeError, TypeError):
            previous = json.loads(location.read_bytes())
            if previous.get("workspace") == workspace_id and isinstance(previous.get("origin"), str):
                current["origin"] = previous["origin"]
        raw = json.dumps(current).encode("utf-8")
        with suppress(OSError, Unavailable):
            if not current["directory"][1] or (location.exists() and location.read_bytes() == raw):
                return store
            with _app_lock(local, wait=False):
                if (_directory_id(workspace) == identity[0] == tuple(current["directory"])
                        and _workspace_id(workspace) == workspace_id):
                    _atomic_write(location, raw)
        return store


def _replace(source, target):
    deadline = time.monotonic() + 2
    while True:
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.02)


def _atomic_write(path, raw):
    fd, name = tempfile.mkstemp(dir=path.parent)
    os.close(fd)
    temp = Path(name)
    try:
        write_file(temp, raw)
        _replace(temp, path)
        sync_dir(path.parent)
    finally:
        temp.unlink(missing_ok=True)


@contextmanager
def _app_lock(local, *, wait):
    with (local / "app.lock").open("a+b") as lock:
        deadline = time.monotonic() + (30 if wait else 0)
        while True:
            try:
                filelock.lock_nb(lock.fileno())
                break
            except filelock.LockHeld:
                if time.monotonic() >= deadline:
                    raise Unavailable("busy")
                time.sleep(.02)
        try:
            yield
        finally:
            filelock.unlock(lock.fileno())


def _prepared(local):
    return sorted(local.glob("prepared*.json"))


def _why(path):
    with suppress(OSError, ValueError):
        return path.with_suffix(".reason").read_text(encoding="utf-8")
    return "unfinished"


def _remove_prepared(path):
    path.unlink(missing_ok=True)
    path.with_suffix(".reason").unlink(missing_ok=True)
    sync_dir(path.parent)


def storage_error(exc):
    code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
    if getattr(exc, "errno", None) in (errno.ENOSPC, errno.EDQUOT) or code == sqlite3.SQLITE_FULL:
        return "disk_full"
    if isinstance(exc, TimeoutError) or code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return "busy"
    if isinstance(exc, FileNotFoundError):
        return "records_folder_unavailable"
    return "save_unavailable"


def _finish(store, only=None, *, retry=False):
    reasons = {}
    for temp in store.local.glob("prepared*.tmp"):
        with suppress(OSError):
            temp.unlink(missing_ok=True)
    for path in _prepared(store.local):
        if only is not None and path != only:
            continue
        if path in store.abandoned_preparations or _why(path) == "abandoned":
            # Cleanup may have failed while the disk was unavailable. Never replay it in this process.
            with suppress(OSError):
                _remove_prepared(path)
                store.abandoned_preparations.discard(path)
            continue
        if not retry and _why(path) != "unfinished":
            continue
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            parts = record["records"] if "records" in record else [record]
            # Do not publish an intent after the device has lost withdrawal history.
            answer = store.recall(())
            if any(r.code == "history_lost" for r in answer.reasons):
                raise Unavailable("history_lost")
            if "records" in record:
                left = [part for part in parts if not _is_here(store, part)]
                if len(left) == len(parts) and not retry:
                    parts = []  # none of it was saved, so it never happened
                elif not retry and record.get("grants") != _grants_now(record):
                    raise Unavailable("access_changed")
                else:
                    for part in left:
                        store.check_save(part)
            for part in parts:
                store.save(part)
            _remove_prepared(path)
            continue
        except ReviewRequired as exc:
            why = "review_required: " + ", ".join(sorted(set(exc.problems.values())))
        except Unavailable as exc:
            why = str(exc)
        except (OSError, sqlite3.Error) as exc:
            why = storage_error(exc)
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            why = "invalid_record"
        except Exception:
            why = "save_unavailable"
        reasons[path] = why
        with suppress(OSError):
            _atomic_write(path.with_suffix(".reason"), why.encode("utf-8"))
    return reasons


@contextmanager
def _open(workspace, *, save=False, check_current=True):
    store = _store(workspace)
    if save:
        with _app_lock(store.local, wait=True):
            platform_dirs.require_save(store.root)
            if upgrading(workspace):
                raise Unavailable("upgrading")
            _finish(store)
            yield store
    else:
        # Only recovery of an actual pending save may take the app lock, and never wait for it.
        if any(_why(p) == "unfinished" for p in _prepared(store.local)):
            with suppress(OSError, Unavailable):
                with _app_lock(store.local, wait=False):
                    (platform_dirs.require_save if check_current else platform_dirs.require_workspace)(store.root)
                    _finish(store)
        yield store


def unfinished(workspace, *, check_current=True):
    """Owner-only pending intents, including ones that could not be decoded."""
    local = local_dir(workspace)
    reasons = {}
    fallback = "unfinished"
    if _prepared(local):
        try:
            store = _store(workspace)
            with _app_lock(local, wait=False):
                (platform_dirs.require_save if check_current else platform_dirs.require_workspace)(store.root)
                reasons = _finish(store)
        except Unavailable as exc:
            fallback = str(exc)
        except (OSError, ValueError) as exc:
            fallback = storage_error(exc)
    result = []
    for path in _prepared(local):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            entry = (record["records"][0] if "records" in record else record)["entries"][0]
            text, scope, kind, topic = entry.get("value"), next(iter(scopes_of(entry)), None), entry["kind"], entry.get("topic", "")
        except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError):
            text = scope = kind = topic = None
        why = reasons.get(path, _why(path))
        result.append(dict(id=path.stem, text=text, topic=topic, scope=scope, kind=kind, why=fallback if why == "unfinished" else why))
    return result


def discard_unfinished(workspace, pending_id=None):
    """Discard the owner's pending intents."""
    local = local_dir(workspace)
    if not local.exists():
        return
    with _app_lock(local, wait=True):
        platform_dirs.require_save(Path(workspace).resolve())
        for path in _prepared(local):
            if pending_id is None or path.stem == pending_id:
                _remove_prepared(path)


def retry_unfinished(workspace, pending_id):
    store = _store(workspace)
    with _app_lock(store.local, wait=True):
        platform_dirs.require_save(store.root)
        if upgrading(workspace):
            return {"status": "error", "message": WORDS["upgrading"]}
        path = next((p for p in _prepared(store.local) if p.stem == pending_id), None)
        if path is None:
            return {"status": "already_finished"}
        reasons = _finish(store, only=path, retry=True)
        return {"status": "error", "message": WORDS.get(reasons[path], reasons[path])} if path in reasons else {"status": "ok"}


def create_workspace(workspace):
    """Create an empty format 3 workspace for tests."""
    root = Path(workspace)
    root.mkdir(parents=True, exist_ok=True)
    marker = root / ".aikb/workspace.json"
    if marker.exists() or (root / "_records").exists():
        raise ValueError("Workspace already exists")
    store = Store.create(root, local_dir(root))
    marker.parent.mkdir(exist_ok=True)
    _atomic_write(marker, json.dumps({"format_version": 3, "workspace_id": new_id()}).encode())
    return store


ALREADY_HAVE = "You already have this"


def _save(store, record, step, *, guard=None):
    raw = encode(record)  # validate before recording a durable intent
    prepared = store.local / f"prepared-{record['nonce']}.json"
    temp = prepared.with_suffix(".tmp")
    item = read("", raw, record["workspace"])
    placed = False
    try:
        if guard is not None:
            return store.save(record, step=step, guard=guard)
        step("before_prepare")
        write_file(temp, json.dumps(record, ensure_ascii=False).encode("utf-8"))
        step("prepare_flushed")
        _replace(temp, prepared)
        placed = True
        step("prepare_placed")
        sync_dir(store.local)
        step("prepared")
        ref = store.save(record, step=step)
        step("saved")
        prepared.unlink()
        step("removed")
        sync_dir(store.local)
        step("finished")
        return ref
    except ReviewRequired as exc:
        with suppress(OSError):
            _atomic_write(prepared.with_suffix(".reason"),
                          ("review_required: " + ", ".join(sorted(set(exc.problems.values())))).encode("utf-8"))
        raise
    except Exception as exc:
        if not placed:
            raise
        # A reported failure must not replay on restart: remove the intent, or
        # return success if the record was already published before the error.
        published = store.folder / item.name
        with suppress(OSError):
            if published.read_bytes() == raw:
                with suppress(OSError):
                    _remove_prepared(prepared)
                return item.ref
        store.abandoned_preparations.add(prepared)
        try:
            _remove_prepared(prepared)
            store.abandoned_preparations.discard(prepared)
        except OSError:
            present = True
            with suppress(OSError):
                present = prepared.exists()
            if present:
                try:
                    _atomic_write(prepared.with_suffix(".reason"), b"abandoned")
                except OSError:
                    raise SaveUncertain(
                        "The save did not finish and could not be cancelled; this memory may still be saved later."
                    ) from exc
        raise
    finally:
        with suppress(OSError):
            temp.unlink(missing_ok=True)


def _make(store, *entries, **fields):
    return store.make(*entries, created_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), **fields)


def _scopes(scope):
    values = [scope] if isinstance(scope, str) else scope
    if (not isinstance(values, (list, tuple, set, frozenset)) or not values
            or not all(isinstance(s, str) and SCOPE.fullmatch(s) for s in values)):
        raise ValueError("Invalid scopes")
    return sorted(set(values))


def add(workspace, scope, text, *, tags=None, topic=None, step=lambda phase: None, with_revision=False, **fields):
    """Add an independent memory and return its ID."""
    scopes = _scopes(scope)
    if tags is not None:
        fields["tags_add"] = tags
    with _open(workspace, save=True) as store:
        workspace_id = _workspace_id(workspace)
        duplicates = [s for s in scopes if store.has_text(s, text)]
        if duplicates:
            if len(scopes) > 1:
                raise ValueError("A destination scope already has this text. Review the scopes before saving.")
            return ALREADY_HAVE
        keys = {s: candidate(workspace_id, s, text) for s in scopes}
        for key, value in candidate_fields(scopes, keys).items():
            fields.setdefault(key, value)
        memory = new_id()
        record = _make(store, dict(kind="add", memory=memory, scopes=scopes, value=text, **topic_fields(topic), **fields))
        ref = _save(store, record, step)
        return (memory, ref + ":0") if with_revision else memory


def _sourced_tip(detail):
    return max((h for h in detail["history"] if h["revision"] in detail["tips"] and h["entry"].get("source")),
               key=lambda h: (h["record"].get("created_at") or "", h["revision"]), default=None)


def _replace_entry(detail, memory, text, topic, fields, workspace_id):
    tips = detail["tips"]
    current = next(h["entry"] for h in detail["history"] if h["revision"] in tips)
    entry = dict(kind="replace", memory=memory, scopes=list(scopes_of(current)), value=text, parents=tips,
                 **topic_fields(current.get("topic") if topic is None else topic))
    sourced = _sourced_tip(detail)
    if sourced:
        entry.update(memory_sources.fields(sourced["entry"]))
    entry.update(fields)
    entry.update({k: current[k] for k in ("candidate", "candidates") if k in current})
    if len(entry["scopes"]) > 1 and not current.get("candidates"):
        # Early v5 records inferred the candidates from the old text.
        entry.pop("candidate", None)
        entry.update(candidate_fields(entry["scopes"], candidates_of(workspace_id, current)))
    return entry


def replace(workspace, memory, text, *, topic=None, step=lambda phase: None, expected=None, with_revision=False, **fields):
    """Replace a memory using its current tips and original candidate."""
    with _open(workspace, save=True) as store:
        detail = store.details(memory)
        if not detail or detail["value"] is None:
            raise ValueError("Memory is not available for replacement")
        if expected is not None and detail["tips"] != expected:
            raise ValueError("Memory changed since preview; refresh and try again")
        entry = _replace_entry(detail, memory, text, topic, fields, _workspace_id(workspace))
        ref = _save(store, _make(store, entry), step)
        return (memory, ref + ":0") if with_revision else memory


def confirm_source(workspace, memory, expected, revision):
    with _open(workspace, save=True) as store:
        detail = store.details(memory)
        if not detail or detail["value"] is None or detail["tips"] != expected:
            raise ValueError("This memory changed. Open it again.")
        latest = _sourced_tip(detail)
        if not latest:
            raise ValueError("The original is no longer there.")
        source = latest["entry"]["source"]
        current, _ = memory_sources.Reader(workspace).inspect(source)
        if current is None:
            raise ValueError("The original is no longer there.")
        if current != revision or current == source.get("revision"):
            raise ValueError("The note changed. Open the memory again.")
        entry = dict(latest["entry"], kind="replace", parents=expected, source=dict(source, revision=current))
        for field in TAG_FIELDS:
            entry.pop(field, None)
        return _save(store, _make(store, entry), lambda phase: None) + ":0"


def settle(workspace, memory, text, scope, *, expected, topic=None, step=lambda phase: None,
           service=None, preview=False, confirmation=None):
    """The owner chooses what a memory in conflict says. The record cites everything it settles."""
    with _open(workspace, save=True) as store:
        detail = store.details(memory)
        if not detail or detail["tips"] != expected:
            raise ValueError("Memory changed since preview; refresh and try again")
        scopes = _scopes(scope)
        if not set(scopes) <= {s for h in detail["history"] for s in scopes_of(h["entry"])}:
            raise ValueError("Choose scopes that this memory has had")
        if topic is None and text is not None:
            labels = {h["entry"].get("topic", "") for h in detail["history"]
                      if h["revision"] in expected and h["entry"].get("value") == text and scopes_of(h["entry"]) == tuple(scopes)}
            if len(labels) > 1:
                raise ValueError("Choose a topic for this memory.")
            topic = next(iter(labels), "")
        entry = store.outstanding(memory, text, scope)
        entry.update(topic_fields(topic))
        if text is not None:
            choices = [h for h in detail["history"] if h["revision"] in expected and
                       h["entry"].get("value") == text and scopes_of(h["entry"]) == tuple(scopes)]
            if choices:
                entry.update(memory_sources.fields(max(choices, key=lambda h: (h["record"].get("created_at") or "", h["revision"]))["entry"]))
        record = _make(store, entry)
        guard = None
        if record["version"] == LATEST_VERSION or preview or confirmation is not None:
            if service is None:
                if record["version"] == LATEST_VERSION:
                    raise ValueError("Current device grants are needed to resolve a shared memory")
            else:
                shares = store.affected(record, scopes=True)
                before, after = shares.get(memory, ((), ()))
                result, snapshot = _scope_preview(service, store, {memory: detail}, {memory: after},
                                                  before={memory: before})
                token = hashlib.sha256(json.dumps([result["confirmation"], record["entries"]], sort_keys=True).encode()).hexdigest()
                result["confirmation"] = token
                if preview:
                    return result
                if (before != after or confirmation is not None) and confirmation != token:
                    return dict(result, status="confirmation_required")
                guard = _grant_guard(service, snapshot)
        return _save(store, record, step, guard=guard) + ":0"


def delete(workspace, memory, *, step=lambda phase: None, expected=None):
    with _open(workspace, save=True) as store:
        detail = store.details(memory)
        if not detail or not detail["tips"]:
            raise ValueError("Unknown memory")
        if expected is not None and detail["tips"] != expected:
            raise ValueError("Memory changed since preview; refresh and try again")
        current = next(h["entry"] for h in detail["history"] if h["revision"] in detail["tips"])
        entry = dict(kind="delete", memory=memory, scopes=list(scopes_of(current)), parents=detail["tips"])
        return _save(store, _make(store, entry), step) + ":0"


BULK_LIMIT = 5000
OWNER_PAGE = 50


def change_many(workspace, rows, scope=None, *, step=lambda phase: None):
    """Apply the exact tips selected by the owner, with one app write lock."""
    if (not isinstance(rows, list) or len(rows) > BULK_LIMIT
            or any(not isinstance(row, dict) or not isinstance(row.get("memory"), str)
                   or not ID.fullmatch(row["memory"]) for row in rows)
            or scope is not None and (not isinstance(scope, str) or not SCOPE.fullmatch(scope))):
        raise ValueError("Invalid memory selection")
    revisions, entries, seen = [], [], set()
    with _open(workspace, save=True) as store:
        workspace_id = _workspace_id(workspace)
        items, _, _ = store.owner_snapshot()
        active = {item["memory"] for item in items if item["value"] is not None}
        details = store.details_many({row["memory"] for row in rows} & active)
        for row in rows:
            mid = row["memory"]
            detail = details.get(mid)
            if mid in seen or not detail or detail["tips"] != row.get("expected") or detail["tips"] != detail["active_tips"]:
                continue
            tips = detail["tips"]
            current = [h["entry"] for h in detail["history"] if h["revision"] in tips]
            states = [{k: v for k, v in entry.items() if k not in ("kind", "parents", *TAG_FIELDS)} for entry in current]
            if not states or any(state != states[0] for state in states[1:]) or scopes_of(states[0]) == (scope,):
                continue
            if scope is None:
                entries.append(dict(kind="delete", memory=mid, scopes=list(scopes_of(states[0])), parents=tips))
            else:
                if any(h["record"]["version"] == LATEST_VERSION for h in detail["history"] if "memory" in h["entry"]):
                    continue  # shared memories use the scope preview
                moved = dict(states[0], kind="resolve", scope=scope, parents=tips)
                moved.pop("scopes", None)
                if "candidate" in moved:
                    moved["candidate"] = candidate(workspace_id, scope, moved["value"])
                entries.append(moved)
            seen.add(mid)

        # The existing record format allows eight memory tags per file. Each file
        # is published atomically, and normal Git sync saves them together.
        size = _bulk_file(store.folder)
        for start in range(0, len(entries), size):
            revisions.extend(_save_many_record(store, entries[start:start + size], step))
    return dict(status="ok", count=len(revisions), skipped=len(rows) - len(revisions), revisions=revisions)


def _save_many_record(store, entries, step):
    while entries:
        record = _make(store, *entries)
        try:
            encode(record)
        except ValueError:
            if len(entries) == 1:
                return []
            middle = len(entries) // 2
            return _save_many_record(store, entries[:middle], step) + _save_many_record(store, entries[middle:], step)
        try:
            # Check before preparing it so a held move never becomes a pending save.
            if entries[0]["kind"] == "resolve":
                store.check_save(record)
        except ReviewRequired as exc:
            entries = [entry for entry in entries if entry["memory"] != exc.memory]
            continue
        ref = _save(store, record, step)
        return [f"{ref}:{i}" for i in range(len(entries))]
    return []


def _edit_details(store, rows):
    if (not isinstance(rows, list) or not rows or len(rows) > BULK_LIMIT
            or any(not isinstance(row, dict) or not isinstance(row.get("memory"), str)
                   or not ID.fullmatch(row["memory"]) for row in rows)):
        raise ValueError("Invalid memory selection")
    expected = {row["memory"]: row.get("expected") for row in rows}
    details = store.details_many(expected)
    if len(expected) != len(rows) or any(
            not (detail := details.get(mid)) or detail["tips"] != tips
            or detail["active_tips"] != tips or detail["value"] is None
            for mid, tips in expected.items()):
        raise ValueError("Memory changed since preview; refresh and try again")
    return details, expected


def _edit_entry(detail):
    current = next(h["entry"] for h in detail["history"] if h["revision"] in detail["tips"])
    return {k: v for k, v in current.items() if k not in TAG_FIELDS} | {
        "kind": "replace", "parents": detail["tips"]}


def _edit_records(store, entries, reason):
    """Use the existing multipart envelope to give a large edit one Undo."""
    chunks = []
    size = _bulk_file(store.folder)
    while entries:
        count = min(size, len(entries))
        while True:
            record = _make(store, *entries[:count], basis={"reason": reason})
            try:
                encode(record | {"operation": {"id": "a" * 26, "part": BULK_LIMIT, "of": BULK_LIMIT}})
            except ValueError:
                if count == 1:
                    raise
                count //= 2
            else:
                chunks.append(record)
                break
        entries = entries[count:]
    if len(chunks) > 1:
        operation = new_id()
        for part, record in enumerate(chunks, 1):
            record["operation"] = dict(id=operation, part=part, of=len(chunks))
    return chunks


def _is_here(store, record):
    return (store.folder / read("", encode(record), record["workspace"]).name).exists()


def _grants_now(plan):
    """What this device's assistants may read, as a digest, for an edit that changes who can read something."""
    if not plan.get("grants_path"):
        return None
    try:
        return hashlib.sha256(Path(plan["grants_path"]).read_bytes()).hexdigest()
    except FileNotFoundError:
        return ""


def _save_parts(store, records, expected, guard, *, step=lambda phase: None):
    """Several files for one edit. After a crash or a full disk the next start finishes the rest."""
    prepared = store.local / f"prepared-{records[0]['nonce']}.json"

    def ready():
        guard()
        plan = {"records": records, "grants_path": getattr(guard, "grants_path", None)}
        plan["grants"] = _grants_now(plan)
        _atomic_write(prepared, json.dumps(plan, ensure_ascii=False).encode("utf-8"))
    try:
        revisions = store.save_edits(records, expected, ready, step=step)
    except Exception:
        with suppress(OSError):
            if not any(_is_here(store, record) for record in records):
                _remove_prepared(prepared)  # nothing was saved, so nothing may follow later; _finish makes sure
        raise
    with suppress(OSError):  # all of it is saved; doing it again would change nothing
        _remove_prepared(prepared)
    return revisions


def _save_edits(store, entries, reason, expected, guard=lambda: None):
    with store.prepare_many():
        records = _edit_records(store, entries, reason)
    if not records:
        return dict(status="ok", count=0, revisions=[], revision=None)
    if len(records) == 1:
        revisions = store.save_edits(records, expected, guard)
    else:
        revisions = _save_parts(store, records, expected, guard)
    return dict(status="ok", count=len(revisions), revisions=revisions,
                revision=revisions[0] if revisions else None)


def set_tags(workspace, memory, expected, *, add=(), remove=()):
    return set_tags_many(workspace, [dict(memory=memory, expected=expected)], add=add, remove=remove)


def set_tags_many(workspace, rows, *, add=(), remove=()):
    from aikb_app.storage.records import _user_tags
    if not all(isinstance(labels, (list, tuple)) for labels in (add, remove)):
        raise ValueError("Invalid tags")
    add, remove = list(add), list(remove)
    if (any(labels and not _user_tags(labels) for labels in (add, remove))
            or set(map(tag_key, add)) & set(map(tag_key, remove))):
        raise ValueError("Invalid tags")
    with _open(workspace, save=True) as store:
        details, expected = _edit_details(store, rows)
        entries = []
        for detail in details.values():
            current = {tag_key(label): label for label in detail["tags"]}
            adds = [label for label in add if tag_key(label) not in current]
            removes = [label for label in remove if tag_key(label) in current]
            if adds or removes:
                entries.append(dict(_edit_entry(detail), tags_add=adds, tags_remove=removes))
        return _save_edits(store, entries, "edit tags", expected)


def _grant_snapshot(service):
    # Replacing the file also invalidates a preview if a grant was withdrawn and restored.
    path = getattr(service, "grants_path", None)
    with suppress(OSError):
        if path is not None:
            info = path.stat()
            return read_grants(service), (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)
    return read_grants(service), None


def _scope_preview(service, store, details, destinations, *, before=None):
    snapshot = _grant_snapshot(service)
    grants, _ = snapshot
    changes, totals = {}, {}
    for mid, after in sorted(destinations.items()):
        old = scopes_of(_edit_entry(details[mid])) if before is None else before[mid]
        gains, losses = [], []
        for assistant, grant in sorted(grants.items()):
            had, has = bool(permitted_scopes(grant, old)), bool(permitted_scopes(grant, after))
            if had != has:
                (gains if has else losses).append(assistant)
                totals.setdefault(assistant, dict(gains=0, losses=0))["gains" if has else "losses"] += 1
        changes[mid] = dict(before=list(old), after=list(after), gains=gains, losses=losses)
    state = {mid: detail["tips"] for mid, detail in details.items()}
    token = hashlib.sha256(json.dumps([str(store.local), _workspace_id(store.root), state, changes, snapshot],
                                     sort_keys=True).encode()).hexdigest()
    return dict(status="ok", computer="this computer", changes=changes, assistants=totals, confirmation=token), snapshot


def _scope_entries(store, details, destinations, skipped=None):
    """With a list for skipped, memories that cannot move are left as they are and named there."""
    entries, added = [], set()
    workspace_id = _workspace_id(store.root)
    with store.prepare_many():
        for mid, detail in details.items():
            entry = _edit_entry(detail)
            scopes = destinations[mid]
            new = set(scopes) - set(scopes_of(entry))
            if not new and tuple(scopes) == scopes_of(entry):
                continue
            keys = {candidate(workspace_id, scope, entry["value"]) for scope in new}
            taken = keys & added or any(store.has_text(scope, entry["value"], except_memory=mid) for scope in new)
            rejected = any(store.rejection_refs(entry["value"], scope, None) for scope in new)
            if skipped is not None and (taken or rejected):
                skipped.append(mid)
                continue
            if taken:
                raise ValueError("A destination scope already has this text. Review the scopes before saving.")
            if rejected:
                raise ValueError("A destination scope has rejected this text. Review the rejection before saving.")
            moved = store.outstanding(mid, entry["value"], scopes)
            for field in ("scope", "scopes", "candidate", "candidates"):
                entry.pop(field, None)
            entries.append(dict(entry, **moved))
            added.update(keys)
    return entries


def _tag_changes(labels, add, remove):
    current = set(map(tag_key, labels))
    fields = dict(tags_add=[t for t in add if tag_key(t) not in current], tags_remove=[t for t in remove if tag_key(t) in current])
    return fields if any(fields.values()) else {}


def _add_tag_changes(entries, details, changes):
    """Put tag changes into the same entries as a scope change, so one Undo covers both."""
    by_memory = {e["memory"]: e for e in entries}
    for mid, fields in changes.items():
        if any(fields.values()):
            by_memory[mid] = by_memory.get(mid) or _edit_entry(details[mid])
            by_memory[mid] = dict(by_memory[mid], **fields)
    return list(by_memory.values())


def edit_labels(service, rows, *, scopes_add=(), scopes_remove=(), tags_add=(), tags_remove=(), confirmation=None, save=False):
    """Tags and scopes of one or many memories, each keeping what the owner did not touch."""
    from aikb_app.storage.records import _user_tags
    lists = scopes_add, scopes_remove, tags_add, tags_remove
    if not all(isinstance(one, (list, tuple)) for one in lists):
        raise ValueError("Invalid tags or scopes")
    scopes_add, scopes_remove, tags_add, tags_remove = map(list, lists)
    if (any(not isinstance(s, str) or not SCOPE.fullmatch(s) for s in scopes_add + scopes_remove)
            or set(scopes_add) & set(scopes_remove)
            or set(map(tag_key, tags_add)) & set(map(tag_key, tags_remove))):
        raise ValueError("Invalid tags or scopes")
    if any(tags and not _user_tags(tags) for tags in (tags_add, tags_remove)):
        raise Said("A tag has up to 40 characters, on one line.")
    with _open(service.workspace_dir, save=True) as store:
        details, expected = _edit_details(store, rows)
        destinations = {mid: sorted((set(scopes_of(_edit_entry(d))) | set(scopes_add)) - set(scopes_remove)) for mid, d in details.items()}
        if not all(destinations.values()):
            raise Said("Each memory needs at least one scope.")
        moved = any(tuple(after) != scopes_of(_edit_entry(details[mid])) for mid, after in destinations.items())
        preview, snapshot = _scope_preview(service, store, details, destinations)
        used, labels = Counter(), {}
        for detail in details.values():
            for label in detail["tags"]:
                used[tag_key(label)] += 1
                labels.setdefault(tag_key(label), label)
        preview.update(moved=moved, tags=[dict(tag=labels[k], count=used[k]) for k in sorted(used)])
        if not save:
            return preview
        if moved and confirmation != preview["confirmation"]:
            return dict(preview, status="confirmation_required")
        skipped = []
        entries = _scope_entries(store, details, destinations, skipped if len(details) > 1 else None) if moved else []
        entries = _add_tag_changes(entries, details, {mid: _tag_changes(d["tags"], tags_add, tags_remove)
                                                      for mid, d in details.items() if mid not in skipped})
        if not entries:
            return dict(status="ok", count=0, revisions=[], revision=None, skipped=len(skipped))
        saved = _save_edits(store, entries, "edit scopes" if moved else "edit tags", expected,
                            _grant_guard(service, snapshot) if moved else lambda: None)
        return dict(saved, skipped=len(skipped))


def _scope_edit(service, rows, scopes, confirmation, *, save):
    scopes = _scopes(scopes)
    with _open(service.workspace_dir, save=True) as store:
        details, expected = _edit_details(store, rows)
        destinations = dict.fromkeys(details, scopes)
        preview, snapshot = _scope_preview(service, store, details, destinations)
        if not save:
            return preview
        if confirmation != preview["confirmation"]:
            return dict(preview, status="confirmation_required")
        entries = _scope_entries(store, details, destinations)
        return _save_edits(store, entries, "edit scopes", expected, _grant_guard(service, snapshot))


def _grant_guard(service, snapshot):
    def check():
        if _grant_snapshot(service) != snapshot:
            raise ValueError("Assistant access changed. Preview the scope change again.")
    check.grants_path = str(path) if (path := getattr(service, "grants_path", None)) is not None else None
    return check


def preview_scopes(service, memory, expected, scopes):
    return preview_scopes_many(service, [dict(memory=memory, expected=expected)], scopes)


def preview_scopes_many(service, rows, scopes):
    return _scope_edit(service, rows, scopes, None, save=False)


def set_scopes(service, memory, expected, scopes, *, confirmation):
    return set_scopes_many(service, [dict(memory=memory, expected=expected)], scopes, confirmation=confirmation)


def set_scopes_many(service, rows, scopes, *, confirmation):
    return _scope_edit(service, rows, scopes, confirmation, save=True)


def _latest_of(parents, history):
    """These parents without the ones that another of them already came after."""
    known = {h["revision"]: h["entry"].get("parents", ()) for h in history}
    older, pending = set(), [p for r in parents for p in known.get(r, ())]
    while pending:
        revision = pending.pop()
        if revision not in older:
            older.add(revision)
            pending.extend(known.get(revision, ()))
    return set(parents) - older


def _earlier(entry, basis, history):
    """What a memory was before this change: its earlier entry, or None. Raises ValueError if that is unclear."""
    parents = entry.get("parents", ())
    previous = {h["revision"]: h["entry"] for h in history if h["revision"] in parents and "memory" in h["entry"]}
    if entry["kind"] == "add" or not previous:
        if entry["kind"] in ("replace", "delete"):
            raise ValueError("An earlier version is unavailable")
        return None
    if entry["kind"] != "resolve" and len(previous) != len(parents):
        raise ValueError("An earlier version is unavailable")
    # An undo that also settled a rejection cites older versions too. Before it stood the change it undid.
    undone = previous.get(basis.get("reason", "").removeprefix("undo "))
    values = [{k: v for k, v in e.items() if k not in ("kind", "parents", *TAG_FIELDS)}
              for e in ([undone] if undone else [previous[r] for r in sorted(_latest_of(previous, history))])]
    if any(v != values[0] for v in values[1:]):
        raise ValueError("Earlier versions disagree; choose a version first")
    return values[0]


def can_undo(change, history):
    if change["entry"]["kind"] not in ("replace", "delete", "resolve"):
        return True
    try:
        _earlier(change["entry"], change["record"]["basis"], history)
    except ValueError:
        return False
    return True


def _undo_plan(store, revision):
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise ValueError("Invalid revision")
    ref, _, number = revision.partition(":")
    record, active, details_by_id = store.undo_details(revision)
    target = record["entries"][int(number)]
    kind = target["kind"]
    if not active:
        return {"status": "already_undone"}, None
    reason = "undo " + revision
    changed = False
    ids = set()
    if kind == "reject":
        if any(e["kind"] != "reject" for e in record["entries"]):
            raise ValueError("Rejection must stand alone")
        entry = dict(kind="dismiss", record=ref)
        ids.update(details_by_id)
    elif kind == "add" and "operation" in record:
        operation = record["operation"]["id"]
        entry = store.undo_entry(operation)
        for mid, detail in details_by_id.items():
            imported = [h for h in detail["history"] if h["record"].get("operation", {}).get("id") == operation]
            if not imported:
                continue
            ids.add(mid)
            if any(h["entry"].get("operation") == operation and h["entry"]["kind"] == "retract"
                   and h["active"] and not h["dismissed"] for h in detail["history"]):
                return {"status": "already_undone"}, None
            changed |= set(detail["tips"]) != {h["revision"] for h in imported}
    elif kind in ("add", "replace", "delete", "resolve"):
        mid = target["memory"]
        detail = details_by_id[mid]
        history = detail["history"]
        if any(h["active"] and not h["dismissed"] and h["record"]["basis"].get("reason") == reason
               for h in history):
            return {"status": "already_undone"}, None
        changed = detail["tips"] != [revision]
        prior = _earlier(target, record["basis"], history)
        reversed_tags = {k: v for k, v in store.reverse_tags(mid, revision).items() if v} if target.keys() & set(TAG_FIELDS) else {}
        if not prior or prior.get("value") is None:
            current = next(h["entry"] for h in history if h["revision"] in detail["tips"])
            entry = dict(kind="delete", memory=mid, scopes=list(scopes_of(current)), parents=detail["tips"])
        else:
            entry = dict(prior, kind="replace", parents=detail["tips"], **reversed_tags)
        current_scopes = {scopes_of(h["entry"]) for h in history if h["revision"] in detail["tips"]}
        if entry["kind"] == "replace" and current_scopes != {scopes_of(entry)}:
            resolved = store.outstanding(mid, entry["value"], scopes_of(entry))
            # Cite the earlier version itself. Its candidate can come from
            # different text if the memory had already been edited before the move.
            parents = set(resolved["parents"]) | set(target.get("parents", ()))
            original = entry.get("candidate")
            if original:
                parents.update(store.rejection_refs(entry["value"], entry["scope"], original))
                resolved["candidate"] = original
            entry = dict({k: v for k, v in entry.items() if k not in ("scope", "scopes")}, **resolved)
            entry["parents"] = sorted(parents)
        elif entry["kind"] == "replace" and len(detail["tips"]) > 1:
            entry = dict(entry, **store.outstanding(mid, entry["value"], scopes_of(entry), entry.get("candidates", entry.get("candidate"))))
    else:
        raise ValueError("This change cannot be undone")
    undo_record = _make(store, entry, basis={"reason": reason})
    if entry["kind"] == "replace":
        try:
            store.check_save(undo_record)
        except ReviewRequired as exc:
            if set(exc.problems.values()) != {"rejected"}:
                raise
            resolved = store.outstanding(entry["memory"], entry["value"], scopes_of(entry), entry.get("candidates", entry.get("candidate")))
            undo_record = _make(store, dict(entry, **resolved), basis={"reason": reason})
    affected = store.affected(undo_record)
    affected_topics = {m: pair for m, pair in store.affected(undo_record, topics=True).items()
                       if pair[0] != pair[1] and any(pair)}
    # Bind consent to the complete proposed change and current affected tips.
    ids.update(affected)
    if "memory" in entry:
        ids.add(entry["memory"])
    snapshot = {}
    for mid, detail in sorted(store.details_many(ids).items()):
        snapshot[mid] = [detail["tips"], [h["revision"] for h in detail["history"]
                                          if h["active"] and not h["dismissed"]]]
    token = hashlib.sha256(json.dumps([undo_record["entries"], affected, affected_topics, snapshot], sort_keys=True).encode()).hexdigest()
    return dict(status="ok", affected=affected, affected_topics=affected_topics, confirmation=token,
                needs_confirmation=changed or len(affected) > 1 or kind == "reject"), undo_record


def _edit_undo(store, revision, service):
    if not isinstance(revision, str) or not REVISION.fullmatch(revision):
        raise ValueError("Invalid revision")
    edits = store.edit_revisions(revision)
    if not edits:
        return None
    edit_ids = {rev for rev, _, _ in edits}
    details = store.details_many({entry["memory"] for _, entry, _ in edits})
    if any(h["active"] and not h["dismissed"] and h["record"]["basis"].get("reason", "")[5:] in edit_ids
           and h["record"]["basis"].get("reason", "").startswith("undo ")
           for detail in details.values() for h in detail["history"]):
        return dict(status="already_undone"), [], {}, lambda: None
    # Memories deleted since then stay deleted; the others go back.
    gone = {mid for mid, detail in details.items() if all(h["entry"]["kind"] == "delete" for h in detail["history"]
                                                          if h["revision"] in detail["tips"])}
    edits = [e for e in edits if e[1]["memory"] not in gone]
    rows = [dict(memory=mid, expected=detail["tips"]) for mid, detail in details.items() if mid not in gone]
    details, expected = _edit_details(store, rows)
    snapshot = None
    if edits[0][2] == "edit scopes":
        if service is None:
            raise ValueError("Current device grants are needed to undo a scope edit")
        if any(scopes_of(_edit_entry(details[e["memory"]])) != scopes_of(e) for _, e, _ in edits):
            raise ValueError("Scopes have changed since this edit")
        destinations = {}
        for _, entry, _ in edits:
            history = details[entry["memory"]]["history"]
            parents = _latest_of(entry["parents"], history)
            prior = {scopes_of(h["entry"]) for h in history if h["revision"] in parents
                     and h["entry"].get("value") is not None}
            if len(prior) != 1:
                raise ValueError("Earlier scopes disagree")
            destinations[entry["memory"]] = list(prior.pop())
        preview, snapshot = _scope_preview(service, store, details, destinations)
        with store.prepare_many():
            entries = _add_tag_changes(_scope_entries(store, details, destinations), details,
                                       {e["memory"]: store.reverse_tags(e["memory"], rev) for rev, e, _ in edits})
    else:
        with store.prepare_many():
            fields = {e["memory"]: store.reverse_tags(e["memory"], rev) for rev, e, _ in edits}
        entries = [dict(_edit_entry(details[mid]), **one) for mid, one in fields.items() if any(one.values())]
        preview = dict(status="ok")
    if not entries:
        return dict(status="already_undone"), [], {}, lambda: None
    token = hashlib.sha256(json.dumps([revision, expected, entries, preview.get("confirmation")],
                                     sort_keys=True).encode()).hexdigest()
    return dict(preview, confirmation=token, needs_confirmation=True), entries, expected, (
        _grant_guard(service, snapshot) if snapshot is not None else lambda: None)


def _undo_access(store, service, preview, record):
    if record is None or service is None or record["version"] != LATEST_VERSION:
        return preview, None
    shares = {mid: pair for mid, pair in store.affected(record, scopes=True).items() if pair[0] != pair[1]}
    if not shares:
        return preview, None
    details = store.details_many(shares)
    access, snapshot = _scope_preview(service, store, details, {mid: pair[1] for mid, pair in shares.items()},
                                      before={mid: pair[0] for mid, pair in shares.items()})
    token = hashlib.sha256((preview["confirmation"] + access["confirmation"]).encode()).hexdigest()
    return dict(preview | access, confirmation=token, needs_confirmation=True), _grant_guard(service, snapshot)


def preview_undo(workspace, revision, *, service=None):
    with _open(workspace, save=True) as store:
        edit = _edit_undo(store, revision, service)
        if edit:
            return edit[0]
        preview, record = _undo_plan(store, revision)
        return _undo_access(store, service, preview, record)[0]


def undo(workspace, revision, *, confirmation=None, service=None, step=lambda phase: None):
    with _open(workspace, save=True) as store:
        edit = _edit_undo(store, revision, service)
        if edit:
            preview, entries, expected, guard = edit
            if preview["status"] != "ok":
                return preview
            if confirmation != preview["confirmation"]:
                return dict(preview, status="confirmation_required")
            return _save_edits(store, entries, "undo " + revision, expected, guard)
        preview, record = _undo_plan(store, revision)
        preview, guard = _undo_access(store, service, preview, record)
        if record is None:
            return preview
        if (preview["needs_confirmation"] or confirmation is not None) and confirmation != preview["confirmation"]:
            return dict(preview, status="confirmation_required")
        ref = _save(store, record, step, guard=guard)
        return dict(preview, status="ok", revision=ref + ":0",
                    undoable=record["entries"][0]["kind"] in ("replace", "delete", "resolve"))


def _matching_memories(items, query, scope, show_deleted, tag):
    key = tag_key(tag)
    return [m for m in items if (show_deleted or not m["deleted"]) and _matches(m, query, scope)
            and (not key or any(tag_key(label) == key for label in m.get("tags", ())))]


def _matches(item, query, scope):
    return (not scope or scope in scopes_of(item)) and (
        not query or query in (item["text"] or "").casefold() or query in item.get("topic", "").casefold()
        or any(tag_key(query) in tag_key(label) for label in item.get("tags", ())))


def select_memories(workspace, query="", scope="", show_deleted=False, *, tag=""):
    with _open(workspace) as store:
        items, _, _ = store.owner_snapshot()
    rows = _matching_memories(items, query.casefold().strip(), scope, show_deleted, tag)
    if len(rows) > BULK_LIMIT:
        return dict(status="error", message="Search for 5,000 memories or fewer to select all.")
    return dict(status="ok", rows=[dict(memory=m["memory"], expected=m["tips"]) for m in rows])


def owner_memories(workspace, query="", scope="", show_deleted=False, after=None, sort="newest", *, tag=""):
    """A page of owner summaries, with counts and filter choices."""
    if sort not in ("newest", "oldest", "az", "scope"):
        raise ValueError("Invalid sort")
    if after is not None and not (isinstance(after, (list, tuple)) and len(after) == 3
                                  and all(isinstance(part, str) for part in after)):
        raise ValueError("Invalid page")
    with _open(workspace) as store:
        items, rejections, scopes = store.owner_snapshot()
    active_count = sum(m["value"] is not None for m in items)
    query = query.casefold().strip()
    newest = sort == "newest"

    def place(row):
        memory = row.get("memory")
        group = ("memory" if memory else "") if newest else ("" if memory else "rejection")
        key = row["date"] or ""
        if sort == "az":
            key = (row["text"] or "").casefold()
        elif sort == "scope":
            key = row["scope"] or ""
        return group, key, memory or row["revision"]

    rows = _matching_memories(items, query, scope, show_deleted, tag)
    total_memories = len(rows)
    if not tag_key(tag):
        rows += [r for r in rejections if _matches(r, query, scope)]
    tags = {}
    for m in items:
        if show_deleted or not m["deleted"]:
            for label in m.get("tags", ()):
                key = tag_key(label)
                prior = tags.get(key, dict(tag=label, count=0))
                tags[key] = dict(tag=min(label, prior["tag"]), count=prior["count"] + 1)
    # The next page starts below the last row shown, so a change made meanwhile cannot hide another row.
    if after is not None:
        anchor = tuple(after)
        rows = [row for row in rows if (place(row) < anchor if newest else place(row) > anchor)]
    rows = sorted(rows, key=place, reverse=newest)
    page = rows[:OWNER_PAGE]
    reader = None
    for row in page:
        source = row.get("source")
        if source:
            if reader is None:
                reader = memory_sources.Reader(workspace)
            revision, _ = reader.inspect(source)
            if revision is None:
                row["source_status"] = "missing"
            elif revision != source.get("revision"):
                row.update(source_status="changed", source_revision=revision)
    return dict(memories=[m for m in page if "memory" in m],
                rejections=[r for r in page if "revision" in r],
                scopes=scopes, used_scopes=sorted({s for m in items if not m["deleted"] for s in scopes_of(m)}), tags=[tags[key] for key in sorted(tags)], active_count=active_count, total_memories=total_memories if after is None else None,
                needs_review=sum(m["value"] is None and not m["deleted"] and set(m["reasons"]) != {"rejected"}
                                 for m in items),
                next_page=list(place(page[-1])) if len(rows) > OWNER_PAGE else None,
                warnings={code: WORDS.get(code, code) for m in page for code in m.get("reasons", [])})


def details(workspace, memory):
    """Owner-only history and details."""
    with _open(workspace) as store:
        return store.details(memory, readonly=True)


def _reason(code, memory=None):
    return {"code": code, "memory_id": memory, "message": WORDS.get(code, "Recall is incomplete.")}


def _failed(code):
    return {"memories": [], "complete": False, "reasons": [_reason(code)], "notices": []}


def _result(store, scopes, sources=None):
    answer = store.recall(scopes, topics=True, sources=sources, scope_sets=True)
    memories = []
    for memory, (visible, value, topic, (saved, imported)) in sorted(answer.values.items()):
        domain, _, project = min(visible).partition("/")
        # The shared search formatter uses the predicate as the topic.
        memories.append(dict(memory_id=memory, claim_id=memory, slot_key=memory,
                             domain=domain, project=project or None, value=value,
                             predicate=topic, kind="", section="", target_file="",
                             sources=[], user_corrected=False, saved=saved, imported=imported))
        if len(visible) > 1:
            memories[-1]["scopes"] = sorted(visible)
    return dict(memories=memories, complete=answer.complete,
                reasons=[_reason(r.code, r.memory) for r in dict.fromkeys(answer.reasons)],
                notices=[_reason(r.code, r.memory) for r in answer.notices])


def saved_day(memory):
    """" | saved 2026-10-03", in this computer's time zone, for the text an assistant gets. Empty if the record has no date.

    An imported memory was written at some time before its record was, so it says "saved before" the day it came in."""
    at = memory.get("saved") or ""
    if "T" in at:
        with suppress(ValueError, OverflowError, OSError):
            at = datetime.fromisoformat(at.replace("Z", "+00:00")).astimezone().isoformat()
    return f" | saved {'before ' if memory.get('imported') else ''}{at[:10]}" if at else ""


def recall(workspace, scopes, *, check_current=True, sources=None):
    """Recall only exact scopes, with completeness and safe reasons."""
    try:
        with _open(workspace, check_current=check_current) as store:
            return _result(store, set(scopes), sources)
    except Unavailable as exc:
        return _failed(str(exc))
    except (OSError, ValueError, sqlite3.Error):
        return _failed("internal_error")


def put_back(workspace):
    """Write again the memory files that this computer has had and that are now missing or damaged. Returns how many."""
    with _open(workspace, save=True) as store:
        return len(store.repair())


def known_scopes(workspace, *, check_current=True):
    """Known record scopes (including withheld records)."""
    try:
        with _open(workspace, check_current=check_current) as store:
            return set(store.scopes(readonly=True))
    except (OSError, ValueError, sqlite3.Error):
        return set()


def _valid_grant(grant):
    if not isinstance(grant, dict) or grant.get("mode") not in ("read-only", "read-write"):
        return False
    domains, projects = grant.get("domains"), grant.get("projects")
    if not isinstance(domains, list) or any(not isinstance(d, str) for d in domains):
        return False
    return projects is None or (isinstance(projects, list) and all(isinstance(p, str) for p in projects))


def _request_permitted(grant, domain=None, project=None):
    if not _valid_grant(grant) or grant.get("paused"):
        return False
    domains, projects = grant["domains"], grant.get("projects")
    if not domains or (projects is not None and not projects):
        return False
    if domain is not None and not isinstance(domain, str):
        return False
    if project is not None and not isinstance(project, str):
        return False
    if domain is None:
        return project is None or projects is None or project in projects
    base, sep, child = domain.partition("/")
    if base not in domains:
        return False
    if sep:
        child = child or None
        if project is not None and project != child:
            return False
        return projects is None or child in projects
    return project is None or projects is None or project in projects


def permitted_scopes(grant, known, domain=None, project=None):
    """Expand all projects against the current scopes, retaining exact matches."""
    if not _valid_grant(grant) or grant.get("paused"):
        return set()
    domains, projects = grant["domains"], grant.get("projects")
    allowed = set()
    for scope in known:
        base, _, child = scope.partition("/")
        child = child or None
        if base in domains and (projects is None or child in projects):
            if (domain is None or domain == base or domain == scope) and (project is None or project == child):
                allowed.add(scope)
    return allowed


def search_scopes(service):
    """Record and note scopes known at this moment."""
    root = service.workspace_dir
    if not _format3_marker(root):
        return set()
    try:
        meta = service._read_meta()
    except (OSError, ValueError):
        return set()
    known = known_scopes(root)
    for domain in legacy_markdown.available_domains(root, meta):
        known.add(domain)
        for file, _ in legacy_markdown._files(root, domain):
            project = legacy_markdown._project(file.relative_to(root), domain)
            if project:
                known.add(f"{domain}/{project}")
    return known


def read_grants(service):
    """Read the current device grants, failing closed on an invalid file."""
    try:
        data = service._load_grants()
        assistants = data.get("assistants")
        if data.get("format") == "aikb.grants/1" and isinstance(assistants, dict):
            return {a: g for a, g in assistants.items() if isinstance(g, dict)}
    except (OSError, ValueError, AttributeError):
        pass
    return {}


def _scope(match):
    return match["domain"] + ("/" + match["project"] if match["project"] else "")


def search(service, assistant, query, domain=None, project=None):
    """Rank permitted records and notes, then recheck recall and access.

    Where a file's details can hide a change, the notes behind the found memories are read again, as
    legacy_markdown.search does for the notes it found. Reading every linked note takes seconds there.
    """
    for _ in range(3):
        result, outdated = _search(service, assistant, query, domain, project)
        if not outdated:
            return result  # otherwise the reading above corrected what is remembered, so rank again
    result["matches"] = [m for m in result["matches"] if m.get("memory_id") not in outdated]
    return result


def _outdated(root, matches, sources):
    if memory_sources.note_cache.DETAILS_TELL or not sources:
        return set()
    reader, outdated = memory_sources.Reader(root), set()
    for memory in {m["memory_id"] for m in matches if "memory_id" in m}:
        for source, _, _ in sources.get(memory, ()):
            revision, _ = reader.inspect(source)
            if revision is not None and revision != source.get("revision"):
                outdated.add(memory)
    return outdated


def _search(service, assistant, query, domain, project):
    from aikb_app import semantic

    root = service.workspace_dir
    grant = read_grants(service).get(assistant, {})
    scopes = permitted_scopes(grant, search_scopes(service), domain, project)
    reader = None

    def check(scopes):
        nonlocal reader
        sources = {}
        result = recall(root, scopes, sources=sources)
        if sources:
            if reader is None:
                reader = memory_sources.Reader(root, exact=False)  # see _outdated
            reader.folders = {}  # every check looks at the folders again
            checked = {memory: [(source, *reader.inspect(source)) for source in entries]
                       for memory, entries in sources.items()}
            reader.folders = None
            result["memories"] = [m for m in result["memories"] if not any(
                revision is not None and revision != source.get("revision")
                for source, revision, _ in checked.get(m["memory_id"], ()))]
            return result, checked
        return result, {}

    first, _ = check(scopes)
    matches = []
    # Unknown and forbidden filters give the same empty answer.
    if scopes and not any(r["code"] in ("records_folder_unavailable", "workspace_mismatch") for r in first["reasons"]):
        matches = legacy_markdown.search(
            root, service._read_meta(), query, first["memories"],
            domains={s.partition("/")[0] for s in scopes}, domain=None, project=project,
            projects=None, scopes=scopes, meaning=semantic.Meaning(service, None),
            # Only where they are sure to be current.
            snapshots=reader.snapshots if reader and memory_sources.note_cache.DETAILS_TELL else None,
        )
    # Clean even on empty or keyword-only searches.
    semantic.forget_unreadable(service)
    known = search_scopes(service)
    current = permitted_scopes(read_grants(service).get(assistant, {}), known, domain, project)
    last, sources = check(current)
    grant = read_grants(service).get(assistant, {})
    final = permitted_scopes(grant, known, domain, project)
    if final != current:
        last, sources = check(final)
        # If access changes again, return nothing rather than chase a moving grant.
        grant = read_grants(service).get(assistant, {})
        if permitted_scopes(grant, known, domain, project) != final:
            final = set()
            last, sources = check(final)
    def ranked_fields(match):
        return (match["value"], match["predicate"], match.get("saved"), match.get("imported"),
                tuple(match.get("scopes", [_scope(match)])))

    live = {m["memory_id"]: ranked_fields(m) for m in last["memories"]}
    # Results were ranked together. If a ranked record was withdrawn or a
    # scope was revoked, even the surviving order may depend on that input.
    if scopes - final or any(m["memory_id"] not in live or
                             set(m.get("scopes", [_scope(m)])) - set(live[m["memory_id"]][-1])
                             for m in first["memories"]):
        matches = []
    matches = [m for m in matches if _scope(m) in final and
               ("memory_id" not in m or ranked_fields(m) == live.get(m["memory_id"]))]
    if sources:
        readable = permitted_scopes(grant, known)
        for match in matches:
            for source, _, visible in sources.get(match.get("memory_id"), ()):
                location = reader.location(source.get("note")) if visible else None
                if location:
                    _, scope, project = location
                    if scope + ("/" + project if project else "") in readable:
                        match["from"] = source["note"]
                        break
        # Keep the searchable note hit when it and a memory repeat the same text.
        passages = {(m["target_file"], m["value"].strip()) for m in matches if m["kind"] == "legacy-markdown"}
        matches = [m for m in matches if (m.get("from"), m["value"].strip()) not in passages]
    if not final and not _request_permitted(grant, domain, project):
        # No scope-specific reasons or workspace diagnostics for an unauthorized request.
        last = dict(complete=True, reasons=[], notices=[])
    if any(r["code"] in ("records_folder_unavailable", "workspace_mismatch") for r in last["reasons"]):
        matches = []
    mode = grant["mode"] if _valid_grant(grant) else "none"
    result = dict(status="ok", assistant=assistant, mode=mode,
                  allowed_domains=sorted({s.partition("/")[0] for s in final}), query=query,
                  matches=matches, complete=last["complete"], reasons=last["reasons"], notices=last["notices"])
    return result, _outdated(root, matches, sources)
