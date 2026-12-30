"""Window-only backup, check, and restore actions for format 3 workspaces."""
from __future__ import annotations

from contextvars import copy_context
import datetime as dt
import errno
from functools import wraps
from pathlib import Path
import threading
from typing import Any

from aikb_app import archive, convert as ws_convert, memory_store as memories, platform_dirs, window_end
from aikb_app.record_owner import OWNER_ERRORS, error_message
from aikb_app.storage import ledger
from aikb_app.storage.records import new_id

LEFT_OUT_REASONS = {
    "link": "skipped because it is a symbolic link or shortcut",
    "unreadable": "could not be read (check file permissions)",
    "not_regular": "skipped because it is not a regular file",
    "own_name": "skipped because Windows or a Mac could take its name for one of AIKB's own folders",
}

_NON_FATAL_CODES = frozenset({"damaged_note", "damaged_record"})
_PROBLEM_MESSAGES = {
    "not_a_zip": "This file is not a valid AIKB backup zip.",
    "zip_bomb": "AIKB does not open this backup, because something in it is unsafe.",
    "unsafe_path": "AIKB does not open this backup, because a file in it would land outside the folder you choose.",
    "unsafe_link": "AIKB cannot restore this backup, because it holds a link or a special file. AIKB never makes backups like that.",
    "duplicate_entry": "AIKB cannot restore this backup, because it holds the same file twice. AIKB never makes backups like that.",
    "path_collision": "AIKB cannot restore this backup, because a file and a folder in it have the same name.",
    "forbidden_file": "AIKB cannot restore this backup, because it holds a file that only AIKB itself may write.",
    "missing_manifest": "This zip file is not an AIKB backup, or part of it is missing.",
    "unsupported_version": "This backup was made by a different version of AIKB. Update AIKB, then try again.",
    "invalid_manifest": "This backup is damaged: its list of files cannot be read. Try an older backup.",
    "missing_workspace_marker": "This backup is damaged: the file that says which AIKB it belongs to is missing. Try an older backup.",
    "invalid_workspace_marker": "This backup is damaged: the file that says which AIKB it belongs to cannot be read. Try an older backup.",
    "extra_entry": "AIKB cannot restore this backup, because files were added to it after it was made.",
}


class _WindowClosing(Exception):
    """Raised when the AIKB window closes while a backup or restore is running."""


def _describe_left_out(item: dict[str, Any]) -> dict[str, str]:
    path = str(item.get("path", ""))
    reason = str(item.get("reason", ""))
    return {
        "path": path,
        "reason": reason,
        "reason_text": LEFT_OUT_REASONS.get(reason, reason or "could not be included"),
    }


def _describe_problem(problem: dict[str, Any]) -> dict[str, str]:
    code = str(problem.get("code", ""))
    path = problem.get("path")
    if code == "damaged_note":
        msg = f"Damaged note: {path}" if path else "A note in this backup is damaged."
    elif code == "damaged_record":
        msg = str(problem.get("message") or "A memory record in this backup is damaged.")
    else:
        msg = _PROBLEM_MESSAGES.get(code, str(problem.get("message") or "This backup is not valid."))
    out = {"code": code, "message": msg}
    if path is not None:
        out["path"] = str(path)
    return out


def backup_error_message(exc: Exception) -> str:
    if isinstance(exc, platform_dirs.WorkspaceChanged):
        return str(exc)
    if isinstance(exc, _WindowClosing):
        return "Cancelled because the AIKB window closed."
    if isinstance(exc, archive.WorkspaceChangedError):
        return "Something in your AIKB changed while the backup was running. Wait for a save or sync to finish, then try again."
    if isinstance(exc, FileExistsError):
        return "That file already exists. Choose a new file name so AIKB does not overwrite an older backup."
    if isinstance(exc, FileNotFoundError):
        return "The selected backup file could not be found."
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "Not enough free disk space. Free up space or choose another drive and try again."
    if isinstance(exc, PermissionError):
        return "AIKB does not have permission to read or write that location. Check folder permissions."
    if isinstance(exc, ws_convert.WorkspaceChangedError):
        return "Something in your AIKB changed since you looked. Look again first."
    if isinstance(exc, ws_convert.ConvertError):
        return str(exc)
    if isinstance(exc, archive.ArchiveError):
        text = str(exc)
        if "non-empty" in text or "link" in text:
            return "Choose an empty or new folder for the restore."
        if "outside workspace" in text:
            return "Choose a place outside your AIKB folder."
        return f"Backup action could not finish: {text}"
    return error_message(exc)


