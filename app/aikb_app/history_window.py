"""The history of sessions, for the person's own window. No assistant can ask for any of this."""
from collections import OrderedDict
import json
import re
import threading
import time

from aikb_app import app_settings, meld_live, session_history as history

PAGE = 100  # sessions in a list
SHOWN = 60  # parts of a session on a page
READ = 8 * history.MIB  # of a session's own bytes for a page
LONGEST = 64 * history.MIB  # a line beyond this is left out
ODD = [form for c in "\u0130\u0131\u017f\u212a" for form in (c.encode(), json.dumps(c)[1:-1].encode())]  # these letters also match a plain i, s or k
CUT = 20_000  # letters of one part
LOOK = 2.0  # seconds a search takes before it tells how far it is
FOUND = 20
_seen = OrderedDict()  # an index changes only when its session does


def _obj(value):
    return value if isinstance(value, dict) else {}


def _words(value):
    """The text in what a tool was given or gave back, whatever its form."""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(filter(None, map(_words, value)))
    if isinstance(value, dict):
        for name in ("text", "content", "output"):
            if isinstance(value.get(name), (str, list, dict)):
                return _words(value[name])
        if str(value.get("type", "")).endswith("image"):
            return "[picture]"
        return json.dumps(value, ensure_ascii=False) if value else ""
    return "" if value is None else str(value)


