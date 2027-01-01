"""Read recent local transcripts for Mind Meld without retaining them."""
from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import json
import ntpath
import os
from pathlib import Path, PurePosixPath, PureWindowsPath
import posixpath
import re
import stat
import time

from aikb_app import agent_messages

APPS = ("claude-code", "codex")
HELD = agent_messages.HELD
PROBLEM = "AIKB cannot read this session"
MIB = 1024 * 1024
TAG = re.compile(r"^</?[A-Za-z][\w:.-]*(?=[\s/>])")
REMINDER = re.compile(r"\s*<(system-reminder)>.*?</\1>\s*", re.S)  # Claude Code puts these before the words of the person
PATCH_FILE = re.compile(r"^\*\*\* (?:Add File|Update File|Delete File|Move to): (.+)$", re.M)
REPARSE = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)


def _plain(info, test):
    return test(info.st_mode) and not (getattr(info, "st_file_attributes", 0) & REPARSE)


def _files(folder, levels, pattern, since):
    with suppress(OSError):
        if not _plain(folder.lstat(), stat.S_ISDIR) or folder.resolve(strict=True) != folder:
            return
        with os.scandir(folder) as entries:
            for entry in entries:
                with suppress(OSError):
                    if levels:
                        if (levels[0] is None or re.fullmatch(levels[0], entry.name)) and _plain(
                                entry.stat(follow_symlinks=False), stat.S_ISDIR):
                            yield from _files(Path(entry.path), levels[1:], pattern, since)
                    elif pattern.fullmatch(entry.name):
                        info = entry.stat(follow_symlinks=False)
                        if _plain(info, stat.S_ISREG) and info.st_mtime >= since:
                            yield Path(entry.path), info


def _row(line):
    with suppress(ValueError, RecursionError):
        row = json.loads(line.decode("utf-8"))
        if isinstance(row, dict):
            return row
    return {}


def _window(handle, start, end):
    if start:
        handle.seek(start - 1)
        boundary = handle.read(1) == b"\n"
    else:
        handle.seek(0)
        boundary = True
    return handle.read(end - start), boundary


def _tail(data, boundary):
    end = len(data)
    while end > 0:
        pos = data.rfind(b"\n", 0, end)
        if pos < 0 and not boundary:
            break
        yield _row(data[pos + 1:end])
        end = pos


def _obj(value):
    return value if isinstance(value, dict) else {}


def _blocks(content):
    return [_obj(block) for block in content] if isinstance(content, list) else []


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _said(value):
    text = _text(value)
    while found := REMINDER.match(text):
        text = text[found.end():]
    return "" if _instruction(text) else text


def _content(blocks, kind, person=False):
    return "\n".join(text for block in blocks if block.get("type") == kind
                     and (text := (_said if person else _text)(block.get("text"))))


def _instruction(text):
    return TAG.match(text) or text.startswith("# AGENTS.md")


def _claude(row):
    kind = row.get("type")
    if kind == "last-prompt" and "lastPrompt" in row:  # only the beginning of it, for when the request itself is far back
        return 1, _said(row["lastPrompt"]), "", [], "", ""
    msg = _obj(row.get("message"))
    if kind not in ("user", "assistant") or msg.get("role") != kind or row.get("isSidechain") is True:
        return None
    content = msg.get("content")
    if not isinstance(content, (str, list)):
        return None
    blocks = _blocks(content)
    request, answer, files = "", "", []
    if kind == "user":
        if (row.get("isMeta") is not True and row.get("isCompactSummary") is not True
                and not any(b.get("type") == "tool_result" for b in blocks)):
            request = _said(content) if isinstance(content, str) else _content(blocks, "text", person=True)
    else:
        answer = _content(blocks, "text")
        files = [_obj(b.get("input")).get("file_path") for b in reversed(blocks)
                 if b.get("type") == "tool_use" and b.get("name") in ("Edit", "Write", "NotebookEdit")]
    return 2, request, answer, files, _text(row.get("cwd")), _text(row.get("sessionId"))


def _codex(row):
    kind, p = row.get("type"), _obj(row.get("payload"))
    sub = p.get("type")
    if kind == "turn_context" and isinstance(p.get("cwd"), str):
        return 0, "", "", [], p["cwd"], ""
    if kind == "event_msg":
        item = _obj(p.get("item"))
        if sub == "item_completed" and item.get("type") == "UserMessage":
            return 3, _content(_blocks(item.get("content")), "text", person=True), "", [], "", ""
        if sub == "item_completed" and item.get("type") == "FileChange" and item.get("status") == "completed" and isinstance(item.get("changes"), dict):
            return 0, "", "", list(item["changes"]), "", ""
        if sub == "user_message" and isinstance(p.get("message"), str):
            return 2, _said(p["message"]), "", [], "", ""
        if sub == "task_complete" and isinstance(p.get("last_agent_message"), str):
            return 0, "", _text(p["last_agent_message"]), [], "", ""
    if kind == "response_item":
        if sub == "message" and isinstance(p.get("content"), list):
            blocks = _blocks(p["content"])
            if p.get("role") == "assistant":
                return 0, "", _content(blocks, "output_text"), [], "", ""
            if p.get("role") == "user":
                return 1, _content(blocks, "input_text", person=True), "", [], "", ""
        if sub == "custom_tool_call" and p.get("name") == "apply_patch" and isinstance(p.get("input"), str):
            return 0, "", "", reversed(PATCH_FILE.findall(p["input"])), "", ""
    return None


