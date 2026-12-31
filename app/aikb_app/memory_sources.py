"""Local provenance for a memory. Records carry identities and digests, never note text."""
from pathlib import Path
import stat

from aikb_app import legacy_markdown as notes, note_cache, note_list

NOTE_SNAPSHOT = "Note text SHA-256 "

REFUSED = "Not accepted: that note or section is unavailable."


def fields(entry):
    if "source" not in entry:
        return {}
    fields = {"source": entry["source"]}
    evidence = entry.get("evidence", "")
    if evidence.startswith(NOTE_SNAPSHOT):
        fields["evidence"] = evidence
    return fields


class Reader:
    def __init__(self, root, *, exact=True):
        """Windows cannot tell every change from a file's details, so there a note is read again each time.
        Only the list of notes in the window passes exact=False and trusts them, and a search while it ranks:
        it reads the notes behind what it found again before an assistant gets anything."""
        self.root, self.exact = root, exact
        self.snapshots = {}
        self.folders = None  # set to {} for one pass over many notes, so each folder is checked once in it

    def location(self, name):
        if not isinstance(name, str) or not name or any(c in name for c in "\\:\0"):
            return None
        relative = Path(name)
        if (relative.is_absolute() or relative.as_posix() != name or ".." in relative.parts
                or relative.suffix.lower() != ".md" or note_list._is_guide(tuple(part.casefold() for part in relative.parts))
                or any(part.startswith((".", "_")) for part in relative.parts)):
            return None
        file = self.root / relative
        scope = relative.parts[0] if len(relative.parts) > 1 else notes.ROOT_SCOPE
        if not notes.is_legacy_note(self.root, file, {scope}, self.folders):
            return None
        return file, scope, notes._project(relative, scope)

    def read(self, location):
        file, scope, _ = location
        if file not in self.snapshots:
            result = None
            try:
                info = file.lstat()
                if stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not note_cache.is_link(info):
                    blocked = notes._screener()
                    cache = notes._reader()
                    group = (self.root, scope)
                    due = {file} if self.exact and not note_cache.DETAILS_TELL else cache.due([(group, file)])
                    result = cache.get(group, file, note_cache.signature(info),
                                       lambda: notes._safe_sections(self.root, file, blocked, provenance=True),
                                       due=due, usable=lambda value: value[1] is not None)
            except (OSError, UnicodeError):
                pass
            self.snapshots[file] = result
        return self.snapshots[file] or ([], None)

    def inspect(self, source):
        location = self.location(source.get("note"))
        sections, digests = self.read(location) if location else ([], None)
        section = source.get("section")
        if not digests:
            return None, False
        revision = digests[0] if section is None else digests[1].get(section)
        if section is not None and revision != source.get("revision") and digests[3].get(section) == source.get("revision"):
            revision = source["revision"]
        visible = bool(sections)
        return revision, visible

    def capture(self, source, allowed):
        if not isinstance(source, dict):
            return None
        name = source.get("note")
        location = self.location(name)
        if not location or not allowed(*location[1:]):
            return None
        sections, digests = self.read(location)
        if not digests:
            return None
        heading = source.get("section")
        if "section" not in source and sections:
            return dict(note=name, revision=digests[0])
        # A plain heading can be used when it identifies a single visible section.
        selectors = [locator for _, _, selector, locator in sections if selector == heading]
        if len(selectors) == 1:
            locator = selectors[0]
            return dict(note=name, section=locator, revision=digests[1][locator])
        return None
