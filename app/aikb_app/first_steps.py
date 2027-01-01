"""What a new AIKB still needs, and when each assistant last searched. Kept on this computer, outside the workspace and Git.

A search leaves only the assistant's name, the time and whether anything was found: never the words of a question or a memory.
"""
import hashlib
import json
import os
import time
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path

from aikb_app import memory_store, platform_dirs
from aikb_app.storage import ledger

QUIET = 60  # seconds in which the same news is not written again


def _short(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:20]


def _folder(workspace):
    return platform_dirs.state_dir() / "first-steps" / _short(str(memory_store.local_origin(workspace)))


def _write(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(uuid.uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(value), encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _read(path):
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def searched(workspace, assistant, text):
    """An assistant's app has searched. Never fails or holds up the search."""
    with suppress(Exception):
        found = "\n[1] " in text
        path = _folder(workspace) / f"used-{_short(assistant)}.json"
        old = _read(path)
        if old.get("found") == found and 0 <= time.time() - path.stat().st_mtime < QUIET:
            return
        _write(path, {"assistant": assistant, "at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "found": found})


def last_used(workspace):
    used = {}
    with suppress(OSError):
        for path in _folder(workspace).glob("used-*.json"):
            one = _read(path)
            if isinstance(one.get("assistant"), str) and isinstance(one.get("at"), str):
                used[one["assistant"]] = {"at": one["at"], "found": one.get("found") is True}
    return used


def begin(workspace):
    """A brand-new AIKB. One that was upgraded or joined does not get the list."""
    with suppress(OSError):
        _write(_folder(workspace) / "steps.json", {"open": True})


def look(workspace):
    steps = _read(_folder(workspace) / "steps.json")
    return {"local": steps.get("local") is True} if steps.get("open") is True else None


class FirstStepsOwner:
    def first_steps(self, choice):
        """'local' keeps this AIKB on this computer for now; 'close' puts the list away."""
        path = _folder(self.workspace_dir) / "steps.json"
        steps = _read(path)
        steps.update({"local": True} if choice == "local" else {"open": False} if choice == "close" else {})
        try:
            _write(path, steps)
        except OSError:
            return {"status": "error", "message": "AIKB could not remember that. Try again."}
        return {"status": "ok"}

    def whats_new(self):
        """A mark that changes when an assistant or a sync saved or suggested something. Cheap: the window asks every few seconds."""
        try:
            local = memory_store.local_dir(self.workspace_dir)
        except (OSError, ValueError, memory_store.Unavailable):
            return {"status": "error"}
        mark = []
        for path in (Path(self.workspace_dir) / ledger.DIR, local / "inbox", local / "note-memories.json"):
            try:
                info = path.stat()
                mark.append([info.st_mtime_ns, info.st_size])
            except OSError:
                mark.append(None)
        from aikb_app import auto_sync

        saved = auto_sync._settings(auto_sync._state_file(self.workspace_dir))
        return {"status": "ok", "mark": json.dumps(mark), "sync_behind": auto_sync._behind(saved, auto_sync.time.time())}

    def assistants_used(self):
        return {"status": "ok", "used": last_used(self.workspace_dir)}