def _scan(data, boundary, parse):
    known, priority = False, 0
    request = answer = cwd = session = ""
    files = {}
    for row in _tail(data, boundary):
        item = parse(row)
        if item is None:
            continue
        known = True
        rank, ask, reply, paths, directory, sid = item
        if ask and priority < 2 and rank > priority:  # the newest one, or else what only some lines tell
            request, priority = ask, rank
        answer = answer or reply
        cwd = cwd or directory
        session = session or sid
        for path in paths:
            if isinstance(path, str) and path:
                files.setdefault(path, None)
    return known, request, answer, files, cwd, session


def _safe(text, limit=None):
    if agent_messages._refused(text):
        return HELD
    return text[:limit].encode("utf-8", "replace").decode("utf-8")


def _paths(files, cwd):
    # The transcript can use Windows paths even if AIKB runs under Linux.
    names = {}
    for raw in files:
        windows = not cwd.startswith("/") and bool(ntpath.splitdrive(raw)[0] or ntpath.splitdrive(cwd)[0] or "\\" in raw)
        path_type = PureWindowsPath if windows else PurePosixPath
        normalize = ntpath.normpath if windows else posixpath.normpath
        path = path_type(normalize(raw))
        directory = path_type(normalize(cwd))
        if cwd and not path.is_absolute() and not path.anchor:
            path = path_type(normalize(str(directory / path)))
        name = path.name
        if cwd and path.is_relative_to(directory):
            name = path.relative_to(directory).as_posix()
        if name and name != ".":
            names.setdefault(HELD if agent_messages._refused(raw) else _safe(name), None)
        if len(names) == 10:
            break
    return list(names)


def _read(app, folder, path, own_id):
    # Recheck after opening before reading bytes, in case a path was replaced.
    if path.resolve(strict=True) != path or not path.is_relative_to(folder):
        return None
    info = path.lstat()  # on Windows a folder's listing knows neither the links nor the identity of a file
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as handle:
        opened = os.fstat(handle.fileno())
        if (not _plain(opened, stat.S_ISREG) or opened.st_nlink != 1
                or not os.path.samestat(info, opened) or path.resolve(strict=True) != path):
            return None
        parse = _claude if app == "claude-code" else _codex
        start = max(0, opened.st_size - MIB)
        tail, boundary = _window(handle, start, opened.st_size)
        known, request, answer, files, cwd, sid = _scan(tail, boundary, parse)
        if start and not (request and answer):
            tail, boundary = _window(handle, max(0, opened.st_size - 8 * MIB), opened.st_size)
            known, request, answer, files, cwd, sid = _scan(tail, boundary, parse)
        if app == "codex":
            handle.seek(0)
            meta = _row(handle.readline(min(MIB, opened.st_size)))
            if meta.get("type") == "session_meta":
                payload = _obj(meta.get("payload"))
                cwd = cwd or _text(payload.get("cwd"))
                sid = _text(payload.get("id"))
    result = dict(app=app, key=hashlib.sha256(path.relative_to(folder).as_posix().encode("utf-8", "surrogatepass")).hexdigest()[:16], last_activity=datetime.fromtimestamp(info.st_mtime, timezone.utc).isoformat())
    if not known:
        return dict(result, problem=PROBLEM)
    result.update(folder=_safe(posixpath.basename(cwd.rstrip("/")) if cwd.startswith("/") else ntpath.basename(cwd.rstrip("/\\"))), request=_safe(request, 600),
                  answer=_safe(answer, 1200), files=_paths(files, cwd))
    if sid and sid == own_id:
        result["this_is_you"] = True
    return result


def written_since(app, since, *, home=None, env=None):
    """Whether the app has added to one of its sessions since then. Only looks at the times of the files."""
    env = os.environ if env is None else env
    home = Path(env.get("AIKB_APP_HOME") or Path.home()) if home is None else Path(home)
    with suppress(OSError, RuntimeError, ValueError):
        return any(True for _ in _files(*_place(app, home, env), since))
    return False


def _place(app, home, env):
    claude = app == "claude-code"
    variable, default = ("CLAUDE_CONFIG_DIR", ".claude") if claude else ("CODEX_HOME", ".codex")
    place = env.get(variable)
    root = Path(place).expanduser() if place else home / default
    root = root.resolve(strict=True)  # the person may keep the app's own folder elsewhere, behind a link
    return (root / ("projects" if claude else "sessions"),
            (None,) if claude else (r"[0-9]{4}", r"[0-9]{2}", r"[0-9]{2}"),
            re.compile(r".+\.jsonl" if claude else r"rollout-.+\.jsonl"))


def sessions(apps=APPS, *, home=None, env=None, caller=""):
    env = os.environ if env is None else env
    # An AIKB with a folder of its own, as in tests and demos, never looks at the person's real sessions
    home = Path(env.get("AIKB_APP_HOME") or Path.home()) if home is None else Path(home)
    since = time.time() - 24 * 60 * 60
    result = []
    for app in apps:
        identity = "CLAUDE_SESSION_ID" if app == "claude-code" else "CODEX_THREAD_ID"
        own_id = env.get(identity) if app == caller else None
        with suppress(OSError, RuntimeError, ValueError):
            folder, levels, pattern = _place(app, home, env)
            found = 0
            for path, _ in sorted(_files(folder, levels, pattern, since),
                                  key=lambda pair: (pair[1].st_mtime_ns, pair[0].name), reverse=True):
                with suppress(OSError, RuntimeError, ValueError):
                    if row := _read(app, folder, path, own_id):
                        result.append(row)
                        found += 1
                if found == 10:
                    break
    return sorted(result, key=lambda row: row["last_activity"], reverse=True)
