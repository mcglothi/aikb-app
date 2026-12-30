"""What the person wants every assistant, or one of them, to be told, and what AIKB itself tells each one.

Their words go into a marked block in each connected app's own instruction file, because an app reads that in every chat. Some read what AIKB sends only once
they use AIKB. The words are kept on this computer, outside the AIKB: only the window changes them, never an assistant.
"""
from dataclasses import replace
import json
import os
import tempfile
from types import SimpleNamespace

from aikb_app import always_line, archive, platform_dirs, restart_hint
from aikb_app.harnesses import Refused, _action, _known, _look

BEGIN = "<!-- AIKB: your own words. Change them in the AIKB window, under Assistants. -->"
END = "<!-- AIKB: end of your own words -->"
MOST = 1000
FIRST = {"codex": 280}  # measured on 2026-12-22: how much of AIKB's text it reads before it opens AIKB
LATE = {"antigravity"}  # measured on 2026-12-28: it reads none of it before


def _place(h):
    path = h.guide or h.line
    return replace(h, id=h.id + "-words", file=path, env=(h.env[0], path.rpartition("/")[2]) if h.guide and h.env else ()) if path else None


def _store():
    return platform_dirs.state_dir() / "own-words.json"


def words():
    """{"": for all of them, "app": for that one}"""
    try:
        data = json.loads(_store().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict) or not all(isinstance(v, str) for v in data.values()):
        raise ValueError
    return data


def _keep(data):
    path = _store()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)  # mkstemp gives 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        archive.retry_io(os.replace, temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _split(text):
    """(before, inside or None, after). Anything but one whole block is not AIKB's to change."""
    lines = always_line._lines(text)
    begins, ends = ([i for i, line in enumerate(lines) if line.rstrip("\r\n") == mark] for mark in (BEGIN, END))
    if not begins and not ends:
        return text, None, ""
    if len(begins) != 1 or len(ends) != 1 or begins[0] > ends[0]:
        raise Refused("AIKB's marks around your words were changed in that file. Take them out there, then save again.")
    a, b = begins[0], ends[0]
    return "".join(lines[:a]), "".join(lines[a + 1:b]).replace("\r\n", "\n").rstrip("\n"), "".join(lines[b + 1:])


def _connected(h, computer):
    return _look(h, computer, computer.command(h.id))[0] in ("connected", "unreadable")


def _sharing(h, computer):
    file = computer.file(_place(h))
    return [o for o in computer.known() if o.id != h.id and _place(o) and computer.file(_place(o)) == file]


def _readers(h, computer):
    """The connected apps that read the same file, this one first."""
    return [h] + [o for o in _sharing(h, computer) if _connected(o, computer)]


def _wanted(readers, data):
    return "\n\n".join(filter(None, [data.get("", ""), *(data.get(h.id, "") for h in sorted(readers, key=lambda h: h.id))]))


def put(h, computer, workspace, data, gone=False, *, hint=False):
    """Make the app's file say what the person wants. Returns whether it changed."""
    place = _place(h)
    readers = _readers(h, computer)[1 if gone else 0:]
    wanted = _wanted(readers, data) if readers else ""
    raw = computer.read(place)
    if len(raw) > always_line.LARGEST - 10 * MOST:
        raise Refused("That file is too large for AIKB to change.")
    text = raw.decode("utf-8")
    before, inside, after = _split(text)
    if (inside or "") == wanted and (inside is None) == (not wanted):
        return False
    always_line._check(replace(h, line=place.file), computer, workspace, place)
    end = "\r\n" if "\r\n" in text else "\n"
    if wanted:
        block = end.join([BEGIN, *wanted.split("\n"), END]) + end
        gap = "" if inside is not None or not text else end if text.endswith("\n") else end * 2
        new = before + gap + block + after
    else:
        if before.endswith(("\n\n", "\n\r\n")) and (not after or after.startswith(("\n", "\r\n"))):  # the empty line that came with it
            before = before.removesuffix("\n").removesuffix("\r")
        elif before in ("\n", "\r\n"):
            before = ""
        new = before + after
    computer.save(place, raw, new.encode("utf-8"))
    if hint:
        for reader in readers:
            if _look(reader, computer, computer.command(reader.id))[0] == "connected":
                restart_hint.changed(computer, reader.id)
    return True


