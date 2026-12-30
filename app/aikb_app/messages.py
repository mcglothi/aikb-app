"""Read, send, and archive 1.x agent messages in _runtime/im/ without breaking 1.x clients."""
from __future__ import annotations

from contextlib import contextmanager, suppress
from datetime import datetime, timezone
import functools, hashlib, json, os, re, stat, time, uuid
from pathlib import Path

from aikb_app import app_settings, filelock, first_steps, legacy_markdown, memory_store, platform_dirs
from aikb_app.storage import ledger

_GRACE = 0.15  # 1.x opens a mailbox, adds a line and closes it at once
_SHOWN = {"summary": 500, "body": 20_000}  # an assistant can write anything; the window stays quick
_SAFE_KEY = re.compile(r"^(?!(?:con|prn|aux|nul|com[0-9]|lpt[0-9])$)[a-z0-9]+(?:-[a-z0-9]+)*$")  # Windows keeps those names for devices
_STR_FIELDS = ("id", "ts_utc", "from", "to", "summary", "body", "repo", "scope")
_SEP_ESCAPES = (("\u2028", "\\u2028"), ("\u2029", "\\u2029"), ("\u0085", "\\u0085"), ("\x0b", "\\u000b"), ("\x0c", "\\u000c"))
_LINK_ERR = "Messages folder contains a link, so AIKB did not change it."
_READ_CACHE: dict[Path, tuple[tuple[int, int, int], list[dict], int, str]] = {}

@contextmanager
def _locked(ws: Path, *, wait=True, save=True):
    """One at a time, in all AIKB windows. 1.x knows no lock: _take_out is safe without its help."""
    home = platform_dirs.state_dir()
    home.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(os.path.normcase(os.path.realpath(ws)).encode("utf-8", "surrogatepass")).hexdigest()[:16]
    with (home / f"messages-{name}.lock").open("a+b") as lock:
        end = time.monotonic() + 30
        while True:
            try:
                filelock.lock_nb(lock.fileno()); break
            except filelock.LockHeld:
                if not wait:
                    raise
                if time.monotonic() > end: raise OSError("another window is changing the messages")
                time.sleep(0.02)
        try:
            (platform_dirs.require_save if save else platform_dirs.require_workspace)(ws)
            yield
        finally:
            filelock.unlock(lock.fileno())

def agent_key(name: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "-", (name or "").strip().lower()).strip("-") or "unknown-agent"

def _ts_utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")

def _has_link(ws: Path, path: Path) -> bool:
    try:
        parts = path.relative_to(ws).parts
    except ValueError:
        return True
    cur = ws
    return any(ledger.is_link(cur := cur / p) for p in parts)

def _ensure_im_dirs(ws: Path) -> None:
    for name in ("inbox", "archive", "sent", "state"):
        target = ws / "_runtime" / "im" / name
        if _has_link(ws, target): raise OSError(_LINK_ERR)
        target.mkdir(parents=True, exist_ok=True)

def _archive_path(ws: Path, key: str, ts_utc: str) -> Path:
    try:
        dt = datetime.fromisoformat((ts_utc or "").replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, TypeError, OverflowError):
        dt = datetime.now(timezone.utc)
    safe = re.sub(r"[^a-zA-Z0-9-]+", "-", (key or "").strip().lower()).strip("-") or "unknown-agent"
    path = ws / "_runtime" / "im" / "archive" / safe / f"{dt.year:04d}" / f"{dt.month:02d}.ndjson"
    if _has_link(ws, path):
        raise OSError(_LINK_ERR)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path

def _encode_1x_json(payload: dict) -> bytes:
    text = json.dumps(payload, ensure_ascii=False)
    for ch, esc in _SEP_ESCAPES: text = text.replace(ch, esc)
    return text.encode("utf-8")

def _parse_json_line(line: bytes) -> dict | None:
    try:
        return obj if isinstance(obj := json.loads(line.strip().decode("utf-8")), dict) else None
    except (ValueError, RecursionError):  # nested far too deep: no message of ours
        return None

def _lines(data: bytes) -> list[bytes]:
    out = []
    for line in data.split(b"\n"):
        if line.strip():
            at = line.rfind(b'{"id"')  # what a crash cut off can have the next message right behind it
            glued = at > 0 and _parse_json_line(line) is None and _parse_json_line(line[at:]) is not None
            out += [line[:at], line[at:]] if glued else [line]
    return out

def _load_state(ws: Path, key: str) -> dict:
    path = ws / "_runtime" / "im" / "state" / f"{key}.json"
    try:
        if not _has_link(ws, path) and isinstance(data := json.loads(path.read_bytes().decode("utf-8")), dict):
            return data
    except (OSError, ValueError):
        pass
    return {"acked_ids": [], "last_seen_ts_utc": ""}

def _state_to_change(ws: Path, key: str, path: Path) -> dict:
    """1.x empties this file for a moment while it writes: what it says must not be taken for nothing."""
    for _ in range(20):
        try:
            data = json.loads(path.read_bytes().decode("utf-8"))
            if isinstance(data, dict):
                return data
        except FileNotFoundError:
            break
        except ValueError:
            pass
        time.sleep(0.03)
    else:
        if path.stat().st_size:
            os.replace(path, path.with_name(f"{path.name}.damaged"))
    return _load_state(ws, key)

