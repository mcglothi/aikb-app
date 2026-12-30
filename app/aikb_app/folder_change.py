"""Choose a workspace in the native picker, then confirm once."""
from contextlib import ExitStack, suppress
import errno
from functools import wraps
from hashlib import sha256
from inspect import signature
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from uuid import uuid4

from aikb_app import filelock, legacy_markdown, memory_store, messages, note_dates, platform_dirs, record_sync, show_file, upgrade
from aikb_app.m2.migrator import assess_cloud_sync_risk
from aikb_app.storage.ledger import sync_dir

OTHER_DISK = "That is on another disk. AIKB can only move its folder within the same disk for now."
OPEN_FOLDER = "Close your assistants and any program that uses this folder, then try again."
BUSY = "Wait for AIKB to finish its current work, then try again."
RESTART = "Close AIKB and open it again to use this folder. Restart your assistants too."
PINNED = "This window was opened with a --workspace setting. Change the folder there, or open AIKB without it."

RENAME_WAIT = 2 if os.name == "nt" else 0  # a virus scanner may hold a file for a moment

FINISH_WAIT = 10  # for the reading in the background: its Git command ends first, and Git can be slow to start on Windows


class Refused(ValueError):
    pass


class UnresolvedMove(platform_dirs.MissingWorkspace):
    def __init__(self, path):
        self.path = path
        super().__init__(platform_dirs.missing_workspace(path))


class MoveBackFailed(Refused):
    pass


def _rename(source, target):
    end = time.monotonic() + RENAME_WAIT
    while True:
        try:
            return os.rename(source, target)
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.1)


def _check(source, target, move):
    platform_dirs.require_workspace(source)
    if problem := platform_dirs.workspace_problem(target):
        raise Refused(problem)
    if not move:
        if target == source:
            raise Refused("This is already your AIKB folder.")
        if not (memory_store._format3_marker(target) and memory_store._workspace_id(target)):
            raise Refused("Choose a folder that already holds an AIKB 2.0 workspace.")
        return
    if source in target.parents:
        raise Refused("Choose a place outside your AIKB folder.")
    if os.path.lexists(target):
        raise Refused("A file or folder is already there. Choose another place.")
    if source.stat().st_dev != target.parent.stat().st_dev:
        raise Refused(OTHER_DISK)
    for parent in (target.parent, *target.parent.parents):
        if os.path.lexists(parent / ".git") or ((parent / "HEAD").is_file() and (parent / "objects").is_dir()):
            raise Refused("Choose a place outside the other Git repository.")
    git = source / ".git"
    if os.path.lexists(git) and (not git.is_dir() or git.is_symlink() or any((git / "worktrees").glob("*"))):
        raise Refused("This folder uses Git files kept elsewhere. Choose a different AIKB folder instead.")


def _move_record():
    return platform_dirs.base_dir() / "folder-move.json"


def _selection_lock():
    record = _move_record()
    record.parent.mkdir(parents=True, exist_ok=True)
    return upgrade.operation_lock(record.with_suffix(".lock"))


def _read_move(raw):
    move = json.loads(raw)
    return Path(move["from"]), Path(move["to"]), move["workspace"]


def _matching_paths(source, target, workspace_id):
    found = [p for p in (source, target) if workspace_id and memory_store._workspace_id(p) == workspace_id]
    return [target] if len(found) == 2 and platform_dirs.same_folder(source, target) else found


def _dismissed(raw):
    config = platform_dirs.load_config()
    return isinstance(config, dict) and config.get("dismissed_folder_move") == sha256(raw).hexdigest()


def _completed_move(record):
    try:
        raw = record.read_bytes()
        if _dismissed(raw):
            return True
        matches = _matching_paths(*_read_move(raw))
    except (OSError, ValueError, TypeError, KeyError):
        return False
    chosen = platform_dirs.configured_workspace()
    return len(matches) == 1 and chosen is not None and platform_dirs.same_folder(chosen, matches[0])


def _flush_parents(source, target):
    """Best effort: some folders cannot be opened for this, and the move itself is already done."""
    for parent in {source.parent, target.parent}:
        with suppress(OSError):
            sync_dir(parent)


