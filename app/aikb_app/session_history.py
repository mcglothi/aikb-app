"""Keep a full, compressed copy of what the assistants on this computer did.

Off until the person turns it on. Until then no session is looked at and nothing is written.
The copy stays on this computer, outside the AIKB folder. Every session is kept as pieces of its own bytes. A piece that the
index names is never changed, so an interrupted copy loses nothing, and a session that its app deletes or rewrites stays here.
"""
from contextlib import suppress
from datetime import datetime, timezone
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import stat
import threading
import time
import uuid

from aikb_app import app_settings, filelock, meld_live, platform_dirs

APPS = ("claude-code", "codex")
MIB = 1024 * 1024
PIECE = 32 * MIB  # of the session's own bytes
SOON = 15 * 60  # a session in use is copied when it grew by this much, or was quiet for this long
GREW = MIB
TRIES = 20 if os.name == "nt" else 1
SPARE = 2048 * MIB  # disk space that is left alone
EVERY = 10 * 60
SESSION = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
ROLLOUT = re.compile(r"(rollout-.+)\.jsonl(\.zst)?")
KEY = re.compile(r"[0-9a-f]{24}")


class Full(Exception):
    """The disk has no room to spare."""


class Stopped(Exception):
    pass


def root():
    return platform_dirs.base_dir() / "history"


def _roots(home, env):
    for app, variable, default in (("claude-code", "CLAUDE_CONFIG_DIR", ".claude"), ("codex", "CODEX_HOME", ".codex")):
        with suppress(OSError, RuntimeError, ValueError):
            yield app, (Path(env[variable]).expanduser() if env.get(variable) else home / default).resolve(strict=True)


def _under(folder, depth=6):
    """Every plain file below a folder. Links are never followed."""
    with suppress(OSError):
        with os.scandir(folder) as entries:
            for entry in entries:
                with suppress(OSError):
                    info = entry.stat(follow_symlinks=False)
                    if meld_live._plain(info, stat.S_ISREG):
                        yield Path(entry.path)
                    elif depth and meld_live._plain(info, stat.S_ISDIR):
                        yield from _under(Path(entry.path), depth - 1)


def sources(home=None, env=None):
    """(app, name that stays the same for a session, path, whether the app compressed it already)"""
    env = os.environ if env is None else env
    home = Path(env.get("AIKB_APP_HOME") or Path.home()) if home is None else Path(home)
    for app, place in _roots(home, env):
        if app == "claude-code":
            top = place / "projects"
            for path in _under(top):
                parts = path.relative_to(top).parts
                if len(parts) == 2 and re.fullmatch(SESSION + r"\.jsonl", parts[1]) or len(parts) > 2 and re.fullmatch(SESSION, parts[1]):
                    yield app, "/".join(parts), path, False
        else:  # Codex moves a session it archives, and compresses an old one
            for part in ("sessions", "archived_sessions"):
                for path in _under(place / part):
                    if found := ROLLOUT.fullmatch(path.name):
                        yield app, found[1], path, bool(found[2])


def _key(app, name):
    return hashlib.sha256(f"{app}/{name}".encode("utf-8", "surrogatepass")).hexdigest()[:24]


def session(app, name):
    """The same for a session and the files of its helpers and tools, also when its app renames the project folder."""
    return _key(app + "-session", name.split("/")[1].removesuffix(".jsonl") if app == "claude-code" else name)


_refused = 0.0  # until then, no index is waited for: one could not be read however long that took


def _patiently(work, tries=None):
    """Windows refuses to read, replace or delete a file during the moment that something else has it open."""
    for left in reversed(range(tries or TRIES)):
        try:
            return work()
        except PermissionError:
            if not left:
                raise
            time.sleep(0.05)


