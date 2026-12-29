"""Memory files that were changed outside AIKB.

A memory's file never changes: AIKB writes a new one for each edit, and the name fixes the content. So search and sync do not
read a known file again, and a change made in a text editor would go unnoticed. This looks for such files and lets the person
keep the change as an ordinary edit, or put the old text back. Nothing is taken over without a yes: other programs can write here too.
"""
import hashlib
import json
import os
import time

from aikb_app import memory_store as memories
from aikb_app.show_file import reveal
from aikb_app.storage import ledger, records

MOST = 20
_MARGIN = 2_000_000_000  # some disks keep times to two seconds only


def _whole(name, raw):
    form = records.FORM.fullmatch(records.unify(raw))
    return bool(form) and records.b32(form[2], 26).encode() == form[1] == records.NAME.fullmatch(name)[1].encode()


def _lenient(raw):
    """The record in a file that an editor may have wrapped, indented or marked, or None."""
    try:
        text = raw.decode("utf-8-sig")
        found = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except (ValueError, RecursionError):
        return None
    return found if isinstance(found, dict) else None


def _changed(folder, state):
    """The record files that do not hold what their name says, as {name: bytes}, and the marks of the files that do.

    A file is read again only if its time or size changed since it was last found whole. A file touched just now is read next
    time too, because a second change can leave the same time behind."""
    try:
        whole = json.loads(state.read_text(encoding="utf-8"))
        whole = whole if isinstance(whole, dict) else {}
    except (OSError, ValueError, RecursionError):
        whole = {}
    now, marks, names = time.time_ns(), {}, []
    try:
        if ledger.is_link(folder):
            return {}, {}, whole
        with os.scandir(folder) as rows:
            for row in rows:
                if records.NAME.fullmatch(row.name) and not row.name.startswith("x-"):
                    info = row.stat(follow_symlinks=False)
                    mark = [info.st_mtime_ns, info.st_ctime_ns, info.st_size]
                    if whole.get(row.name) == mark:
                        marks[row.name] = mark
                    else:
                        names.append((row.name, mark))
    except OSError:
        return {}, whole, whole
    found, new = {}, dict(names)
    for at in range(0, len(names), 512):
        for name, raw in ledger.contents(folder, [n for n, _ in names[at:at + 512]]).items():
            if isinstance(raw, bytes):  # else it could not be read now, and is tried again next time
                if not _whole(name, raw):
                    found[name] = raw
                elif abs(now - max(new[name][:2])) > _MARGIN:
                    marks[name] = new[name]
    return found, marks, whole


def _describe(ref, raw, record, memories_of):
    row = dict(file=ref, seen=hashlib.sha256(raw).hexdigest(), kind="unclear", memory=None, before=None, after=None)
    entries, theirs = record["entries"], _lenient(raw)
    row["memory"] = next((e["memory"] for e in entries if "memory" in e), None)
    if theirs == record:
        return None  # only spaces or line ends
    others = theirs.get("entries") if theirs else None
    if isinstance(others, list) and len(others) == len(entries) and all(isinstance(e, dict) for e in others):
        at = [n for n, (a, b) in enumerate(zip(entries, others)) if a != b]
        if len(at) == 1 and theirs == {**record, "entries": others}:
            mine, new = entries[at[0]], others[at[0]].get("value")
            changed = others[at[0]]
            topic = changed.get("topic", "")
            if isinstance(mine.get("value"), str) and isinstance(new, str) and new.strip() and {k: v for k, v in changed.items() if k != "topic"} == {**{k: v for k, v in mine.items() if k != "topic"}, "value": new} and (topic == "" or records.valid_topic(topic)):
                memory, revision = mine["memory"], f"{ref}:{at[0]}"
                now = memories_of.get(memory) or {}
                tips = now.get("tips") or []
                row.update(memory=memory, before=mine["value"], after=new.strip(), before_topic=mine.get("topic", ""), after_topic=topic, revision=revision,
                           kind="older" if revision not in tips else "disputed" if len(tips) > 1 else
                                "withheld" if now.get("value") is None else "text")
    if row["before"] is None:
        row["before"] = next((e["value"] for e in entries if isinstance(e.get("value"), str)), None)
    return row


