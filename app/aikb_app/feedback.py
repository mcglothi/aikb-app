"""Private feedback notes and GitHub issue drafts."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import re
import sys
from urllib.parse import urlencode
from uuid import uuid4
import webbrowser

from aikb_app import VERSION, hidden_values, memory_store, platform_dirs
from aikb_app.m1.screening import screen_text
from aikb_app.updates import PROJECT

TOOL = "aikb_feedback"
TOOLS = [{
    "name": TOOL,
    "description": (
        "Use this when the person complains about AIKB itself or asks to report a problem or idea about AIKB. "
        "Tell them what you wrote. Leave out memories, notes, names, companies, folder paths, and passwords. "
        "Link lets them review your own notes and submit them on GitHub themselves."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "action": {"enum": ["add", "list", "link"]},
            "text": {"type": "string", "minLength": 1, "maxLength": 2000},
            "kind": {"enum": ["problem", "idea"]},
        },
        "required": ["action"],
        "additionalProperties": False,
    },
}]

LIMIT = 200
ISSUE_URL = f"https://github.com/{PROJECT}/issues/new"
LONGEST = 2000 if sys.platform == "win32" else 7000  # Windows opens no longer address


class Refused(ValueError):
    pass


def _screen(text):
    if screen_text(text).status == "blocked":
        raise Refused("Remove secrets or unsafe instructions from the text.")


def _note_text(text):
    if not isinstance(text, str) or not text.strip() or len(text) > 2000:
        raise Refused("Enter 1 to 2000 characters.")
    text.encode("utf-8")
    _screen(text)
    home = str(Path.home())
    if home != "/":
        variants = {home, home.replace("\\", "/")}
        flags = re.IGNORECASE if "\\" in home else 0
        for variant in variants:
            text = re.sub(re.escape(variant) + r"(?![\w.-])", "~", text, flags=flags)
    return hidden_values.hide(text.replace("\r\n", "\n").replace("\r", "\n").strip())[0]


def _fields(text, kind, where):
    if kind not in ("problem", "idea"):
        raise Refused("Choose Problem or Idea.")
    if not isinstance(where, str) or len(where) > 80:
        raise Refused("Choose a screen name.")
    return dict(text=_note_text(text), kind=kind, where=_note_text(where) if where else "")


def _path():
    return platform_dirs.state_dir() / "feedback.json"


def _read(path):
    try:
        notes = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    fields = {"id", "text", "kind", "where", "by", "created", "version"}
    if not isinstance(notes, list) or any(
        not isinstance(note, dict) or note.keys() != fields or
        any(not isinstance(value, str) for value in note.values()) for note in notes
    ):
        raise Refused("The feedback list could not be read.")
    return notes


def _change(change):
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with memory_store._app_lock(path.parent, wait=True):
        notes = _read(path)
        result = change(notes)
        memory_store._atomic_write(path, json.dumps(notes, ensure_ascii=False, indent=2).encode("utf-8"))
        return result


def add(text, kind, where="", by=""):
    note = dict(**_fields(text, kind, where), id=uuid4().hex, by=by,
                created=datetime.now(timezone.utc).isoformat(), version=VERSION)

    def append(notes):
        if len(notes) >= LIMIT:
            raise Refused("The feedback list is full. Remove a note to add another.")
        notes.append(note)
        return note

    return _change(append)


def _edit(original, text, kind, where):
    fields = _fields(text, kind, where)

    def replace(notes):
        if original not in notes:
            raise Refused("This note changed. Open it again to edit it.")
        notes[notes.index(original)].update(fields)

    _change(replace)


def _remove(originals):
    def remove(notes):
        kept = [note for note in notes if note not in originals]
        notes[:] = kept
        return {"kept_changed": any(note["id"] == old["id"] for note in kept for old in originals)}

    return _change(remove)


def _link(kind, title, body):
    _screen(title + "\n" + body)
    address = ISSUE_URL + "?" + urlencode({"template": kind + ".yml"})
    field = "happened" if kind == "problem" else "idea"
    full = address + "&" + urlencode({"title": title, field: body})
    prefilled = len(full) < LONGEST
    return dict(url=full if prefilled else address, title=title, text=body, prefilled=prefilled)


def _draft(notes):
    if not notes:
        raise Refused("There are no feedback notes to send.")
    kind = "problem" if any(note["kind"] == "problem" for note in notes) else "idea"
    lines = []
    for number, note in enumerate(notes, 1):
        label = note["kind"].capitalize()
        about = f' ({note["where"]})' if note["where"] else ""
        prefix = f"{number}. "
        body = note["text"].replace("\n", "\n" + " " * len(prefix))
        lines.append(f'{prefix}{label}{about}, AIKB {note["version"]}: {body}')
    system = {"Darwin": "macOS " + platform.mac_ver()[0], "Windows": "Windows " + platform.release()}.get(platform.system(), platform.system())
    lines.append(f"\nComputer: {system}, {platform.machine()}")
    return dict(kind=kind, **_link(kind, "AIKB feedback", "\n".join(lines)))


def _result(work):
    try:
        return dict(status="ok", **work())
    except Refused as exc:
        return dict(status="error", message=str(exc))
    except memory_store.Unavailable:
        return dict(status="error", message="The feedback list is busy. Try again.")
    except (OSError, ValueError, RecursionError):
        return dict(status="error", message="AIKB could not use the feedback list.")


def call(assistant, args):
    def work():
        action = args.get("action")
        if action == "add":
            return dict(note=add(args.get("text"), args.get("kind"), by=assistant))
        if action not in ("list", "link"):
            raise Refused("Choose add, list, or link.")
        notes = [note for note in _read(_path()) if note["by"] == assistant]
        return dict(notes=notes) if action == "list" else _draft(notes)

    result = _result(work)
    return json.dumps(result, ensure_ascii=False), result["status"] != "ok"


class FeedbackOwner:
    def feedback_list(self):
        return _result(lambda: dict(notes=_read(_path())))

    def feedback_add(self, text, kind, where):
        return _result(lambda: dict(note=add(text, kind, where)))

    def feedback_edit(self, original, text, kind, where):
        return _result(lambda: _edit(original, text, kind, where) or {})

    def feedback_remove(self, originals):
        return _result(lambda: _remove(originals))

    def feedback_draft(self, notes):
        return _result(lambda: _draft(notes))

    def feedback_open_draft(self, kind, title, body):
        def open_form():
            if kind not in ("problem", "idea") or not title.strip() or not body.strip():
                raise Refused("Enter a title and some feedback.")
            result = _link(kind, title, body)
            if not webbrowser.open(result["url"]):
                raise Refused("AIKB could not open GitHub in your browser.")
            return result

        return _result(open_form)