def _index(key):
    """What is kept of one session, {} when nothing is, or None when that cannot be read."""
    global _refused
    try:
        found = json.loads(_patiently(lambda: (root() / key / "index.json").read_text(encoding="utf-8"), 1 if time.monotonic() < _refused else None))
        return found if isinstance(found, dict) and isinstance(found.get("versions"), list) else None
    except FileNotFoundError:
        return {}
    except PermissionError:
        if time.monotonic() >= _refused:
            _refused = time.monotonic() + 10
        return None
    except (OSError, ValueError):
        return None


def _write(path, data):
    temp = path.with_name(uuid.uuid4().hex + ".tmp")
    try:
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600), "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        _patiently(lambda: os.replace(temp, path))
    finally:
        temp.unlink(missing_ok=True)


def _save(key, index):
    _write(root() / key / "index.json", json.dumps(index).encode("utf-8", "surrogatepass"))


def _open(path):
    """The file itself, and never what a link put in its place."""
    before = path.lstat()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
    handle = os.fdopen(os.open(path, flags), "rb", buffering=0)  # a second look must not come from a buffer
    now = os.fstat(handle.fileno())
    if not meld_live._plain(now, stat.S_ISREG) or not os.path.samestat(before, now) or path.resolve(strict=True) != path:
        handle.close()
        raise OSError("not a plain file")
    return handle, now


def _state(what):
    info = what if isinstance(what, os.stat_result) else os.fstat(what.fileno())
    return info.st_size, info.st_mtime_ns


def _parts(handle, length, stop):
    while length > 0:
        if stop.is_set():
            raise Stopped()
        data = handle.read(min(MIB, length))
        if not data:
            return
        length -= len(data)
        yield data


def _same(handle, version, stop):
    """Whether the file still begins with everything that was copied."""
    for piece in version["pieces"]:
        digest, seen = hashlib.sha256(), 0
        for data in _parts(handle, piece["size"], stop):
            digest.update(data)
            seen += len(data)
        if seen != piece["size"] or digest.hexdigest() != piece["sha256"]:
            return False
    return True


def _about(app, data):
    """The folder and the first request, for the list. Only what the beginning tells."""
    parse, folder, title = meld_live._claude if app == "claude-code" else meld_live._codex, "", ""
    for line in data.split(b"\n"):
        row = meld_live._row(line)
        if app == "codex" and row.get("type") == "session_meta":
            folder = folder or meld_live._text(meld_live._obj(row.get("payload")).get("cwd"))
        if found := parse(row):
            title, folder = title or found[1], folder or found[4]
        if title and folder:
            break
    return {name: value.encode("utf-8", "replace").decode() for name, value in (("folder", folder), ("title", title[:200])) if value}


def _time_kept(raw, packed):
    """Codex gives the compressed file the time of the session. Some disks keep whole seconds only."""
    return packed == raw or packed == raw // 10**9 * 10**9


