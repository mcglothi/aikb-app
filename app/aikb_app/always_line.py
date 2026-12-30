"""One line in an assistant's own instruction file, for apps that decide whether to use AIKB before they read what AIKB says.

Antigravity is such an app. Measured on 28 December 2026 with Gemini 4 Neon and 14 questions whose answer was in AIKB: without the line it looked 6
times, with it 14 times, and never for 8 general questions. AIKB adds and removes exactly this line, only when the person asks. A line they changed is theirs.
"""
from contextlib import suppress
from dataclasses import replace
import os
from pathlib import Path
import re

from aikb_app import restart_hint
from aikb_app.harnesses import Refused, _known, _look

LINE = ("AIKB (MCP server aikb) holds what this person's AIs share. If an answer may depend on them (health, family, home, money, work, tastes, past decisions), "
        "call aikb_search first. Do not search for facts, explanations or small tasks that come out the same for anyone.")
START = "AIKB (MCP server aikb) holds"
LARGEST = 1_000_000


def _place(h):
    return replace(h, id=h.id + "-line", file=h.line, env=())


def _text(h, computer, place=None):
    raw = computer.read(place or _place(h))
    if len(raw) > LARGEST:
        raise ValueError
    return raw, raw.decode("utf-8")


def _lines(text):
    """Split at line feeds only: str.splitlines() also splits at characters that can be inside the person's own line."""
    return re.findall(r"[^\n]*\n|[^\n]+$", text)


def _ours(line):
    return line in (LINE, LINE + "\n", LINE + "\r\n")  # exactly: one with spaces or a dash in front is the person's


def _state(text):
    if any(map(_ours, _lines(text))):
        return "added"
    return "changed" if START in text else "missing"


def _check(h, computer, workspace, place=None):
    """Refuse a file that is not simply the app's own."""
    place = place or _place(h)
    file = computer.file(place)
    if computer.tag:  # in WSL a link can lead anywhere, also into the AIKB on Windows, which has other names there
        if str(computer.real(place)) != str(file):
            raise Refused(f"{file} is a link to another file, so AIKB leaves it alone. Change it there yourself.")
        return
    if workspace and Path(os.path.realpath(workspace)) in Path(os.path.realpath(file)).parents:
        raise Refused("That file is part of your AIKB and goes to your other computers, so AIKB leaves it alone. Change it there yourself.")
    if os.path.islink(file) and not os.path.exists(file):
        raise Refused(f"{file} points to a file that is not there.")


def look(harness_id, computer):
    """What the window shows for a connected app, or None if it needs no line."""
    h = _known(harness_id)
    if not h.line:
        return None
    try:
        state = _state(_text(h, computer)[1])
    except (OSError, ValueError):
        state = "unreadable"
    if state != "added" and not h.needs_line:
        return None
    return dict(state=state, text=LINE, file=str(computer.file(_place(h))), also=shared(harness_id, computer))


def add(harness_id, computer, workspace=None):
    h = _known(harness_id)
    if not h.line or _look(h, computer, computer.command(h.id))[0] != "connected":
        raise Refused(f"Connect {h.name} first.")
    raw, text = _text(h, computer)
    if _state(text) == "added":
        return dict(status="ok", message=f"{h.name} has the line already.")
    if _state(text) == "changed":
        raise Refused("The line is there in your own words, so AIKB leaves it alone.")
    _check(h, computer, workspace)
    end = "\r\n" if "\r\n" in text else "\n"
    gap = "" if not text else end if text.endswith("\n") else end * 2
    new = (text + gap + LINE + end).encode("utf-8")
    if len(new) > LARGEST:
        raise Refused("That file is too large for AIKB to change.")
    computer.save(_place(h), raw, new)
    restart_hint.changed(computer, h.id)
    with suppress(OSError, ValueError, Refused):
        for other in _sharing(h.id, computer):
            if _look(other, computer, computer.command(other.id))[0] == "connected":
                restart_hint.changed(computer, other.id)
    return dict(status="ok", message=f"Added the line. New chats in {h.name} use it.")


def remove(harness_id, computer, workspace=None, *, hint=True):
    h = _known(harness_id)
    raw, text = _text(h, computer) if h.line else (b"", "")
    if _state(text) != "added":
        return dict(status="ok", message=f"{h.name} does not have AIKB's line.", gone=False)
    _check(h, computer, workspace)
    lines = _lines(text)
    at = next(i for i, line in enumerate(lines) if _ours(line))
    before, after, blank = lines[:at], lines[at + 1:], ("\n", "\r\n")
    if before and before[-1] in blank and (not after or after[0] in blank):  # the empty line that came with it
        before.pop()
    computer.save(_place(h), raw, "".join([*before, *after]).encode("utf-8"))
    if hint:
        restart_hint.changed(computer, h.id)
    others = _sharing(harness_id, computer)
    for other in others:
        if _look(other, computer, computer.command(other.id))[0] == "connected":
            restart_hint.changed(computer, other.id)
    also = [other.name for other in others]
    return dict(status="ok", message=f"Took the line out of {h.name}." + (f" {' and '.join(also)} no longer has it either." if also else ""), gone=True)


def shared(harness_id, computer):
    return [other.name for other in _sharing(harness_id, computer)]


def _sharing(harness_id, computer):
    h = _known(harness_id)
    return [o for o in computer.known() if o.line and o.line == h.line and o.id != h.id
            and _look(o, computer, computer.command(o.id))[0] in ("connected", "unreadable")]


def after_disconnect(harness_id, computer, workspace=None):
    """The line tells an app to use AIKB, so it goes when the last app that reads it is disconnected. Returns what to add to the message."""
    h = _known(harness_id)
    try:
        if not h.line or shared(harness_id, computer):
            return ""
        if remove(harness_id, computer, workspace, hint=False)["gone"]:
            return " Its line about AIKB is gone too."
        if _state(_text(h, computer)[1]) == "missing":
            return ""
    except Refused:  # the line is there, but AIKB must not change that file
        pass
    except (OSError, ValueError):  # nobody can tell what it says
        return ""
    return f" Its instructions still mention AIKB. You can take that out of {computer.file(_place(h))}."