def _normalize_dialog_result(res: Any) -> str | None:
    if not res:
        return None
    if isinstance(res, (list, tuple)):
        return str(res[0]) if res else None
    return str(res)


def _backup_action(method):
    @wraps(method)
    def action(self, *args, **kwargs):
        try:
            return method(self, *args, **kwargs)
        except (_WindowClosing, archive.ArchiveError, ws_convert.ConvertError, *OWNER_ERRORS) as exc:
            return {"status": "error", "message": backup_error_message(exc)}
    return action


class BackupOwner:
    """Mixin on Aikb2PreviewBackend for format 3 window-only backup and restore."""

    def _backup_state(self) -> dict[str, Any]:
        state = getattr(self, "_backup_owner_state", None)
        if state is None:
            state = {
                "lock": threading.Lock(),
                "busy": False,
                "closing": threading.Event(),
                "worker": None,
                "pending": {},
                "pending_convert": {},
                "finished": None,
                "window": None,
                "dialogs": None,
                "step_hook": None,
            }
            self._backup_owner_state = state
        return state

    def attach_backup_window(self, window: Any) -> None:
        state = self._backup_state()
        state["window"] = window
        window_end.let_go(window)
        events = getattr(window, "events", None)
        closing = getattr(events, "closing", None)
        if closing is not None:
            try:
                closing += self.cancel_backup_work
            except TypeError:
                pass

    def set_backup_dialogs(self, dialogs: Any) -> None:
        self._backup_state()["dialogs"] = dialogs

    def cancel_backup_work(self) -> None:
        self.stop_history()
        self._backup_state()["closing"].set()
        self.updates_install_cancel()
        signin = self.__dict__.get("_github_signin")
        if signin is not None:
            signin.cancel()

    def close_backup_work(self, timeout: float = 5.0) -> None:
        self.close_history()
        state = self._backup_state()
        state["closing"].set()
        self.updates_install_cancel()
        with state["lock"]:
            worker = state["worker"]
        if worker is not None and worker.is_alive():
            worker.join(timeout=timeout)

    def _choose_path(self, kind: str, *, save_filename: str = "", file_types: tuple[str, ...] = ()) -> str | None:
        state = self._backup_state()
        if state["dialogs"] is not None:
            return _normalize_dialog_result(
                state["dialogs"](kind, save_filename=save_filename, file_types=file_types)
            )
        window = state["window"]
        if window is None:
            raise archive.ArchiveError("Backup dialogs are only available in the AIKB window.")
        import webview

        if kind == "save":
            res = window.create_file_dialog(
                webview.FileDialog.SAVE,
                save_filename=save_filename,
                file_types=file_types,
            )
        elif kind == "open":
            res = window.create_file_dialog(
                webview.FileDialog.OPEN,
                allow_multiple=False,
                file_types=file_types,
            )
        elif kind == "folder":
            res = window.create_file_dialog(webview.FileDialog.FOLDER)
        else:
            raise ValueError(f"Unknown dialog kind: {kind}")
        return _normalize_dialog_result(res)

    def _run_worker(self, fn):
        state = self._backup_state()
        with state["lock"]:
            if state["busy"]:
                return None, {"status": "error", "message": "Another backup or restore is already running."}
            state["busy"] = True
        box: dict[str, Any] = {}

        def target():
            try:
                box["value"] = fn()
            except BaseException as exc:
                box["error"] = exc

        thread = threading.Thread(target=copy_context().run, args=(target,), name="aikb-backup-worker", daemon=False)
        with state["lock"]:
            state["worker"] = thread
        thread.start()
        thread.join()
        with state["lock"]:
            state["worker"] = None
            state["busy"] = False
        if "error" in box:
            raise box["error"]
        return box.get("value"), None

    def _step_callback(self):
        state = self._backup_state()
        hook = state["step_hook"]

        def step(phase: str) -> None:
            if hook is not None:
                hook(phase)
            if state["closing"].is_set():
                raise _WindowClosing()

        return step

    def _target_problem(self, raw_target: str) -> tuple[Path | None, str | None]:
        raw = Path(raw_target).expanduser()
        if ledger.is_link(raw):
            return None, "Choose an empty or new folder, not a link."
        target = raw.resolve()
        ws = self.workspace_dir.expanduser().resolve()
        if target == ws or ws in target.parents or target in ws.parents:
            return None, "AIKB does not restore over the AIKB you have open. Choose an empty or new folder."
        if target.exists():
            if not target.is_dir():
                return None, "The chosen destination is a file, not a folder. Choose an empty or new folder."
            try:
                if any(target.iterdir()):
                    return None, "The chosen folder is not empty. Choose an empty or new folder so nothing is overwritten."
            except OSError:
                return None, "AIKB cannot read the chosen folder. Check folder permissions."
        return target, None

    @_backup_action
    def backup_create(self) -> dict[str, Any]:
        # Checking and restoring work without the open workspace: a lost one is why people restore.
        if not self.workspace_dir.is_dir():
            return {"status": "error", "message": memories.WORDS["records_folder_unavailable"]}
        if not memories.is_format3(self.workspace_dir):
            return {"status": "error", "message": "This AIKB uses the older storage. Upgrade it first."}
        suggested = f"AIKB-backup-{dt.date.today().isoformat()}.zip"
        chosen = self._choose_path("save", save_filename=suggested, file_types=("ZIP archive (*.zip)",))
        if not chosen:
            return {"status": "cancelled"}
        dest = Path(chosen).expanduser().resolve()
        ws = self.workspace_dir.expanduser().resolve()
        if dest == ws or ws in dest.parents:
            return {"status": "error", "message": "Choose a place outside your AIKB folder for the backup."}
        res, busy = self._run_worker(lambda: archive.create(ws, dest, step=self._step_callback()))
        if busy is not None:
            return busy
        complete = bool(res["complete"])
        return {
            "status": "ok" if complete else "incomplete",
            "complete": complete,
            "verified": True,
            "archive_path": res["archive_path"],
            "created_at": res["created_at"],
            "notes_count": res["notes_count"],
            "records_count": res["records_count"],
            "left_out": [_describe_left_out(item) for item in res["left_out"]],
        }

    @_backup_action
    def backup_check(self) -> dict[str, Any]:
        chosen = self._choose_path("open", file_types=("ZIP archive (*.zip)",))
        if not chosen:
            return {"status": "cancelled"}
        backup_path = Path(chosen).expanduser().resolve()
        report, busy = self._run_worker(lambda: archive.inspect(backup_path))
        if busy is not None:
            return busy
        problems = [_describe_problem(p) for p in report["problems"]]
        fatal = [p for p in problems if p["code"] not in _NON_FATAL_CODES]
        intact = bool(report["ok"])
        complete = bool(report["complete"])
        if intact and complete:
            status = "ok"
        elif intact:
            status = "incomplete"
        elif not fatal and (report["damaged_notes"] or report["damaged_records"]):
            status = "damaged"
        else:
            status = "invalid"
        return {
            "status": status,
            "ok": intact,
            "intact": intact,
            "complete": complete,
            "can_restore": not fatal,
            "archive_path": str(backup_path),
            "created_at": report["created_at"],
            "notes_count": report["notes_count"],
            "records_count": report["records_count"],
            "left_out": [_describe_left_out(item) for item in report["left_out"]],
            "damaged_notes": list(report["damaged_notes"]),
            "damaged_records": list(report["damaged_records"]),
            "problems": problems,
        }

    @_backup_action
    def backup_restore_prepare(self) -> dict[str, Any]:
        chosen_file = self._choose_path("open", file_types=("ZIP archive (*.zip)",))
        if not chosen_file:
            return {"status": "cancelled"}
        chosen_folder = self._choose_path("folder")
        if not chosen_folder:
            return {"status": "cancelled"}
        target, problem = self._target_problem(chosen_folder)
        if problem:
            return {"status": "error", "message": problem}
        backup_path = Path(chosen_file).expanduser().resolve()
        report, busy = self._run_worker(lambda: archive.inspect(backup_path))
        if busy is not None:
            return busy
        problems = [_describe_problem(p) for p in report["problems"]]
        fatal = [p for p in problems if p["code"] not in _NON_FATAL_CODES]
        if fatal:
            return {
                "status": "error",
                "message": fatal[0]["message"],
                "backup_path": str(backup_path),
                "target_path": str(target),
                "problems": problems,
            }
        damaged_notes = list(report["damaged_notes"])
        damaged_records = list(report["damaged_records"])
        restore_id = new_id()
        state = self._backup_state()
        with state["lock"]:
            state["pending"].clear()
            state["pending"][restore_id] = (backup_path, target)
        return {
            "status": "damaged" if (damaged_notes or damaged_records) else "ready",
            "restore_id": restore_id,
            "backup_path": str(backup_path),
            "target_path": str(target),
            "created_at": report["created_at"],
            "notes_count": report["notes_count"],
            "records_count": report["records_count"],
            "complete": bool(report["complete"]),
            "left_out": [_describe_left_out(item) for item in report["left_out"]],
            "damaged_notes": damaged_notes,
            "damaged_records": damaged_records,
            "problems": problems,
        }

    @_backup_action
    def backup_restore_run(self, restore_id: str, accept_damage: bool = False) -> dict[str, Any]:
        if not isinstance(restore_id, str) or not restore_id:
            return {"status": "error", "message": "This restore preview is no longer available. Choose the backup and folder again."}
        state = self._backup_state()
        with state["lock"]:
            pair = state["pending"].get(restore_id)
        if pair is None:
            return {"status": "error", "message": "This restore preview is no longer available. Choose the backup and folder again."}
        backup_path, target = pair
        _, problem = self._target_problem(str(target))
        if problem:
            with state["lock"]:
                state["pending"].pop(restore_id, None)
            return {"status": "error", "message": problem}
        try:
            res, busy = self._run_worker(
                lambda: archive.restore(
                    backup_path,
                    target,
                    accept_damage=(accept_damage is True),
                    step=self._step_callback(),
                )
            )
        except archive.ArchiveDamage as exc:
            return {
                "status": "damage_confirmation_required",
                "restore_id": restore_id,
                "message": "This backup has damaged files. Confirm separately to restore only the intact files.",
                "damaged_notes": list(exc.damaged_notes),
                "damaged_records": list(exc.damaged_records),
            }
        if busy is not None:
            return busy
        with state["lock"]:
            state["pending"].pop(restore_id, None)
            state["finished"] = res["destination"]
        return {
            "status": "ok",
            "destination": res["destination"],
            "created_at": res["created_at"],
            "notes_restored": res["notes_restored"],
            "records_restored": res["records_restored"],
            "skipped_notes": list(res["skipped_notes"]),
            "damaged_records": list(res["damaged_records"]),
            "renamed": list(res["renamed"]),
            "complete": bool(res["complete"]),
            "left_out": [_describe_left_out(item) for item in res["left_out"]],
        }

    @_backup_action
    def backup_restore_cancel(self, restore_id: str = "") -> dict[str, Any]:
        state = self._backup_state()
        with state["lock"]:
            if restore_id:
                state["pending"].pop(restore_id, None)
            else:
                state["pending"].clear()
        return {"status": "cancelled"}

    @_backup_action
    def open_finished_folder(self) -> dict[str, Any]:
        """Use the folder that was just restored or converted from the next start on. The page cannot name another."""
        with self._backup_state()["lock"]:
            folder = self._backup_state()["finished"]
        if not folder or not Path(folder).is_dir():
            return {"status": "error", "message": "That folder is no longer there."}
        problem = platform_dirs.workspace_problem(Path(folder))
        if problem:
            return {"status": "error", "message": problem}
        from aikb_app import folder_change  # it imports modules that import this one
        folder_change.choose_workspace(Path(folder))
        return {"status": "ok", "message": "Close AIKB and open it again to use the new folder. Restart your assistants too."}

    @_backup_action
    def convert_preview(self) -> dict[str, Any]:
        if memories.is_format3(self.workspace_dir):
            return {"status": "error", "message": "This AIKB already uses the new storage."}
        if getattr(self.m1, "legacy_1x", False):
            return {"status": "error", "message": "Upgrade this 1.x workspace first; then convert a copy."}
        chosen_folder = self._choose_path("folder")
        if not chosen_folder:
            return {"status": "cancelled"}
        target, problem = self._target_problem(chosen_folder)
        if problem:
            return {"status": "error", "message": problem}
        plan, busy = self._run_worker(lambda: ws_convert.preview(self.workspace_dir, target))
        if busy is not None:
            return busy
        convert_id = new_id()
        state = self._backup_state()
        with state["lock"]:
            state["pending_convert"].clear()
            state["pending_convert"][convert_id] = (target, plan["confirmation"])
        return {"status": "ready", "convert_id": convert_id, **plan}

    @_backup_action
    def convert_run(self, convert_id: str, renames: dict[str, str] | None = None) -> dict[str, Any]:
        if not isinstance(convert_id, str) or not convert_id:
            return {"status": "error", "message": "This conversion preview is no longer available. Choose a folder and preview again."}
        state = self._backup_state()
        with state["lock"]:
            pair = state["pending_convert"].get(convert_id)
        if pair is None:
            return {"status": "error", "message": "This conversion preview is no longer available. Choose a folder and preview again."}
        target, confirmation = pair
        _, problem = self._target_problem(str(target))
        if problem:
            with state["lock"]:
                state["pending_convert"].pop(convert_id, None)
            return {"status": "error", "message": problem}
        try:
            res, busy = self._run_worker(
                lambda: ws_convert.convert(
                    self.workspace_dir,
                    target,
                    renames=renames,
                    confirmation=confirmation,
                    step=self._step_callback(),
                )
            )
        except ws_convert.WorkspaceChangedError as exc:
            with state["lock"]:
                state["pending_convert"].pop(convert_id, None)
            return {"status": "error", "code": "workspace_changed", "message": backup_error_message(exc)}
        if busy is not None:
            return busy
        with state["lock"]:
            state["pending_convert"].pop(convert_id, None)
            state["finished"] = res["destination"]
        return {
            "status": "ok",
            **res,
            "way_back": (
                f"Your old folder ({res['old_workspace']}) was not changed and is your way back. "
                "Open the old folder in AIKB if you want to return to it; "
                "memories saved in the new folder after conversion are not in the old folder."
            ),
        }

    @_backup_action
    def convert_cancel(self, convert_id: str = "") -> dict[str, Any]:
        state = self._backup_state()
        with state["lock"]:
            if convert_id:
                state["pending_convert"].pop(convert_id, None)
            else:
                state["pending_convert"].clear()
        return {"status": "cancelled"}
