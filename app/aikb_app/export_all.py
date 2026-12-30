"""Everything the person has in AIKB, in files that need no AIKB to read. For leaving, or for another tool.

A backup is for AIKB. This is for people and other programs: notes as they are, memories as Markdown and as JSON.
"""
from contextlib import suppress
import datetime as dt
import json
import os
from pathlib import Path
import re
import shutil
import uuid

from aikb_app import archive, filelock, memory_store as memories, note_dates
from aikb_app.show_file import reveal
from aikb_app.backup_window import _backup_action, _describe_left_out

START = """# My AIKB, exported on {day}

You need no program to read this.

- `notes/` holds your notes and other files, exactly as they are in your AIKB folder.
- `memories/` holds your memories as text, one file for each place you kept them in.
- `memories.json` holds the same memories for other programs, with their dates and earlier versions.

Memories you deleted are not here. To move to another AIKB, use a backup instead: it also holds the whole history.

{missing}## The JSON file

`memories` is a list. Each one has `id`, `scope` (such as `personal` or `work/apollo`), `text`, `changed` (when, in UTC) and
`versions`, the oldest first, each with `text`, `scope` and `at`. Both can include a `topic`. Shared or tagged memories also list their `scopes` and `tags`. A memory that two computers changed differently has
`"undecided": true`, and its `text` holds every open version.
"""


class NotExported(archive.ArchiveError):
    pass


def _in_order(history):
    """The oldest first. What a version was made from comes before it, even when a clock was wrong."""
    left = sorted(history, key=lambda h: (h["record"].get("created_at") or "", h["revision"]))
    waiting, done = {h["revision"] for h in left}, []
    while left:
        one = next((h for h in left if not waiting.intersection(h["entry"].get("parents") or ())), left[0])
        left.remove(one)
        waiting.discard(one["revision"])
        done.append(one)
    return done


def _memories(root):
    """(the current memories with their versions, what is missing and why)"""
    with memories._open(root) as store:
        items, _, scopes = store.owner_snapshot()
        answer = memories._result(store, set(scopes))
        items = [m for m in items if not m["deleted"]]
        details = store.details_many([m["memory"] for m in items])
    found = []
    for m in items:
        if m["text"] is None or "rejected" in m["reasons"]:  # the answer's reasons say so
            continue
        past = []
        for h in _in_order((details.get(m["memory"]) or {}).get("history", ())):
            entry = h["entry"]
            if entry.get("value") is None or h["dismissed"]:
                continue
            scopes = memories.scopes_of(entry)
            version = dict(text=entry["value"], scope=scopes[0], at=h["record"].get("created_at"),
                           **memories.topic_fields(entry.get("topic")))
            if len(scopes) > 1:
                version["scopes"] = list(scopes)
            version.update({field: entry[field] for field in memories.TAG_FIELDS if field in entry})
            past.append(version)
        one = dict(id=m["memory"], scope=m["scope"], text=m["text"], changed=m["date"], versions=past, **memories.topic_fields(m.get("topic")))
        one.update({key: m[key] for key in ("scopes", "tags") if key in m})
        found.append(dict(one, undecided=True) if "disputed" in m["reasons"] else one)
    why = [r["message"] for r in answer["reasons"] if r["code"] != "disputed"]
    return sorted(found, key=lambda m: (m["scope"], m["changed"] or "", m["id"])), list(dict.fromkeys(why))


def _copy(source, target):
    """False when the source cannot be read. A folder that cannot be written stops the export."""
    try:
        reading = open(archive.fs_path(source), "rb")
    except OSError:
        return False
    with reading:
        archive.fs_path(target.parent).mkdir(parents=True, exist_ok=True)
        with open(archive.fs_path(target), "xb") as writing:
            shutil.copyfileobj(reading, writing)
    shutil.copystat(archive.fs_path(source), archive.fs_path(target))
    return True


def _write(path, text):
    archive.fs_path(path).write_text(text, encoding="utf-8", newline="\n")


def _size(files):
    total = 0
    for path in files:
        with suppress(OSError):
            total += archive.fs_path(path).stat().st_size
    return total