def _copy(app, name, path, packed, stop, now):
    """The number of new bytes that are kept. The index names them only when all of them fit together."""
    key = _key(app, name)
    index = _index(key)
    if index is None:
        return 0
    versions = index.setdefault("versions", [])
    kind = "zst" if packed else "raw"
    last = next((v for v in reversed(versions) if v["kind"] == kind), None)
    info = path.lstat()
    state = [info.st_size, info.st_mtime_ns, info.st_ino]
    if last and last["state"] == state:
        return 0
    if packed and any(v["kind"] == "raw" and v.get("whole") and _time_kept(v["state"][1], info.st_mtime_ns) for v in versions):
        return 0  # Codex compressed what is already here
    had = sum(p["size"] for p in last["pieces"]) if last else 0
    if 0 <= info.st_size - had < GREW and 0 <= now - info.st_mtime < SOON:
        return 0
    handle, info = _open(path)
    with handle:
        if not last or info.st_size < had or not _same(handle, last, stop):
            handle.seek(0)
            last, had = dict(kind=kind, pieces=[]), 0
            versions.append(last)
        folder = root() / key
        if stop.is_set():
            raise Stopped()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        index.update(app=app, name=name)
        if not (folder / "index.json").exists():
            _save(key, dict(app=app, name=name, versions=[]))  # so that deleting the session finds what a crash leaves here
        if shutil.disk_usage(folder).free < SPARE + info.st_size - had:
            raise Full()
        added = 0
        while had < info.st_size:
            if shutil.disk_usage(folder).free < SPARE:
                raise Full()
            digest, size, packer, out = hashlib.sha256(), 0, None if packed else lzma.LZMACompressor(preset=1), []
            for data in _parts(handle, min(PIECE, info.st_size - had), stop):
                if not had and not size and not packed and name.count("/") < 2:
                    index.update({k: v for k, v in _about(app, data).items() if not index.get(k)})
                digest.update(data)
                size += len(data)
                out.append(packer.compress(data) if packer else data)
            if not size:
                break  # shorter than a moment ago
            if packer:
                out.append(packer.flush())
            data = b"".join(out)
            file = f"{versions.index(last) + 1:03}-{had:013}.{'zst' if packed else 'xz'}"
            if stop.is_set():
                raise Stopped()
            _write(folder / file, data)
            last["pieces"].append(dict(file=file, size=size, sha256=digest.hexdigest(), kept=len(data)))
            had, added = had + size, added + size
        same = (after := _state(handle)) == _state(info)
        for _ in range(3 if added and not same else 0):
            handle.seek(0)
            if not _same(handle, last, stop):
                return 0  # rewritten meanwhile: this is neither the old session nor the new one
            before, after = after, _state(handle)
            if after == before:
                break
        else:
            if added and not same:
                return 0  # it changes all the time: next time
        if stop.is_set():
            raise Stopped()
        last.update(state=[had, info.st_mtime_ns, info.st_ino], whole=same and had == info.st_size)
        index["changed"] = info.st_mtime
        _save(key, index)
    return added


_ONE = threading.Lock()


def _locked():
    folder = root()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return os.open(folder / "lock", os.O_RDWR | os.O_CREAT, 0o600)


def alone(work):
    """Do it while no other AIKB does, or None."""
    if not _ONE.acquire(blocking=False):
        return None
    try:
        fd = _locked()
        try:
            filelock.lock_nb(fd)
        except filelock.LockHeld:
            os.close(fd)
            return None
        try:
            return work()
        finally:
            filelock.unlock(fd)
            os.close(fd)
    finally:
        _ONE.release()


def on():
    return app_settings.read()["keep_history"] is True


class _Until:
    """Set when the caller wants to stop, or the person turned the history off."""

    def __init__(self, stop):
        self.stop = stop

    def is_set(self):
        return self.stop.is_set() or not on()


def run(*, home=None, env=None, stop=None, now=None):
    """One look at every session. The oldest come first: they are the next ones their app deletes."""
    stop = _Until(stop or threading.Event())
    if not on():
        return dict(status="off")

    def work():
        found, gone = [], _gone()
        for item in sources(home, env):
            if stop.is_set():
                break
            if session(item[0], item[1]) in gone:
                continue
            with suppress(OSError):
                found.append((item[2].lstat().st_mtime, item))
        added = problems = 0
        status = "ok"
        for _, (app, name, path, packed) in sorted(found, key=lambda pair: (pair[0], pair[1][1])):
            if stop.is_set():
                status = "stopped"
                break
            try:
                added += _copy(app, name, path, packed, stop, time.time() if now is None else now)
            except Stopped:
                status = "stopped"
                break
            except Full:
                status = "full"
                break
            except FileNotFoundError:
                pass  # its app moved or deleted it just now
            except (OSError, KeyError, TypeError, ValueError):
                problems += 1
        result = dict(status=status, added=added, problems=problems, at=datetime.now(timezone.utc).isoformat())
        if on():
            _write(root() / "last.json", json.dumps(result).encode())
        return result
    return alone(work) or dict(status="busy")