def look(workspace):
    """The files that hold something else than AIKB saved."""
    state = memories.local_dir(workspace) / "files-checked.json"
    found, marks, before = _changed(workspace / records.DIR, state)
    rows = []
    if found:
        refs = {records.NAME.fullmatch(name)[1]: name for name in sorted(found)}
        with memories._open(workspace) as store:
            known = store.originals(refs)
        rows = [row for ref, name in refs.items() if ref in known and (row := _describe(ref, found[name], *known[ref]))]
    if marks != before:
        try:
            memories._atomic_write(state, json.dumps(marks).encode())
        except OSError:
            pass  # it only takes longer next time
    return rows


def _one(workspace, file, seen):
    row = next((r for r in look(workspace) if r["file"] == file), None)
    if not row or row["seen"] != seen:
        raise ValueError("Memory changed since preview; refresh and try again")
    return row


def put_back(workspace, file, seen):
    """Write what AIKB saved into this one file, if it still holds what the person was shown."""
    _one(workspace, file, seen)
    with memories._open(workspace, save=True) as store:
        if file not in store.repair({file}):
            raise ValueError("Memory changed since preview; refresh and try again")


class HandEditOwner:
    """For the window only."""

    def files_changed(self):
        root = self.workspace_dir
        if not memories.is_format3(root):
            return dict(status="ok", files=[], more=0)
        try:
            rows = look(root)
        except Exception as exc:  # whatever is wrong with the storage, the window says so elsewhere
            return dict(status="error", files=[], more=0, message=type(exc).__name__)
        return dict(status="ok", files=rows[:MOST], more=max(0, len(rows) - MOST))

    def file_keep(self, file, seen, confirmed=False):
        from aikb_app.record_owner import OWNER_ERRORS, _held, error_message
        root = self.workspace_dir
        try:
            row = _one(root, file, seen)
            if row["kind"] != "text":
                raise ValueError("Memory changed since preview; refresh and try again")
            held = _held([(row["after"], row["after_topic"])], confirmed)
            if held:
                return held
            memories.replace(root, row["memory"], row["after"], expected=[row["revision"]], topic=row["after_topic"])
            put_back(root, file, seen)  # only now: until the edit is saved, the file is its only copy
        except OWNER_ERRORS as exc:
            return dict(status="error", message=error_message(exc))
        return dict(status="ok", message="Saved as an edit. The earlier text stays in its history.")

    def file_put_back(self, file, seen):
        from aikb_app.record_owner import OWNER_ERRORS, error_message
        try:
            put_back(self.workspace_dir, file, seen)
        except OWNER_ERRORS as exc:
            return dict(status="error", message=error_message(exc))
        return dict(status="ok", message="The file holds the saved text again.")

    def memory_show_file(self, memory, file=None):
        """Show the newest file of a memory, or one of its files that was changed. The page can only name what AIKB knows."""
        root = self.workspace_dir
        try:
            with memories._open(root) as store:
                revisions = store.details(memory, readonly=True)["tips"]
                refs = [r.split(":")[0] for r in revisions]
                if file is not None:
                    refs = [file] if any(e.get("memory") == memory for e in store.record(file)[0]["entries"]) else []
                names = [store.index.items[ref].name for ref in refs]
        except Exception:
            return dict(status="error", message="AIKB could not find the file of this memory.")
        for name in names:
            path = root / records.DIR / name
            if path.is_file() and not ledger.is_link(path) and not ledger.is_link(path.parent):
                try:
                    reveal(path)
                except OSError:
                    return dict(status="error", message=f"AIKB could not open the folder. The file is {records.DIR}/{name} in your AIKB folder.")
                return dict(status="ok", message="It is a text file: any text editor can open it. " + (
                    "Versions of this memory disagree, so settle that here before you change the file." if len(revisions) > 1 else
                    "If you change the text, AIKB asks whether to keep that."))
        return dict(status="error", message="The file of this memory is not in the folder.")