def _asked(name, given):
    """What a tool was asked to do: the command, or else everything it was given."""
    if isinstance(given, str):
        try:
            given = json.loads(given)
        except (ValueError, RecursionError):
            return given
    if isinstance(given, dict):
        for only in ("command", "cmd", "file_path"):
            if len(given) == 1 or only != "file_path" or name == "Read":
                if isinstance(given.get(only), str):
                    return given[only]
                if isinstance(given.get(only), list):
                    return " ".join(map(str, given[only]))
        return "\n".join(f"{k}: {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for k, v in given.items())
    return _words(given)


def _person(text):
    said = meld_live._said(text)
    return ("person", said) if said else ("app", text)


def _claude(row):
    content = _obj(row.get("message")).get("content")
    if row.get("type") not in ("user", "assistant") or not isinstance(content, (str, list)):
        return
    mine = row["type"] == "user" and row.get("isMeta") is not True and row.get("isCompactSummary") is not True and row.get("isSidechain") is not True
    for block in [dict(type="text", text=content)] if isinstance(content, str) else map(_obj, content):
        kind = block.get("type")
        if kind == "text" and isinstance(block.get("text"), str):
            if row["type"] == "assistant":
                yield "assistant", "", block["text"]
            else:
                who, text = _person(block["text"]) if mine else ("app", block["text"])
                yield who, "", text
        elif kind == "thinking" and isinstance(block.get("thinking"), str):
            yield "thinking", "", block["thinking"]
        elif kind == "tool_use":
            yield "tool", str(block.get("name") or ""), _asked(block.get("name"), block.get("input"))
        elif kind == "tool_result":
            yield "output", "", _words(block.get("content"))


def _codex(row):
    p = _obj(row.get("payload"))
    kind = p.get("type")
    if row.get("type") == "event_msg":
        item = _obj(p.get("item"))
        if kind == "item_completed" and item.get("type") == "FileChange" and isinstance(item.get("changes"), dict):
            yield "files", "", "\n".join(item["changes"])
    if row.get("type") != "response_item":
        return
    if kind == "message" and isinstance(p.get("content"), (str, list)):
        for part in [p["content"]] if isinstance(p["content"], str) else p["content"]:
            text = _words(part)
            if p.get("role") == "assistant":
                yield "assistant", "", text
            else:
                who, text = _person(text) if p.get("role") == "user" else ("app", text)
                yield who, "", text
    elif kind == "reasoning":
        yield "thinking", "", _words(p.get("summary"))
    elif kind in ("function_call", "custom_tool_call"):
        yield "tool", str(p.get("name") or ""), _asked(p.get("name"), p.get("arguments") if kind == "function_call" else p.get("input"))
    elif kind == "local_shell_call":
        yield "tool", "shell", _asked("shell", p.get("action"))
    elif kind in ("function_call_output", "custom_tool_call_output"):
        yield "output", "", _words(p.get("output"))


def shown(app, name, line):
    """(kind, tool, text, time) of everything a person can read in one line of a session."""
    if app == "claude-code" and not name.endswith(".jsonl"):  # a long answer of a tool, in a file of its own
        text = line.decode("utf-8", "replace").rstrip("\r\n")
        return [("output", "", text, "")] if text.strip() else []
    row = meld_live._row(line)
    when = row.get("timestamp") if isinstance(row.get("timestamp"), str) else ""
    return [(kind, tool, text, when) for kind, tool, text in (_claude if app == "claude-code" else _codex)(row) if text.strip()]


def _lines(key, version, at):
    """(where it starts, where it ends, the line). What is too long comes as an empty line, in parts."""
    start, rest, skipping = at, b"", False
    for n, data in enumerate(history.read(key, version, max(0, at - 1))):
        pos = 0
        if at and not n:  # the byte before tells whether this goes on in the middle of a line that is too long
            skipping, data = data[:1] != b"\n", data[1:]
        while (end := data.find(b"\n", pos)) >= 0:
            size = len(rest) + end - pos
            line = b"" if skipping or size > LONGEST else rest + data[pos:end]
            yield start, start + size + 1, line
            start, rest, skipping, pos = start + size + 1, b"", False, end + 1
        rest += data[pos:]
        if rest and (skipping or len(rest) > LONGEST):
            yield start, start + len(rest), b""
            start, rest, skipping = start + len(rest), b"", True
    if rest:
        yield start, start + len(rest), rest


def _known(key):
    """history._index, read again only when it changed."""
    try:
        info = (history.root() / key / "index.json").stat()
    except OSError:
        return None
    mark = (str(history.root()), info.st_mtime_ns, info.st_size)
    if key not in _seen or _seen[key][0] != mark:
        found = history._index(key)
        if found is None:
            return None  # perhaps only at this moment
        _seen[key] = mark, found
        while len(_seen) > 50_000:
            _seen.popitem(last=False)
    return _seen[key][1]


def _sessions():
    """Every session, with the files of its helpers and tools, newest first."""
    found = {}
    for row in history.listing(_known):
        parts = row["name"].split("/")
        whole = row["app"] != "claude-code" or len(parts) == 2
        item = found.setdefault(row["session"], dict(app=row["app"], id=row["session"], title="", folder="", changed=0, size=0, parts=[]))
        item["size"] += row["size"]
        item["changed"] = max(item["changed"], row["changed"])
        label = "" if whole else "/".join(parts[2:])
        for n in row["versions"] or [None]:  # its app rewrote it, and AIKB kept what was there before
            item["parts"].append(dict(key=row["key"], version=n, label=label, earlier=n is not None and n != row["versions"][-1]))
        if whole:
            item["title"] = row["title"] or item["title"]
        if row["folder"] and (whole or not item["folder"]):
            item["folder"] = row["folder"]
    for item in found.values():
        item["parts"].sort(key=lambda p: (p["label"] != "", p["label"], p["earlier"], -(p["version"] or 0), p["key"]))
    return sorted(found.values(), key=_order)


def _order(item):
    return -item["changed"], item["id"]


def _short(folder):
    return re.split(r"[/\\]", folder.rstrip("/\\"))[-1]


def _excerpt(text, match):
    start = max(0, match.start() - 60)
    return ("…" if start else "") + " ".join(text[start:match.end() + 140].split()) + ("…" if match.end() + 140 < len(text) else "")


def _clean(text):
    return text.encode("utf-8", "replace").decode("utf-8")


class HistoryOwner:
    def start_history(self):
        """Only the window copies sessions, never an assistant's own AIKB."""
        keeper = self.__dict__["_history"] = history.Keeper()
        keeper.start()

    def close_history(self):
        if keeper := self.__dict__.get("_history"):
            keeper.close()

    def stop_history(self):
        """The window is closing: finish nothing that can be done next time."""
        if keeper := self.__dict__.get("_history"):
            keeper.stop.set()
            keeper.wake.set()

    def history_switch(self, on):
        """Off means off: the answer comes when nothing is being copied any more."""
        result = self.set_app_setting("keep_history", on is True)
        if result["status"] != "ok":
            return result
        if on is True:
            if keeper := self.__dict__.get("_history"):
                keeper.wake.set()
        elif history.root().exists():
            try:
                done = self._quietly(lambda: history.alone(lambda: True))
            except OSError:
                done = None
            if not done:
                return dict(status="error", message="The history is off, but AIKB could not see whether a copy still runs. Close other AIKB windows to be sure.")
        return result

    def history_overview(self, app="", folder="", start=0):
        try:
            every = _sessions()
        except OSError:
            return dict(status="error", message="AIKB cannot read the history now. Try again.")
        rows = [s for s in every if (not app or s["app"] == app) and (not folder or s["folder"] == folder)]
        start = start if type(start) is int and start > 0 else 0
        keeper = self.__dict__.get("_history")
        return dict(status="ok", on=history.on(), copying=bool(keeper and keeper.busy), last=history.last(),
                    size=sum(s["size"] for s in every), total=len(every), matching=len(rows),
                    apps=sorted({s["app"] for s in every}), folders=sorted({s["folder"] for s in every if s["folder"]}, key=lambda f: (_short(f).lower(), f)),
                    sessions=[dict(s, place=_short(s["folder"])) for s in rows[start:start + PAGE]],
                    next=start + PAGE if start + PAGE < len(rows) else None)

    def history_read(self, key, at=0, version=None):
        index = _known(key) if isinstance(key, str) and history.KEY.fullmatch(key) else None
        if not index or not index["versions"]:
            return dict(status="gone", message="This session is no longer in the history.")
        readable = [n for n, v in enumerate(index["versions"]) if v["kind"] == "raw"]
        if version is not None and version not in readable:
            return dict(status="gone", message="This copy is no longer in the history. Open the session again.")
        if not readable:
            return dict(status="packed", message="Codex had compressed this session before AIKB copied it. All of it is kept, but AIKB cannot show it yet.")
        version = readable[-1] if version is None else version
        at = at if type(at) is int and at > 0 else 0
        size = sum(p["size"] for p in index["versions"][version]["pieces"])
        items, end = [], at
        try:
            for start, end, line in _lines(key, version, at):
                for kind, tool, text, when in shown(index["app"], index["name"], line):
                    items.append(dict(kind=kind, tool=_clean(tool), text=_clean(text[:CUT]), left=max(0, len(text) - CUT), when=when))
                if len(items) >= SHOWN or end - at >= READ:
                    break
        except (OSError, ValueError, KeyError, EOFError, history.lzma.LZMAError):
            return dict(status="error", message="This copy is damaged from here on.", items=items, version=version)
        return dict(status="ok", items=items, version=version, next=end if at < end < size else None, done=round(100 * end / size) if size else 100)

    def history_search(self, text, after=None):
        """Every session that has these words, as far as a moment allows. "after" goes on from there."""
        text = text.strip() if isinstance(text, str) else ""
        if len(text) < 2:
            return dict(status="error", message="Type at least two letters.")
        find = re.compile(re.escape(text), re.I)
        # The longest part that a line holds in the same form, to leave out most lines without reading them
        plain = max(re.findall(r"[ !#-.0-\[\]-~]+", text), key=len, default="").lower().encode()
        parts = [(s, p) for s in _sessions() for p in s["parts"] if p["version"] is not None]
        n = at = 0
        if isinstance(after, list) and len(after) == 5:
            # From the same place, or else from the next session: a new one may have come in front, and one may be gone
            changed, chosen, key, version, at = after
            place = (-changed, chosen)
            n = next((n for n, (s, p) in enumerate(parts) if (_order(s), p["key"], p["version"]) == (place, key, version)), None)
            if n is None:
                n, at = next((n for n, (s, _) in enumerate(parts) if _order(s) > place), len(parts)), 0
        until, matches, problems = time.monotonic() + LOOK, [], 0

        def answer(where=0):
            on = None
            if n < len(parts):
                s, p = parts[n]
                on = [s["changed"], s["id"], p["key"], p["version"], where]
            return dict(status="ok", matches=matches, next=on, done=n, total=len(parts), problems=problems)

        while n < len(parts):
            s, p = parts[n]
            index, hit = _known(p["key"]), None
            try:
                for start, end, line in _lines(p["key"], p["version"], at) if index else ():
                    low = line.lower()
                    if plain in low or any(odd in low for odd in ODD):
                        for kind, tool, said, when in shown(index["app"], index["name"], line):
                            if match := find.search(said):
                                hit = dict(session={**s, "place": _short(s["folder"])}, key=p["key"], version=p["version"], at=start, kind=kind, when=when, excerpt=_clean(_excerpt(said, match)))
                                break
                    if hit:
                        break
                    if time.monotonic() > until:
                        return answer(end)
            except (OSError, ValueError, KeyError, IndexError, TypeError, EOFError, history.lzma.LZMAError):
                problems += 1
            n, at = n + 1, 0
            if hit:
                matches.append(hit)
                while n < len(parts) and parts[n][0]["id"] == s["id"]:
                    n += 1  # one place in a session is enough to find it
            if len(matches) == FOUND or time.monotonic() > until:
                break
        return answer()

    def _quietly(self, work):
        """Do it while nothing is being copied. None when another AIKB is still at it."""
        keeper = self.__dict__.get("_history")
        if keeper:
            keeper.hold()
        try:
            for _ in range(100):
                if (done := work()) is not None:
                    return done
                time.sleep(0.1)
        finally:
            if keeper:
                keeper.go_on()

    def history_delete(self, session):
        try:
            done = self._quietly(lambda: history.forget(session))
        except OSError:
            done = False
        return dict(status="ok") if done else dict(status="error", message="Not all of this session was deleted. Try again.")

    def history_delete_all(self):
        """Also stops keeping a history: otherwise it would all be copied again."""
        try:
            done = self._quietly(lambda: history.clear(lambda: self.set_app_setting("keep_history", False)["status"] == "ok"))
        except OSError:
            done = False
        _seen.clear()
        return dict(status="ok") if done else dict(status="error", message="Not everything was deleted. Try again.")