def recover_move(requested=None):
    """Finish a recorded rename, or leave it for the missing-folder screen."""
    record = _move_record()
    if not record.exists():
        return
    source = platform_dirs.configured_workspace() or platform_dirs.default_workspace()

    def relevant(first, second):
        return requested is None or any(platform_dirs.same_folder(requested, p) for p in (first, second))

    if requested is not None:
        try:
            first, second, _ = _read_move(record.read_bytes())
        except (OSError, ValueError, TypeError, KeyError):
            return
        if not relevant(first, second):
            return

    try:
        with _selection_lock():
            try:
                raw = record.read_bytes()
            except FileNotFoundError:
                return
            if _dismissed(raw):
                with suppress(OSError):
                    record.unlink()
                return
            source, target, workspace_id = _read_move(raw)
            requested = requested or platform_dirs.configured_workspace()  # never finish the move of another AIKB
            if not relevant(source, target):
                return
            matches = _matching_paths(source, target, workspace_id)
            if len(matches) == 1:
                found = matches[0]
                _flush_parents(source, target)
                if platform_dirs.configured_workspace() != found:
                    platform_dirs.remember_workspace(found, moved_from=source)
                with suppress(OSError):
                    record.unlink()
                return
    except (OSError, ValueError, TypeError, KeyError, AttributeError, upgrade.Stop):
        pass
    raise UnresolvedMove(source)


def _choose(path, record):
    dismissed = None
    with suppress(OSError):
        dismissed = sha256(record.read_bytes()).hexdigest()
    platform_dirs.remember_workspace(path, dismissed_move=dismissed)
    with suppress(OSError):
        record.unlink(missing_ok=True)


def choose_workspace(path):
    with _selection_lock():
        platform_dirs.require_workspace(path)  # another window may have moved it just now
        _choose(path, _move_record())


def _change(source, target, move):
    _check(source, target, move)
    with _selection_lock(), ExitStack() as locks:
        record = _move_record()
        if record.exists() and not _completed_move(record):
            raise Refused("Close AIKB and open it again to finish the previous folder change.")
        workspace_id = memory_store._workspace_id(source)
        if memory_store._format3_marker(source) and workspace_id:
            store = memory_store._store(source)
            if (source / ".git").is_dir():
                locks.enter_context(upgrade.operation_lock(upgrade.lock_path(source, source / ".git")))
            locks.enter_context(upgrade.operation_lock(store.local / "sync.lock", "sync_running"))
            locks.enter_context(memory_store._app_lock(store.local, wait=False))
        elif move:
            raise Refused("AIKB could not read this workspace. Check its files and try again.")
        locks.enter_context(messages._locked(source, wait=False))
        if memory_store.upgrading(source):
            raise Refused(memory_store.WORDS["upgrading"])
        _check(source, target, move)
        if not move:
            _choose(target, record)
            return
        memory_store._atomic_write(record, json.dumps({
            "id": uuid4().hex, "from": str(source), "to": str(target), "workspace": workspace_id,
        }).encode("utf-8"))
        try:
            _rename(source, target)
        except OSError:
            with suppress(OSError):
                record.unlink()
            raise
        _flush_parents(source, target)
        try:
            platform_dirs.remember_workspace(target, moved_from=source)
        except Exception:
            if platform_dirs.configured_workspace() != target:
                try:
                    _rename(target, source)
                except OSError:
                    raise MoveBackFailed(f"AIKB could not save the new place or move the folder back. It is here now: {target}") from None
                _flush_parents(target, source)
                with suppress(OSError):
                    record.unlink()
                raise Refused("AIKB could not save the new place. Your folder was moved back.") from None
            return  # The config was replaced, but flushing it failed. Keep the recovery record.
        with suppress(OSError):  # startup can clear a record after config was saved
            record.unlink()


def _action(method):
    @wraps(method)
    def call(self, *args):
        try:
            return method(self, *args)
        except (Refused, platform_dirs.MissingWorkspace) as exc:
            return dict(status="error", message=str(exc))
        except (record_sync.Stop, memory_store.Unavailable, filelock.LockHeld):
            return dict(status="error", message=BUSY)
        except PermissionError:
            return dict(status="error", message=OPEN_FOLDER)
        except (OSError, subprocess.SubprocessError) as exc:
            return dict(status="error", message=OTHER_DISK if getattr(exc, "errno", None) == errno.EXDEV
                        else "AIKB could not change folders. Check that both places are available, then try again.")
    return call