def after_connect(harness_id, computer, workspace, *, quiet=False):
    """What to add to the message."""
    h = _known(harness_id)
    try:
        data = words()
        if _place(h) and _wanted([h], data) and put(h, computer, workspace, data):
            return "" if quiet else " Your own words are in its instructions too."
    except Refused as no:
        return f" Your own words are not in its instructions: {no}"
    except (OSError, ValueError):
        return " AIKB could not add your own words to its instructions."
    return ""


def after_disconnect(harness_id, computer, workspace):
    h, data = _known(harness_id), None
    try:
        data = words()
        if _place(h) and put(h, computer, workspace, data, gone=True) and len(_readers(h, computer)) == 1:
            return " Your own words are out of its instructions."
    except (Refused, OSError, ValueError):
        if data == {}:  # there never were any
            return ""
        return f" Your own words may still be in {computer.file(_place(h))}."
    return ""


def _state(h, computer, data):
    place = _place(h)
    if not place:
        return dict(state="none", file="", also=[])
    readers = _readers(h, computer)
    row = dict(file=str(computer.file(place)), also=[o.name for o in _sharing(h, computer)])
    try:
        inside = _split(always_line._text(h, computer, place)[1])[1]
    except (Refused, OSError, ValueError):
        return dict(row, state="unreadable")
    wanted = _wanted(readers, data)
    return dict(row, state="same" if (inside or "") == wanted else "different" if inside is not None else "missing")


class OwnWordsOwner:
    """Window-only, like connecting."""

    def _apps(self, computer):
        return [h for h in computer.known() if _look(h, computer, computer.command(h.id))[0] == "connected"]

    @_action
    def told_apps(self, place=None):
        """The connected apps, and the words for all of them."""
        computer, data = self._computer(place), words()
        return dict(status="ok", all=data.get("", ""), most=MOST,
                    apps=[dict(id=h.id, name=h.name, **_state(h, computer, data)) for h in self._apps(computer)])

    @_action
    def told_look(self, harness_id, place=None):
        """Everything one app is told, as AIKB sends it now."""
        from aikb_app import agent_messages, meld
        from aikb_app.m1 import mcp_adapter
        computer, data, h = self._computer(place), words(), _known(harness_id)
        text = mcp_adapter.StdioMcpServer._instructions(SimpleNamespace(adapter=SimpleNamespace(service=self.m1, bound_assistant=h.id)))
        tools = [*mcp_adapter.TOOL_SPECS, *agent_messages.tools(self.m1, h.id), *meld.tools(self.m1, h.id)]
        return dict(status="ok", id=h.id, name=h.name, text=text, first=FIRST.get(h.id), late=h.id in LATE, most=MOST, all=data.get("", ""),
                    own=data.get(h.id, ""), line=always_line.look(h.id, computer),
                    tools=[dict(name=t["name"], text=t["description"], size=len(json.dumps(t, ensure_ascii=False))) for t in tools],
                    **_state(h, computer, data))

    @_action
    def told_save(self, which, text, place=None):
        """Save the words for one app, or for all of them, and put them where they are read."""
        if not isinstance(which, str) or not isinstance(text, str):
            raise Refused("AIKB cannot save that.")
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        nonblank = [i for i, line in enumerate(lines) if line.strip()]
        text = "\n".join(lines[nonblank[0]:nonblank[-1] + 1]) if nonblank else ""
        if len(text) > MOST:
            raise Refused(f"That is {len(text)} letters. AIKB takes {MOST}, because an assistant reads this in every chat.")
        if "<!-- AIKB:" in text or "\0" in text:
            raise Refused("Leave AIKB's own marks out of the text.")
        computer, data = self._computer(place), words()
        if which and not _place(_known(which)):
            raise Refused(f"{_known(which).name} has no instruction file that AIKB knows. Put your words in its own settings.")
        data = {k: v for k, v in {**data, which: text}.items() if v}
        _keep(data)
        failed, done = [], 0
        for h in [_known(which)] if which else self._apps(computer):
            if not _place(h):
                failed.append(h.name)
                continue
            try:
                put(h, computer, getattr(self, "workspace_dir", None), data, hint=True)
                done += 1
            except (Refused, OSError, ValueError) as no:
                failed.append(h.name + (f" ({no})" if isinstance(no, Refused) else ""))
        if failed:
            return dict(status="ok", part=True, message="Saved, but not added to: " + ", ".join(failed))
        return dict(status="ok", message="Saved. New chats use it." if done else "Saved. The apps you connect get it.")