def read(key, version=-1, at=0):
    """The session's own bytes from there on, piece by piece. Each is checked against what was written."""
    kept = _index(key)
    if not kept or not kept["versions"]:
        return
    chosen = kept["versions"][version]
    if chosen["kind"] != "raw":
        raise ValueError("compressed by its app")
    for piece in chosen["pieces"]:
        if at >= piece["size"]:
            at -= piece["size"]
            continue
        data = lzma.decompress(_patiently((root() / key / piece["file"]).read_bytes))
        if hashlib.sha256(data).hexdigest() != piece["sha256"]:
            raise ValueError("damaged")
        yield data[at:]
        at = 0


def any_kept():
    with suppress(OSError):
        return any(KEY.fullmatch(entry.name) for entry in root().iterdir())
    return False


def last():
    """How the last look at the sessions went."""
    try:
        found = json.loads((root() / "last.json").read_text(encoding="utf-8"))
        return found if isinstance(found, dict) else {}
    except (OSError, ValueError):
        return {}


def listing(look=None):
    look = look or _index
    result = []
    with suppress(OSError):
        for entry in sorted(root().iterdir()):
            if KEY.fullmatch(entry.name) and (index := look(entry.name)) and index["versions"]:
                pieces = [p for v in index["versions"] for p in v["pieces"]]
                result.append(dict(key=entry.name, app=index["app"], name=index["name"], title=index.get("title", ""), folder=index.get("folder", ""),
                                   changed=index.get("changed", 0), size=sum(p["kept"] for p in pieces), session=session(index["app"], index["name"]),
                                   versions=[n for n, v in enumerate(index["versions"]) if v["kind"] == "raw"]))
    return sorted(result, key=lambda row: row["changed"], reverse=True)


def _gone():
    """The sessions that the person deleted. They are not copied again, although their app may still have them."""
    try:
        return {path.name for path in (root() / "deleted").iterdir()}
    except FileNotFoundError:
        return set()


def _remove(folder):
    """The index goes last: what could not be deleted stays in the list."""
    for path in folder.iterdir():
        if path.name != "index.json":
            _patiently(path.unlink)
    _patiently(lambda: (folder / "index.json").unlink(missing_ok=True))
    _patiently(folder.rmdir)


def forget(chosen):
    """Delete a session, with everything of its helpers and tools. None while another copy runs."""
    if not isinstance(chosen, str) or not KEY.fullmatch(chosen):
        return False

    def work():
        (root() / "deleted").mkdir(mode=0o700, exist_ok=True)
        _write(root() / "deleted" / chosen, b"")
        known = True
        for folder in list(root().iterdir()):
            if KEY.fullmatch(folder.name):
                index = _index(folder.name)
                if index is None:
                    known = False  # it may belong to this session
                elif index and session(index["app"], index["name"]) == chosen:
                    _remove(folder)
        return known
    return alone(work)


def clear(before=lambda: True):
    """Delete everything, also which single sessions were deleted. "before" runs when nothing is being copied any more."""
    def work():
        if not before():
            return False
        for path in list(root().iterdir()):
            if KEY.fullmatch(path.name):
                _remove(path)
            elif path.name == "deleted":
                shutil.rmtree(path)
            elif path.name != "lock":
                _patiently(path.unlink)
        return True
    return alone(work)


class Keeper:
    """Copies while the window is open."""

    def __init__(self):
        self.stop, self.wake, self.thread, self.busy = threading.Event(), threading.Event(), None, False
        self.held, self.turn = 0, threading.Lock()

    def is_set(self):
        return self.stop.is_set() or self.held > 0

    def hold(self):
        """Let go of the history soon, and leave it alone until go_on()."""
        with self.turn:
            self.held += 1

    def go_on(self):
        with self.turn:
            self.held -= 1
        self.wake.set()

    def start(self):
        self.thread = threading.Thread(target=self._loop, name="aikb-history", daemon=True)
        self.thread.start()

    def _loop(self):
        while not self.stop.is_set():
            self.wake.clear()
            if self.stop.is_set():  # it closed just before the line above
                return
            if not self.held:
                self.busy = on()
                with suppress(Exception):
                    run(stop=self)
                self.busy = False
            self.wake.wait(EVERY)

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.thread:
            self.thread.join(5)
