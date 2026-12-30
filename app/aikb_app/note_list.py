"""The person's notes, for the window only: list them, find words in them, read one, show its file.

These are the same files that assistants can be allowed to search. The person sees all of their text,
also the parts that AIKB keeps from assistants. Nothing here changes a file.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import stat

from aikb_app import legacy_markdown as notes, note_cache, note_dates
from aikb_app.show_file import reveal

PAGE = 100
GUIDE_FOLDERS = {"docs", "example"}  # 1.x came with these, and with a README in each folder
GUIDE_NAMES = {"readme.md", "agents.md", "claude.md", "gemini.md"}
WORDS = {
    "gone": "This note is no longer there. It may have been moved, renamed or deleted.",
    "large": "This note is too large to show here. Open the file instead.",
    "failed": "AIKB could not read your notes. Check that you may open the folder, then try again.",
}
_read = note_cache.Reader()


def _is_guide(parts):
    return (len(parts) > 1 and parts[0] in GUIDE_FOLDERS) or parts[-1].lower() in GUIDE_NAMES or (len(parts) == 1 and parts[0].startswith("_"))


def _title(text, name):
    """The first heading, looking past front matter, or the name of the file."""
    found = re.search(r"^#\s+(.+?)\s*#*\s*$", text[:4000], re.M)
    return found[1] if found else name


def _order(path):
    return "/" in path, path.casefold(), path


def _all(root):
    """[(path, file, signature, is a guide)], by folder and name. Notes that lie loose in the AIKB come first.

    Also folders that no assistant can be allowed to search because of their name: they are the person's notes as well."""
    found = []
    folders = [entry.name for entry, info in note_cache._entries(root) if stat.S_ISDIR(info.st_mode) and notes._eligible_dir(root / entry.name)]
    for scope in (notes.ROOT_SCOPE, *(name for name in folders if name != notes.ROOT_SCOPE)):
        for file, signature in notes._files(root, scope):
            parts = file.relative_to(root).parts
            if not parts[-1].startswith("."):
                found.append(("/".join(parts), file, signature, _is_guide(parts)))
    return sorted(found, key=lambda one: _order(one[0]))


def _text(root, file, signature, due=frozenset()):
    """The whole text of a note, or nothing when it is too large or cannot be read."""
    def load():
        if file.stat().st_size > notes.MAX_FILE_BYTES or not notes.safe_path(root, file):
            return 0, ""
        text = file.read_text(encoding="utf-8-sig", errors="replace")
        return len(text), text
    try:
        return _read.get((root, "window"), file, signature, load, due=set(due))
    except OSError:
        return ""


def _holding(root, listed, query):
    words = query.casefold().split()
    if not words:
        return listed

    def holds(one):
        text = (one[0] + "\n" + _text(root, one[1], one[2], due)).casefold()
        return all(word in text for word in words)

    due = _read.due(((root, "window"), one[1]) for one in listed)
    with ThreadPoolExecutor(4, thread_name_prefix="aikb-note-list") as pool:
        return [one for one, yes in zip(listed, pool.map(holds, listed)) if yes]


def _folder(path):
    return path.split("/")[0] if "/" in path else ""


def _dates(root, rows):
    return {m["target_file"]: m.get("changed", "").removeprefix(" | ")
            for m in note_dates.label(root, [{"kind": "legacy-markdown", "target_file": one[0]} for one in rows])}


def _rows(root, page, dated):
    return [dict(path=path, title=_title(_text(root, file, signature), file.stem), folder=_folder(path), changed=dated.get(path, ""))
            for path, file, signature, _ in page]


def _date_order(changed, sort):
    day = re.search(r"\d{4}-\d{2}-\d{2}$", changed)
    if not day:
        return 1, 0
    number = int(day[0].replace("-", ""))
    return 0, -number if sort == "newest" else number


def _hidden(root, file, path):
    """Whether AIKB keeps a part of this note from assistants, because it looks like a password or like an order to them."""
    blocked = notes._screener()
    return any(text and notes._visible(f"{path}\n{section}\n", text, leading, blocked) != text for section, text, leading in notes._sections(file))