def _file(scope):
    """A name that every system accepts. Windows keeps a few, such as "con", for itself."""
    name = scope.replace("/", "-")
    return name + "-" if re.fullmatch("con|prn|aux|nul|com[0-9]|lpt[0-9]", name) else name


def write(root, parent, *, step=lambda phase: None):
    """Write a new folder in `parent`. It appears only when it is complete."""
    root, parent = Path(root).resolve(), Path(parent).resolve()
    if parent == root or root in parent.parents:
        raise NotExported("Choose a place outside your AIKB folder.")
    day = dt.date.today().isoformat()
    files, left_out, _ = archive._scan_workspace(root)
    files.pop(".aikb/workspace.json", None)
    files.pop(note_dates.FILE, None)
    if _size(files.values()) + 2 * _size((root / "_records").rglob("*")) + 10_000_000 > shutil.disk_usage(parent).free:  # texts are written twice
        raise NotExported("There is not enough free space there.")
    found, missing = _memories(root)
    stage = parent / f".aikb-export-{uuid.uuid4().hex[:12]}"
    try:
        archive.fs_path(stage).mkdir()
        for rel, source in files.items():
            step("file")
            if not _copy(source, stage / "notes" / rel):
                left_out.append({"path": rel, "reason": "unreadable"})
        archive.fs_path(stage / "memories").mkdir()
        scopes, used = {}, set()
        for m in found:
            scopes.setdefault(m["scope"], []).append(m)
        for scope, rows in scopes.items():
            name, n = _file(scope), 1
            while name.lower() in used:
                n += 1
                name = f"{_file(scope)} {n}"
            used.add(name.lower())
            lines = [f"# {scope}", ""]
            for m in rows:
                labels = []
                if len(m.get("scopes", ())) > 1:
                    labels.append("Scopes " + ", ".join(m["scopes"]))
                if m.get("tags"):
                    labels.append("Tags " + ", ".join(m["tags"]))
                lines.append("- " + (m["topic"] + ": " if m.get("topic") else "") + m["text"].replace("\n", "\n  ") + ("  \n  *Two computers changed this one differently, and it was not settled.*" if m.get("undecided") else ""))
                if labels:
                    lines.extend("  " + label for label in labels)
            _write(stage / "memories" / f"{name}.md", "\n".join(lines) + "\n")
        _write(stage / "memories.json", json.dumps(dict(format="aikb-export", version=1, exported=day, memories=found), indent=1, ensure_ascii=False) + "\n")
        gaps = [*missing, *(f"Left out: {one['path']}" for one in left_out)]
        _write(stage / "START-HERE.md", START.format(day=day, missing="## Some things are missing\n\n" + "".join(f"- {g}\n" for g in gaps) + "\n" if gaps else ""))
        n, folder = 1, parent / f"AIKB export {day}"
        while os.path.lexists(archive.fs_path(folder)):
            n += 1
            folder = parent / f"AIKB export {day} ({n})"
        archive.retry_io(os.rename, archive.fs_path(stage), archive.fs_path(folder))
    finally:
        if archive.fs_path(stage).exists():
            filelock.remove_tree(archive.fs_path(stage))
    return dict(folder=str(folder), notes=sum(1 for rel in files if rel not in {one["path"] for one in left_out}), memories=len(found), missing=missing, left_out=left_out)


class ExportOwner:
    """For the window only."""

    @_backup_action
    def export_run(self):
        if not memories.is_format3(self.workspace_dir):
            return dict(status="error", message="This AIKB uses the older storage. Upgrade it first. Your notes are plain files in its folder already.")
        chosen = self._choose_path("folder")
        if not chosen:
            return dict(status="cancelled")
        done, busy = self._run_worker(lambda: write(self.workspace_dir, chosen, step=self._step_callback()))
        if busy is not None:
            return busy
        self.__dict__["_exported"] = done["folder"]
        return dict(done, status="ok", left_out=[_describe_left_out(one) for one in done["left_out"]])

    def export_show(self):
        folder = self.__dict__.get("_exported")
        if not folder or not Path(folder).is_dir():
            return dict(status="error", message="That folder is no longer there.")
        try:
            reveal(Path(folder) / "START-HERE.md")
        except OSError:
            return dict(status="error", message=f"AIKB could not open the folder. It is here: {folder}")
        return dict(status="ok")