class FolderOwner:
    @_action
    def folder_show(self):
        platform_dirs.require_workspace(self.workspace_dir)
        show_file.reveal(self.workspace_dir, folder=True)
        return dict(status="ok")

    @_action
    def folder_prepare(self, choice):
        self._folder_preview = None
        if getattr(self, "_explicit_workspace", False):
            raise Refused(PINNED)
        if choice not in ("move", "use"):
            return dict(status="error", message="Choose how to change folders.")
        picked = self._choose_path("folder")
        if not picked:
            return dict(status="cancelled")
        move = choice == "move"
        target = Path(picked).resolve()
        if move:
            target /= self.workspace_dir.name
        _check(self.workspace_dir, target, move)
        token = uuid4().hex
        self._folder_preview = (token, target, move)
        text = (f"From: {self.workspace_dir}\nTo: {target}" if move else
                f"Use: {target}\nYour current AIKB stays where it is. Access, waiting suggestions, and Sync belong to each folder.")
        if move and assess_cloud_sync_risk(target)["detected"]:
            text += "\n\nAIKB's folder may be inside a folder that a cloud service copies, such as OneDrive or iCloud. That can damage a Git repository, so AIKB does not upload from it."
        return dict(status="ready", change_id=token, text=text)

    def folder_cancel(self, change_id):
        preview = getattr(self, "_folder_preview", None)
        if preview and preview[0] == change_id:
            self._folder_preview = None
        return dict(status="cancelled")

    @_action
    def folder_run(self, change_id):
        preview = getattr(self, "_folder_preview", None)
        if not preview or preview[0] != change_id:
            return dict(status="error", message="Choose the folder again.")
        self._folder_preview = None
        state = self._backup_state()
        with state["lock"]:
            if state["busy"]:
                raise Refused(BUSY)
            _, target, move = preview
            result = dict(status="ok", message=RESTART, path=str(target))
            warmup = getattr(self.m1, "note_warmup", None) if move else None
            end = time.monotonic() + FINISH_WAIT
            try:
                if warmup:
                    warmup.close()
                if move and not note_dates.pause(self.workspace_dir, max(0, end - time.monotonic())):
                    raise Refused(BUSY)
                if warmup:
                    warmup.thread.join(max(0, end - time.monotonic()))
                    if warmup.thread.is_alive():
                        raise Refused(BUSY)
                _change(self.workspace_dir, target, move)
            except MoveBackFailed as exc:
                result["message"] = f"{exc} Close AIKB, open it again, and choose this folder. Restart your assistants too."
            except BaseException:
                if move:
                    note_dates.resume(self.workspace_dir)
                if warmup:
                    self.m1.note_warmup = legacy_markdown.NoteWarmup(self.m1, previous=warmup.thread)
                raise
            self._folder_changed = True
        self.stop_history()
        return result

    def folder_close(self):
        window = self._backup_state()["window"]
        if getattr(self, "_folder_changed", False) and window is not None:
            window.destroy()


def guard_bridge(cls):
    """Drain window calls before a change and reject calls once it succeeds."""
    def guard(method):
        @wraps(method)
        def call(self, *args, **kwargs):
            exclusive = method.__name__ in {"folder_run", "updates_install", "updates_install_restart"}
            with self._folder_gate:
                if getattr(self._b, "_folder_changed", False):
                    return dict(status="error", message=RESTART)
                if self._folder_calls < 0 or (exclusive and self._folder_calls):
                    return dict(status="error", message=BUSY)
                self._folder_calls = -1 if exclusive else self._folder_calls + 1
            client = "desktop" if not getattr(self._b, "_explicit_workspace", True) else None
            token = platform_dirs.workspace_client.set(client)
            try:
                return method(self, *args, **kwargs)
            except platform_dirs.WorkspaceChanged as exc:
                return dict(status="error", message=str(exc))
            finally:
                platform_dirs.workspace_client.reset(token)
                with self._folder_gate:
                    self._folder_calls = 0 if exclusive else self._folder_calls - 1
        call.__signature__ = signature(method)  # pywebview uses getfullargspec
        return call

    init = cls.__init__

    @wraps(init)
    def initialize(self, *args, **kwargs):
        self._folder_gate = threading.Lock()
        self._folder_calls = 0
        init(self, *args, **kwargs)

    cls.__init__ = initialize
    for name, method in vars(cls).items():
        if not name.startswith("_") and name != "folder_close" and callable(method):
            setattr(cls, name, guard(method))
    return cls