class NoteListOwner:
    """For the window only."""

    def _note(self, path):
        """The page can only name what the list shows, spelled the same way."""
        root = self.workspace_dir.resolve()
        file = next((one[1] for one in _all(root) if one[0] == path), None)
        if file is None or not notes.safe_path(root, file):
            raise FileNotFoundError(str(path))
        return root, file

    def note_list(self, query="", folder=None, guides=False, after=None, sort="name", folded=None, mode="todo"):
        """One page after the cursor. An empty folder name selects loose notes, and None selects all.

        The window passes folded folder names, or {"except": names} when all others are folded.
        This also groups dated pages by folder. Search ignores folding.
        """
        try:
            root = self.workspace_dir.resolve()
            listed = _all(root)
            mine = [one for one in listed if not one[3]]
            _read.keep_only((root, "window"), {one[1] for one in listed})
            from aikb_app import note_memories

            statuses, kept, conversion = note_memories.catalog(root) if mine and not guides else ({}, set(), {})
            folders = {}
            progress = {}
            wanted = []
            for one in (row for row in listed if row[3] == guides):
                path = one[0]
                name = _folder(path)
                status = "document" if name in kept else statuses.get(path, "todo")
                if not guides:
                    info = folders.setdefault(name, dict(name=name, count=0,
                                              closed=bool(name) and not notes.SCOPE_NAME.fullmatch(name)))
                    info["count"] += 1
                    done = progress.setdefault(name, dict(done=0, todo=0, kept=name in kept))
                    done["done"] += status == "done"
                    done["todo"] += status in ("todo", "changed")
                if (guides or (folder is None or name == folder) and
                        (mode == "all" or status in ("todo", "changed"))):
                    wanted.append(one)
            query = str(query or "").strip()
            if folded and not (query or guides):
                inverted = isinstance(folded, dict)
                names = set(folded.get("except", ()) if inverted else folded)
                wanted = [one for one in wanted if (_folder(one[0]) in names) == inverted]
            found = _holding(root, wanted, query)
            if sort == "name":
                rest = found if after is None else [one for one in found if _order(one[0]) > _order(after)]
                page = rest[:PAGE]
                dated = _dates(root, page)
                cursor = page[-1][0] if len(rest) > PAGE else None
            elif sort in ("newest", "oldest"):
                dated = _dates(root, found)

                def key(one):
                    date = _date_order(dated.get(one[0], ""), sort)
                    folder = _folder(one[0])
                    group = (bool(folder), folder.casefold(), folder) if folded is not None and not guides else ()
                    return (*group, *date, *_order(one[0]))

                rest = sorted((one for one in found if after is None or key(one) > tuple(after)), key=key)
                page = rest[:PAGE]
                cursor = list(key(page[-1])) if len(rest) > PAGE else None
            else:
                raise ValueError("Invalid sort")
            rows = _rows(root, page, dated)
            pending = conversion.get("pending", {})
            reviewing = set(conversion.get("reviewing", ()))
            for row in rows:
                path = row["path"]
                row.update(conversion="document" if row["folder"] in kept else statuses.get(path, "todo"),
                           queued=path in pending or path in reviewing, queue_id=pending.get(path))
            return dict(status="ok", notes=rows, found=len(found), next=cursor, total=len(mine),
                        guides=len(listed) - len(mine), folders=list(folders.values()), progress=progress,
                        conversion=conversion)
        except (OSError, ValueError, TypeError, AttributeError):
            return dict(status="error", message=WORDS["failed"], notes=[], found=0, next=None, total=0, guides=0, folders=[])

    def note_read(self, path):
        try:
            root, file = self._note(path)
            info = file.stat()
            changed = note_dates.label(root, [{"kind": "legacy-markdown", "target_file": path}])[0].get("changed", "").removeprefix(" | ")
            if info.st_size > notes.MAX_FILE_BYTES:
                return dict(status="ok", path=path, title=file.stem, text="", changed=changed, hidden=False, message=WORDS["large"])
            text = file.read_text(encoding="utf-8-sig", errors="replace")
            from aikb_app import note_memories

            folder = _folder(path)
            statuses, kept, conversion = note_memories.catalog(root) if not _is_guide(Path(path).parts) else ({}, set(), {})
            status = "document" if folder in kept else statuses.get(path, "todo") if conversion else None
            return dict(status="ok", path=path, title=_title(text, file.stem), text=text,
                        changed=changed, hidden=_hidden(root, file, path), message="", conversion=status,
                        queued=path in conversion.get("pending", {}) or path in conversion.get("reviewing", ()))
        except (OSError, ValueError, TypeError):
            return dict(status="error", message=WORDS["gone"])

    def note_show_file(self, path):
        try:
            reveal(self._note(path)[1])
        except (OSError, ValueError, TypeError):
            return dict(status="error", message=WORDS["gone"])
        return dict(status="ok", message="It is a text file: any text editor can open it. AIKB shows your changes the next time you look.")