def _update_acked(ws: Path, key: str, msg_id: str, *, add: bool) -> bool:
    path = ws / "_runtime" / "im" / "state" / f"{key}.json"
    if _has_link(ws, path):
        raise OSError(_LINK_ERR)
    state = _state_to_change(ws, key, path)
    acked = {x for x in state.get("acked_ids", []) if isinstance(x, str)}
    was_acked = msg_id in acked
    _write_acked(path, state, (acked | {msg_id}) if add else (acked - {msg_id}))
    return was_acked

def _write_acked(path: Path, state: dict, acked: set[str]) -> None:
    state.update({"acked_ids": sorted(acked), "last_seen_ts_utc": _ts_utc_now()})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.stem}.{uuid.uuid4().hex}.tmp"
    try:
        ledger.write_file(tmp, (json.dumps(state, indent=2, sort_keys=True) + "\n").encode("utf-8"))
        os.replace(tmp, path); ledger.sync_dir(path.parent)
    finally:
        tmp.unlink(missing_ok=True)

def _open_to_append(path: Path) -> int:
    """Python's "a" on Windows looks for the end and then writes there: two programs overwrite each other. This cannot."""
    if os.name != "nt":
        return os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o666)
    import ctypes, msvcrt
    from ctypes import wintypes as w
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateFileW.restype = w.HANDLE
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.c_void_p, w.DWORD, w.DWORD, w.HANDLE]
    # FILE_APPEND_DATA and no other right to write; shared with everyone; made if it is not there
    handle = k.CreateFileW(str(path), 0x0004 | 0x0080 | 0x100000, 7, None, 4, 0x80, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        return msvcrt.open_osfhandle(handle, 0)
    except BaseException:
        k.CloseHandle.argtypes = [w.HANDLE]
        k.CloseHandle(handle)
        raise

_BUSY = 20 if os.name == "nt" else 0  # Windows refuses a file for a moment while another program holds, moves or scans it

def _once_free(path: Path, action):
    for left in range(_BUSY, -1, -1):
        try:
            return action()
        except PermissionError:
            if not left or (os.path.lexists(path) and not os.access(path, os.W_OK)): raise  # read-only: waiting does not help
            time.sleep(0.05)

def _ending(path: Path) -> bytes:
    """What has to come before a new line: nothing, or the end of a line that was cut off."""
    try:
        if path.stat().st_nlink > 1:  # the same file under another name, perhaps outside this folder
            raise OSError(_LINK_ERR)
        if path.stat().st_size > 0:
            with path.open("rb") as chk:
                chk.seek(-1, os.SEEK_END)
                return b"" if chk.read(1) == b"\n" else b"\n"
    except FileNotFoundError:  # new, or moved aside at this moment
        pass
    return b""

def _ready(path: Path) -> tuple[bytes, int]:
    """Look and open in one go: after a wait the file may be another one, or end differently."""
    if ledger.is_link(path) or ledger.is_link(path.parent):
        raise OSError(_LINK_ERR)
    path.parent.mkdir(parents=True, exist_ok=True)
    prefix = _ending(path)
    fd = _open_to_append(path)
    if os.fstat(fd).st_nlink > 1:
        os.close(fd)
        raise OSError(_LINK_ERR)
    return prefix, fd

def _append_line(path: Path, line: bytes) -> None:
    existed = os.path.lexists(path)
    prefix, fd = _once_free(path, lambda: _ready(path))  # nothing is written before this, so trying again repeats nothing
    try:
        data = memoryview(prefix + line.rstrip(b"\n") + b"\n")
        while data:
            data = data[os.write(fd, data):]
        os.fsync(fd)
    finally:
        os.close(fd)
    if not existed:
        ledger.sync_dir(path.parent)

def _read_ndjson_fast(ws: Path, path: Path) -> tuple[list[dict], int, str]:
    """Return (valid_dicts, damaged_count, last_matching_to_label), splitting on b'\\n' only."""
    if _has_link(ws, path):
        return [], 0, ""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            return [], 0, ""
        sig = (st.st_ino, st.st_mtime_ns, st.st_size)
        if (cached := _READ_CACHE.get(path)) is not None and cached[0] == sig:
            return cached[1], cached[2], cached[3]
        raw_bytes = path.read_bytes()
    except OSError:
        _READ_CACHE.pop(path, None)
        return [], 0, ""
    valid, damaged, last_to, key = [], 0, "", path.stem
    for line in _lines(raw_bytes):
        if (obj := _parse_json_line(line)) is None:
            damaged += 1
            continue
        valid.append(obj)
        if isinstance(to_val := obj.get("to"), str) and to_val.strip() and agent_key(to_val) == key:
            last_to = to_val.strip()
    if len(_READ_CACHE) > 128: _READ_CACHE.clear()
    _READ_CACHE[path] = (sig, valid, damaged, last_to)
    return valid, damaged, last_to

def _box_label(key: str, inferred: str = "") -> str:
    return {"broadcast": "Everyone", "archive": "Archive", "owner": "You"}.get(
        key, inferred or " ".join(p.capitalize() for p in key.split("-") if p) or key)

def _format_item(msg: dict, box: str, acked: set[str], archived: bool) -> dict:
    out = {k: msg[k] if isinstance(msg.get(k), str) else "" for k in _STR_FIELDS}
    out["severity"] = msg["severity"][:20] if isinstance(msg.get("severity"), str) else "info"
    if len(out["id"]) > 200: out["id"] = ""  # no id that AIKB or 1.x ever gave
    for k in ("cc", "links"):
        out[k] = [x[:500] for x in msg[k][:50] if isinstance(x, str)] if isinstance(msg.get(k), list) else []
    out["cut"] = any(len(out[k]) > most for k, most in _SHOWN.items())
    out.update({k: out[k][:_SHOWN.get(k, 200)] for k in _STR_FIELDS if k != "id"})
    out.update({"unread": False if archived else not (bool(out["id"]) and out["id"] in acked), "box": box, "archived": archived})
    return out

def _screen_message(summary: str, body: str, confirmed: bool) -> dict | None:
    texts = [t for t in (summary, body) if isinstance(t, str) and t]
    if not texts: return None
    verdicts = [app_settings.judge(t) for t in ((*texts, "\n".join(texts)) if len(texts) > 1 else tuple(texts))]
    statuses = {v.status for v in verdicts}
    if "blocked" in statuses:
        return {"status": "blocked", "message": "This looks like a password, key or hidden instruction, so AIKB did not send it."}
    if "warn" in statuses and confirmed is not True:
        reasons = list(dict.fromkeys(r for v in verdicts if v.status == "warn" for r in v.reasons))
        return {"status": "confirm", "message": "This looks like a password or key. AIKB sends it only after you say so.", "reasons": reasons or [app_settings.WARNING]}
    return None

def _read_archive_rows(ws: Path) -> tuple[list[tuple[str, int, str, dict]], int]:
    arch_dir = ws / "_runtime" / "im" / "archive"
    if _has_link(ws, arch_dir) or not arch_dir.is_dir():
        return [], 0
    rows, damaged = [], 0
    for path in sorted(arch_dir.glob("*/*/*.ndjson")):
        valid, dmg, _ = _read_ndjson_fast(ws, path)
        damaged += dmg
        ak = path.parent.parent.name
        rows.extend((m.get("ts_utc") if isinstance(m.get("ts_utc"), str) else "", len(rows) + i, ak, m) for i, m in enumerate(valid))
    return rows, damaged

def _settled(path: Path) -> bytes:
    """All of a mailbox that was moved aside, once whoever had it open is done."""
    time.sleep(_GRACE)
    size = -1
    while size != (size := path.stat().st_size):
        time.sleep(_GRACE / 3)
    return path.read_bytes()

def _put_back(aside: Path, path: Path, lines: list[bytes]) -> None:
    if lines:
        _append_line(path, b"\n".join(lines))
    else:
        _once_free(path, lambda: path.open("ab").close())  # an empty mailbox is still a mailbox
    _once_free(aside, aside.unlink)
    ledger.sync_dir(path.parent)
    _READ_CACHE.pop(path, None)

def _recover(ws: Path, path: Path, others) -> None:
    """Finish what a crash interrupted: every line that is nowhere else goes back into its mailbox."""
    if _has_link(ws, path) or not path.parent.is_dir():
        return
    for aside in sorted(path.parent.glob(f".{path.name}.*.aside")):
        if not ledger.is_link(aside):
            there = {line for one in (path, *others) if one.is_file() and not _has_link(ws, one) for line in box_lines(one.read_bytes())}
            _put_back(aside, path, [line for line in box_lines(aside.read_bytes()) if line not in there])

def _move_aside(path: Path) -> Path:
    aside = path.with_name(f".{path.name}.{uuid.uuid4().hex}.aside")
    for left in range(20, -1, -1):
        try:
            os.rename(path, aside); break
        except PermissionError:  # Windows, while 1.x has it open
            if not left: raise
            time.sleep(0.05)
    ledger.sync_dir(path.parent)
    return aside

def _take_out(ws: Path, path: Path, predicate, keep_elsewhere, order=None) -> list[tuple[bytes, dict]]:
    """Remove lines while 1.x may add some. First the mailbox is moved aside, so that 1.x starts a new one; then the lines to
    remove are kept elsewhere, and all others are added to the new one. A crash leaves the moved file, for _recover."""
    if _has_link(ws, path): raise OSError(_LINK_ERR)
    if not path.is_file(): return []
    if path.stat().st_nlink > 1: raise OSError(_LINK_ERR)
    def split(lines):
        removed, keep = [], []
        for line in lines:
            msg = _parse_json_line(line) or {"_invalid_json": True}
            (removed.append((line, msg)) if predicate(line, msg) else keep.append(line))
        return removed, keep
    if not split(_lines(path.read_bytes()))[0]: return []
    aside = _move_aside(path)
    lines = _lines(_settled(aside))
    removed, keep = split(lines)
    if order is not None:
        order.extend(lines)
    keep_elsewhere(removed)
    _put_back(aside, path, keep)
    return removed

def finish_interrupted(ws: Path) -> None:
    im = ws / "_runtime" / "im"
    if any(_has_link(ws, p) for p in (im, im / "inbox", im / "archive")):
        return
    try:
        for name in {a.name.split(".ndjson.")[0].lstrip(".") for a in (im / "inbox").glob(".*.ndjson.*.aside")}:
            _recover(ws, im / "inbox" / f"{name}.ndjson", list((im / "archive" / name).glob("*/*.ndjson")))
        for a in list((im / "archive").glob("*/*/.*.ndjson.*.aside")):
            _recover(ws, a.with_name(a.name.split(".ndjson.")[0].lstrip(".") + ".ndjson"), [im / "inbox" / f"{a.parent.parent.name}.ndjson"])
    except (OSError, ValueError):
        pass  # it stays where it is, and is tried again next time

# Between computers. A mailbox is a set of lines: who adds one, adds it everywhere, and who archives one, removes it everywhere.
# What was read, archived or sent stays on each computer, as in 1.x.

INBOX = "_runtime/im/inbox/"

def is_mailbox(path: str) -> bool:
    return path.startswith(INBOX) and path.endswith(".ndjson") and _SAFE_KEY.fullmatch(path[len(INBOX):-7]) is not None

def box_lines(data: bytes | None) -> list[bytes]:
    return list(dict.fromkeys(line.rstrip(b"\r") for line in _lines(data or b"")))

def box_bytes(lines: list[bytes]) -> bytes:
    return b"".join(line + b"\n" for line in lines)

def merge_boxes(base: bytes | None, ours: bytes | None, theirs: bytes | None) -> bytes:
    was, here, there = box_lines(base), box_lines(ours), box_lines(theirs)
    gone = (set(was) - set(here)) | (set(was) - set(there))
    # The same order on both computers, whichever of them merges
    def when(line):
        ts = (_parse_json_line(line) or {}).get("ts_utc")
        return (ts if isinstance(ts, str) else "", line)
    kept = [line for line in was if line not in gone]
    return box_bytes(kept + sorted((set(here) | set(there)) - set(was), key=when))

def _texts(value, names=False):
    if isinstance(value, dict):
        value = [x for pair in value.items() for x in pair] if names else list(value.values())
    return [t for v in value for t in _texts(v, names)] if isinstance(value, list) else [] if value is None or isinstance(value, bool) else [str(value)]

def _secret(line: bytes) -> bool:
    if app_settings.read()["secret_check"] == "off":
        return False
    msg = _parse_json_line(line)
    texts, named = _texts(msg), _texts(msg, True)  # a key may be split over two texts, or stand in a field's name
    return any(app_settings.judge(t, owner=False).secrets_found for t in (*named, "\n".join(texts), "\n".join(named)))

def _removed_path(ws: Path, key: str) -> Path:
    return ws / "_runtime" / "im" / "state" / f"{key}.removed"


def _line_hash(line: bytes) -> bytes:
    return hashlib.sha256(line.rstrip(b"\r")).hexdigest().encode("ascii")


def box_to_save(ws: Path, path: str, saved: bytes | None) -> tuple[bytes | None, int]:
    """(what to commit of this mailbox, or None when nothing changed; how many messages stay here because of a password or key).
    A missing line goes only if this computer archived it or removed it from its archive."""
    file, known = ws / path, box_lines(saved)
    if _has_link(ws, file) or not file.is_file() or any(file.parent.glob(f".{file.name}.*.aside")):
        return None, 0
    now = box_lines(file.read_bytes())
    gone = set(known) - set(now)
    if gone:
        archive = ws / "_runtime" / "im" / "archive" / file.stem
        kept = [f for f in archive.glob("*/*.ndjson") if not _has_link(ws, f)]
        archived = {line for f in kept for line in box_lines(f.read_bytes())}
        removed = _removed_path(ws, file.stem)
        hashes = (set(removed.read_bytes().splitlines())
                  if not _has_link(ws, removed) and removed.is_file() else set())
        gone = {line for line in gone if line in archived or _line_hash(line) in hashes}
    new = [line for line in now if line not in known and _parse_json_line(line) is not None]
    held = {line for line in new if _secret(line)}
    wanted = [line for line in known if line not in gone] + [line for line in new if line not in held]
    return (None if set(wanted) == set(known) else box_bytes(wanted)), len(held)

def take_in_box(ws: Path, path: str, before: bytes | None, after: bytes | None) -> None:
    """Bring what changed between two versions into the mailbox in use. Lines that only this computer has stay. Safe to repeat."""
    file, old, new = ws / path, box_lines(before), box_lines(after)
    if _has_link(ws, file):
        raise OSError(_LINK_ERR)
    added, gone = set(new) - set(old), set(old) - set(new)
    there = box_lines(file.read_bytes()) if file.is_file() else []
    if added <= set(there) and not gone & set(there):
        return
    file.parent.mkdir(parents=True, exist_ok=True)
    if not file.is_file():
        return _append_line(file, box_bytes(new)) if new else None
    if file.stat().st_nlink > 1:
        raise OSError(_LINK_ERR)
    aside = _move_aside(file)
    there = box_lines(_settled(aside))
    # What was archived here meanwhile stays out. After a crash _recover brings back all of the old file, and this is done again.
    _put_back(aside, file, [line for line in new if line in there or line in added] + [line for line in there if line not in set(old) | set(new)])

def _append_missing(path, lines):
    there = set(_lines(path.read_bytes())) if path.is_file() else set()
    missing = [raw for raw in lines if raw not in there]
    if missing:
        _append_line(path, b"\n".join(missing))

def _message_id(msg):
    mid = msg.get("id")
    return mid if isinstance(mid, str) and 0 < len(mid) <= 200 else ""

def _valid_ids(ids):
    return ids is None or (
        isinstance(ids, list)
        and all(isinstance(mid, str) and 0 < len(mid) <= 200 for mid in ids)
    )

def _writable_files(*paths):
    for path in paths:
        parent = path.parent
        while not parent.exists():
            parent = parent.parent
        if not os.access(parent, os.W_OK) or (
            path.exists() and (not path.is_file() or path.stat().st_nlink > 1 or not os.access(path, os.W_OK))
        ):
            raise OSError("Messages cannot be changed")

def _answers(read):
    @functools.wraps(read)
    def answer(*args, **kwargs):
        try:
            return read(*args, **kwargs)
        except platform_dirs.WorkspaceChanged as exc:
            return {"status": "error", "message": str(exc)}
        except OSError:
            return {"status": "error", "message": "AIKB could not read the messages. Close other AIKB windows and try again."}
    return answer

class MessagesOwner:
    """Window-only owner actions for 1.x _runtime/im/ messages."""

    def _im_legacy(self, service) -> bool:
        return service.legacy_1x or legacy_markdown.requires_upgrade(
            self.workspace_dir, first_steps._read(self.workspace_dir / ".aikb" / "workspace.json"))

    def _im_available(self) -> bool:
        inbox = self.workspace_dir / "_runtime" / "im" / "inbox"
        try:
            service = getattr(self, "service", getattr(self, "m1", None))
            if service is not None and self._im_legacy(service):
                return False
            if _has_link(self.workspace_dir, inbox):
                return False
            if any(p.exists() and not p.is_dir() for p in (inbox, *list(inbox.parents)[:2])):
                return False
            return inbox.is_dir() or service is not None
        except OSError:
            return False

    def _check_writable(self, *paths: Path) -> dict | None:
        service = getattr(self, "service", getattr(self, "m1", None))
        if service is not None and self._im_legacy(service):
            return {"status": "error", "message": "Approve the workspace upgrade before using Messages."}
        if memory_store.upgrading(self.workspace_dir):
            return {"status": "error", "message": memory_store.WORDS["upgrading"]}
        im = self.workspace_dir / "_runtime" / "im"
        if any(_has_link(self.workspace_dir, p) for p in (im, im / "inbox", im / "archive", im / "state", *paths)):
            return {"status": "error", "message": _LINK_ERR}
        return None

    def _unread(self, key: str, valid: list[dict]) -> tuple[set[str], int]:
        raw = _load_state(self.workspace_dir, key).get("acked_ids")
        acked = {x for x in raw if isinstance(x, str) and x} if isinstance(raw, list) else set()
        return acked, sum(1 for m in valid if not (isinstance(m.get("id"), str) and m["id"] in acked))

    @_answers
    def messages_summary(self) -> dict:
        if not self._im_available():
            return {"status": "ok", "available": False, "owner_unread": 0}
        with self._turn():  # a mailbox that is being changed is not empty
            valid, _, _ = _read_ndjson_fast(self.workspace_dir, self.workspace_dir / "_runtime" / "im" / "inbox" / "owner.ndjson")
            return {"status": "ok", "available": True, "owner_unread": self._unread("owner", valid)[1]}

    def _changed(self, *args) -> list:
        try:
            return _take_out(*args)
        except OSError:
            self._finish_interrupted()
            raise

    @contextmanager
    def _turn(self, *, save=True):
        with _locked(self.workspace_dir, save=save):
            with suppress(platform_dirs.WorkspaceChanged):
                if not save:
                    platform_dirs.require_current(self.workspace_dir)
                self._finish_interrupted()
            yield

    def _finish_interrupted(self) -> None:
        if not self._check_writable():
            finish_interrupted(self.workspace_dir)

    @_answers
    def messages_overview(self) -> dict:
        with self._turn(save=False):
            return self._overview()

    def _overview(self) -> dict:
        if not self._im_available():
            return {"status": "ok", "available": False, "owner_unread": 0, "boxes": []}
        inbox_dir = self.workspace_dir / "_runtime" / "im" / "inbox"
        try:
            found = [p.stem for p in sorted(inbox_dir.iterdir(), key=lambda x: x.name)
                     if not ledger.is_link(p) and p.is_file() and p.suffix == ".ndjson" and _SAFE_KEY.fullmatch(p.stem)]
        except FileNotFoundError:
            found = []
        except OSError:
            return {"status": "ok", "available": False, "owner_unread": 0, "boxes": []}
        ordered = (["owner"] if "owner" in found else []) + [k for k in found if k not in ("owner", "broadcast")] + ["broadcast"]
        boxes, owner_unread = [], 0
        for key in ordered:
            valid, damaged, inferred = _read_ndjson_fast(self.workspace_dir, inbox_dir / f"{key}.ndjson")
            _, unread = self._unread(key, valid)
            if key == "owner":
                owner_unread = unread
            boxes.append({"key": key, "label": _box_label(key, inferred), "unread": unread, "total": len(valid), "damaged": damaged, "kind": "broadcast" if key == "broadcast" else "inbox"})
        arch_rows, arch_dmg = _read_archive_rows(self.workspace_dir)
        boxes.append({"key": "archive", "label": "Archive", "unread": 0, "total": len(arch_rows), "damaged": arch_dmg, "kind": "archive"})
        return {"status": "ok", "available": True, "owner_unread": owner_unread, "boxes": boxes}

    @_answers
    def messages_list(self, box: str = "owner", limit: int = 100, offset: int = 0, sort: str = "newest") -> dict:
        with self._turn(save=False):
            return self._list(box, limit, offset, sort)

    def _list(self, box, limit, offset, sort) -> dict:
        if not isinstance(box, str) or sort not in ("newest", "oldest", "sender", "subject"):
            return {"status": "error", "message": "Unknown inbox or sort order."}
        key = (box or "owner").strip().lower()
        if not _SAFE_KEY.fullmatch(key):
            return {"status": "error", "message": "Unknown inbox."}
        try:
            limit, offset = max(1, min(int(limit or 100), 500)), max(0, int(offset or 0))
        except (TypeError, ValueError, OverflowError):
            return {"status": "error", "message": "Invalid message page."}
        if not self._im_available():
            return {"status": "ok", "available": False, "box": key, "label": _box_label(key), "items": [], "total": 0, "unread": 0, "damaged": 0, "has_more": False}
        if key == "archive":
            rows, damaged = _read_archive_rows(self.workspace_dir)
            label, acked, unread, archived = "Archive", set(), 0, True
        else:
            valid, damaged, inferred = _read_ndjson_fast(self.workspace_dir, self.workspace_dir / "_runtime" / "im" / "inbox" / f"{key}.ndjson")
            acked, unread = self._unread(key, valid)
            rows = [(m.get("ts_utc") if isinstance(m.get("ts_utc"), str) else "", i, key, m) for i, m in enumerate(valid)]
            label, archived = _box_label(key, inferred), False
        rows.sort(key=lambda r: (r[0], r[1]), reverse=sort != "oldest")
        if sort in ("sender", "subject"):
            field = "from" if sort == "sender" else "summary"
            rows.sort(key=lambda r: value.casefold() if isinstance(value := r[3].get(field), str) else "")
        # The first page carries IDs for selection, including rows outside the visible page.
        selection = {"ids": [mid for _, _, _, m in rows if (mid := _message_id(m))]} if offset == 0 else {}
        return {**selection, "status": "ok", "available": True, "box": key, "label": label, "items": [_format_item(m, ak, acked, archived) for _, _, ak, m in rows[offset : offset + limit]],
                "total": len(rows), "unread": unread, "damaged": damaged, "has_more": offset + limit < len(rows)}

    def messages_send(self, to_agent: str, summary: str, body: str = "", confirmed: bool = False) -> dict:
        if not self.workspace_dir.is_dir():
            return {"status": "error", "message": "AIKB folder is not available."}
        to_raw, summary_clean, body_clean = (to_agent or "").strip(), (summary or "").strip(), (body or "").rstrip()
        if not to_raw or not summary_clean:
            return {"status": "error", "message": "Choose who to message." if not to_raw else "Write a subject first."}
        if held := _screen_message(summary_clean, body_clean, confirmed):
            return held
        to_key = agent_key(to_raw)
        to_value, target_key = ("broadcast", "broadcast") if to_key in ("everyone", "broadcast") else (to_raw, to_key)
        if not _SAFE_KEY.fullmatch(target_key):
            return {"status": "error", "message": "AIKB cannot use this name. Choose another one."}
        dest = self.workspace_dir / "_runtime" / "im" / "inbox" / f"{target_key}.ndjson"
        if err := self._check_writable(dest):
            return err
        msg_id = str(uuid.uuid4())
        payload = {"id": msg_id, "ts_utc": _ts_utc_now(), "from": "Owner", "to": to_value, "cc": [], "severity": "info", "repo": "", "scope": "", "summary": summary_clean, "body": body_clean, "thread_id": "", "reply_to": "", "links": []}
        try:
            with self._turn():
                _ensure_im_dirs(self.workspace_dir); _append_line(dest, _encode_1x_json(payload))
        except UnicodeError:
            return {"status": "error", "message": "The message has a character that cannot be saved. Remove it and send again."}
        except platform_dirs.WorkspaceChanged as exc:
            return {"status": "error", "message": str(exc)}
        except OSError:
            return {"status": "error", "message": "Could not save the message. Check folder permissions."}
        return {"status": "ok", "id": msg_id, "box": target_key, "message": _format_item(payload, target_key, set(), False)}

    def messages_read(self, msg_id: str) -> dict:
        """The person opened a message meant for them. What agents have read is theirs to say."""
        path = self.workspace_dir / "_runtime" / "im" / "state" / "owner.json"
        if not isinstance(msg_id, str) or not msg_id or not self._im_available():
            return {"status": "error", "message": "Unknown message."}
        if err := self._check_writable(path):
            return err
        try:
            with self._turn():
                _update_acked(self.workspace_dir, "owner", msg_id, add=True)
        except platform_dirs.WorkspaceChanged as exc:
            return {"status": "error", "message": str(exc)}
        except OSError:
            return {"status": "error", "message": "Could not mark this message as read."}
        return {"status": "ok"}

    @_answers
    def messages_mark(self, box: str, ids: list[str] | None, read: bool) -> dict:
        if (not isinstance(box, str) or box.strip().lower() != "owner"
                or not _valid_ids(ids) or not isinstance(read, bool)):
            return {"status": "error", "message": "Choose messages in your inbox."}
        ws = self.workspace_dir
        im = ws / "_runtime" / "im"
        inbox, state_path = im / "inbox" / "owner.ndjson", im / "state" / "owner.json"
        with self._turn():
            if err := self._check_writable(inbox, state_path):
                return err
            _writable_files(inbox, state_path)
            valid, _, _ = _read_ndjson_fast(ws, inbox)
            matched = {_message_id(m) for m in valid} - {""}
            if ids is not None:
                matched.intersection_update(ids)
            if matched:
                state = _state_to_change(ws, "owner", state_path)
                acked = {mid for mid in state.get("acked_ids", []) if isinstance(mid, str)}
                _write_acked(state_path, state, acked | matched if read else acked - matched)
        return {"status": "ok", "count": len(matched)}

    @_answers
    def messages_archive_many(self, box: str, ids: list[str] | None) -> dict:
        key = box.strip().lower() if isinstance(box, str) else ""
        if not _SAFE_KEY.fullmatch(key) or key == "archive" or not _valid_ids(ids):
            return {"status": "error", "message": "Choose messages in an inbox."}
        ws = self.workspace_dir
        im = ws / "_runtime" / "im"
        inbox, state_path = im / "inbox" / f"{key}.ndjson", im / "state" / f"{key}.json"
        wanted = None if ids is None else set(ids)
        groups, order = {}, []

        def archive_rows(rows):
            for raw, msg in rows:
                ts = msg.get("ts_utc")
                dest = _archive_path(ws, key, ts if isinstance(ts, str) else "")
                groups.setdefault(dest, []).append(raw)
            _writable_files(*groups)
            for dest, lines in groups.items():
                _append_missing(dest, lines)

        with self._turn():
            if err := self._check_writable(inbox, state_path):
                return err
            if not inbox.is_file() and key not in ("owner", "broadcast"):
                return {"status": "error", "message": "Unknown inbox."}
            _writable_files(inbox, state_path)
            removed = self._changed(ws, inbox, lambda _, m: (mid := _message_id(m)) and (wanted is None or mid in wanted), archive_rows, order)
            matched = {_message_id(m) for _, m in removed}
            token = None
            if removed:
                state = _state_to_change(ws, key, state_path)
                acked = {mid for mid in state.get("acked_ids", []) if isinstance(mid, str)}
                _write_acked(state_path, state, acked - matched)
                token = self._remember_archive({"box": key, "groups": groups, "order": order, "acked": acked & matched})
        return {"status": "ok", "count": len(removed), "skipped": 0 if wanted is None else len(wanted - matched), "undo_token": token}

    @_answers
    def messages_delete_many(self, ids: list[str] | None, box: str = "archive") -> dict:
        if not isinstance(box, str) or box.strip().lower() != "archive" or not _valid_ids(ids):
            return {"status": "error", "message": "Only archived messages can be removed for good."}
        ws = self.workspace_dir
        archive = ws / "_runtime" / "im" / "archive"
        wanted = None if ids is None else set(ids)
        count = 0
        with self._turn():
            if err := self._check_writable(archive):
                return err
            paths = sorted(archive.glob("*/*/*.ndjson"))
            evidence = {path: _removed_path(ws, path.parents[1].name) for path in paths}
            markers = set(evidence.values())
            if err := self._check_writable(*paths, *markers):
                return err
            _writable_files(*paths, *markers)
            for path, removed in evidence.items():
                def remember(rows):
                    if rows:
                        # Keep evidence before dropping the only local copy.
                        _append_line(removed, b"\n".join(_line_hash(raw) for raw, _ in rows))

                count += len(self._changed(ws, path,
                                           lambda _, m: (mid := _message_id(m)) and (wanted is None or mid in wanted),
                                           remember))
        return {"status": "ok", "count": count}

    def messages_archive(self, box: str, msg_id: str) -> dict:
        key, mid = (box or "").strip().lower(), (msg_id or "").strip()
        if not _SAFE_KEY.fullmatch(key) or key == "archive" or not mid:
            return {"status": "error", "message": "Choose a message to archive." if not mid else "Cannot archive from here."}
        im = self.workspace_dir / "_runtime" / "im"
        inbox_path, state_path = im / "inbox" / f"{key}.ndjson", im / "state" / f"{key}.json"
        if err := self._check_writable(inbox_path, state_path):
            return err
        if not self._im_available():
            return {"status": "error", "message": "Messages folder is not available."}
        archived_paths: list[tuple[Path, bytes]] = []
        def write_to_archive(rows: list[tuple[bytes, dict]]) -> None:
            _ensure_im_dirs(self.workspace_dir)
            for raw, msg in rows:
                ts = msg.get("ts_utc") if isinstance(msg, dict) and isinstance(msg.get("ts_utc"), str) and msg.get("ts_utc") else _ts_utc_now()
                dest = _archive_path(self.workspace_dir, key, ts)
                if not dest.is_file() or raw not in _lines(dest.read_bytes()):  # there already after a crash
                    _append_line(dest, raw)
                archived_paths.append((dest, raw))
        try:
            with self._turn():
                if not self._changed(self.workspace_dir, inbox_path, lambda _r, m: isinstance(m, dict) and m.get("id") == mid, write_to_archive):
                    return {"status": "error", "message": "This message is no longer in the inbox."}
                was_acked = _update_acked(self.workspace_dir, key, mid, add=False)
        except OSError:
            return {"status": "error", "message": "Could not archive the message. Try again."}
        token = self._remember_archive({"box": key, "id": mid, "entries": archived_paths, "was_acked": was_acked})
        return {"status": "ok", "undo_token": token, "box": key, "id": mid}

    def _remember_archive(self, record):
        undos, token = self.__dict__.setdefault("_msg_undos", {}), str(uuid.uuid4())
        undos[token] = record
        if len(undos) > 20:
            undos.pop(next(iter(undos)), None)
        return token

    @_answers
    def _restore_many(self, undos, token):
        ws = self.workspace_dir
        with self._turn():
            if not (record := undos.get(token)):
                return {"status": "error", "message": "Nothing to undo."}
            key = record["box"]
            im = ws / "_runtime" / "im"
            inbox, state_path = im / "inbox" / f"{key}.ndjson", im / "state" / f"{key}.json"
            groups = record["groups"]
            if err := self._check_writable(inbox, state_path, *groups):
                return err
            _writable_files(inbox, state_path, *groups)
            for path, lines in groups.items():
                targets = set(lines)
                self._changed(ws, path, lambda raw, _: raw in targets,
                              lambda rows: _append_missing(inbox, [raw for raw, _ in rows]))
            order = {raw: i for i, raw in enumerate(record["order"])}

            def in_order(rows):
                lines = sorted((raw for raw, _ in rows), key=lambda raw: order.get(raw, len(order)))
                _append_line(inbox, b"\n".join(lines))

            restored = self._changed(ws, inbox, lambda *_: True, in_order)
            restore_acked = record["acked"] & {_message_id(m) for _, m in restored}
            if restore_acked:
                state = _state_to_change(ws, key, state_path)
                acked = {mid for mid in state.get("acked_ids", []) if isinstance(mid, str)}
                _write_acked(state_path, state, acked | restore_acked)
            undos.pop(token)
        return {"status": "ok", "box": key}

    def messages_unarchive(self, undo_token: str) -> dict:
        undos = self.__dict__.get("_msg_undos") or {}
        if not isinstance(undo_token, str) or not (record := undos.get(undo_token)):
            return {"status": "error", "message": "Nothing to undo."}
        if "groups" in record:
            return self._restore_many(undos, undo_token)
        key, mid, entries, was_acked = record["box"], record["id"], record["entries"], record["was_acked"]
        im = self.workspace_dir / "_runtime" / "im"
        inbox_path, state_path = im / "inbox" / f"{key}.ndjson", im / "state" / f"{key}.json"
        if err := self._check_writable(inbox_path, state_path, *(p for p, _ in entries)):
            return err
        try:
            with self._turn():
                _ensure_im_dirs(self.workspace_dir)
                def write_to_inbox(rows):
                    there = _lines(inbox_path.read_bytes()) if inbox_path.is_file() else []
                    for raw, _ in rows:
                        if raw not in there: _append_line(inbox_path, raw)
                for arch_path, target_raw in entries:
                    if not self._changed(self.workspace_dir, arch_path, lambda r, _m, _t=target_raw: r == _t, write_to_inbox):
                        if not inbox_path.is_file() or target_raw not in _lines(inbox_path.read_bytes()):
                            return {"status": "error", "message": "This message is no longer in the archive."}
                if was_acked:
                    _update_acked(self.workspace_dir, key, mid, add=True)
        except OSError:
            return {"status": "error", "message": "Could not restore the message. Try again."}
        undos.pop(undo_token, None)
        return {"status": "ok", "box": key, "id": mid}
