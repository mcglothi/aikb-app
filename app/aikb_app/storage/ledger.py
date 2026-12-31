"""Store for AIKB records: saving, recall, Git and backups. See FORMAT-4.md and FORMAT-5.md."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager, suppress
from copy import deepcopy
import errno
from functools import lru_cache
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import sqlite3
import stat
import tempfile
import threading
import time
import uuid

from .records import (DAMAGE, DIR, EXT, FOREIGN, FORM, HELD, ID, LATEST_VERSION, LIMIT, MAX_USER_TAGS, NAME,
                      TAG_FIELDS, VERSION, Answer, Index, Item, Reason, b32, candidate, candidate_fields, candidates_of, contains_rejected, encode,
                      file_name, new_id, read, scopes_of, split_name, state_of, tag_key, unify)
from .tips import GitTrouble, Tips

WORKSPACE = "workspace.json"
ATTRIBUTES = f"*{EXT} -text\n"


# Files

def sync_dir(path):
    if os.name != "nt":
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_file(path, raw):
    with open(path, "wb") as f:
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())


def write_files(files):
    """Write and flush many files. Flushes in parallel share disk commits: on ext4, ten times faster."""
    with ThreadPoolExecutor(64) as pool:
        list(pool.map(lambda item: write_file(*item), files.items()))
    for folder in {path.parent for path in files}:
        sync_dir(folder)


def is_junction(path):
    return getattr(os.path, "isjunction", lambda p: False)(path)


def is_link(path):
    return os.path.islink(path) or is_junction(path)  # neither raises, unlike Path.is_symlink in some Python versions


def content(path):
    """Bytes of an ordinary file, or None if they cannot be had. Raises FileNotFoundError."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return None
        with open(path, "rb") as f:
            raw = f.read(LIMIT + 16)
            return raw if len(raw) < LIMIT + 16 or read(path.name, raw, "") is None else raw + f.read()
    except FileNotFoundError:
        raise
    except OSError:
        return None


def contents(folder, names):
    """What content() gives for each of these names, or the FileNotFoundError. Windows checks a new file for about
    20 ms when it is first opened, but many at a time."""
    def one(name):
        try:
            return content(folder / name)
        except FileNotFoundError as exc:
            return exc
    if len(names) < 4:
        return {name: one(name) for name in names}
    with ThreadPoolExecutor(min(16, len(names))) as pool:
        return dict(zip(names, pool.map(one, names)))


def publish(root, files):
    """Create the records folder with all of these files, {path in it: bytes}, or not at all."""
    stage = root / (DIR + ".partial")
    try:
        if is_link(root / DIR):
            raise FileExistsError
        os.rmdir(root / DIR)  # Windows does not rename over a folder, not even an empty one
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise ValueError("this folder already has records") from exc
    if stage.exists():
        shutil.rmtree(stage)  # left by an interrupted attempt
    stage.mkdir()
    if any(map(in_held, files)):
        (stage / HELD).mkdir()
    write_files({stage / path: raw for path, raw in files.items()})
    if not os.path.lexists(root / ".gitattributes"):
        write_file(root / ".gitattributes", ATTRIBUTES.encode())
    os.rename(stage, root / DIR)
    sync_dir(root)


def in_held(path):
    return path.split("/")[0].lower() == HELD


def workspace_file(workspace):
    return (json.dumps({"version": VERSION, "workspace": workspace}, sort_keys=True) + "\n").encode()


def workspace_in(raw):
    try:
        found = json.loads(raw)
        return found["workspace"] if ID.fullmatch(found["workspace"]) else None
    except (ValueError, TypeError, KeyError, RecursionError):
        return None


# Errors

class HistoryLost(ValueError):
    """The local database existed and is now missing or damaged. The next save replaces it."""
    def __init__(self):
        super().__init__("accept the lost history first")


class Stopped(Exception):
    """No value can be given or judged. Its text is the reason code."""


class ReviewRequired(ValueError):
    """A value in this record would be withheld. `problems` says why: {reference: code}."""
    def __init__(self, memory, view):
        super().__init__(f"{memory} would be withheld")
        self.memory, self.problems, self.tips = memory, view.problems, view.tips


BUSY = (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)
# Trouble around the database. Every other error while using it means that the database itself is damaged.
AROUND = BUSY + (sqlite3.SQLITE_FULL, sqlite3.SQLITE_IOERR, sqlite3.SQLITE_READONLY, sqlite3.SQLITE_CANTOPEN, sqlite3.SQLITE_PERM,
                 sqlite3.SQLITE_PROTOCOL, sqlite3.SQLITE_NOMEM, sqlite3.SQLITE_INTERRUPT)


@lru_cache(maxsize=256)
def _names_rejected(text, workspace, scope, rejected, max_words):
    """The inbox asks this again for every waiting text each time it is shown."""
    return contains_rejected(text, workspace, scope, rejected, max_words)


def is_code(exc, codes):
    return getattr(exc, "sqlite_errorcode", 0) & 0xFF in codes


class Store:
    patience = 30  # seconds to wait for another writer

    def __init__(self, root, local):
        self.root, self.local = Path(root).resolve(), Path(local).resolve()
        if self.local.is_relative_to(self.root):
            raise ValueError("local state must be outside the workspace")
        self.local.mkdir(parents=True, exist_ok=True)
        self.folder = self.root / DIR
        self.state = self.local / "state.sqlite"
        self.lock = self.local / "lock.sqlite"  # always empty; also shows that `state` existed
        self.damaged = self.local / "state-damaged"
        self.tips = Tips(self.root)
        self.cache_lock = threading.RLock()
        self.held_open, self.texts = None, {}  # see prepare_many
        # Where drafts wait: beside `state`, or in the workspace if that is on another volume.
        self.outbox = self.root / ".aikb-draft"
        self.draft = f"draft-{b32(f'{socket.gethostname()}:{self.local}'.encode(errors='replace'), 10)}-"  # so that no other device's draft is ever removed
        self.unread_commit = None  # after `unread_fetch`: what `skip_commit` needs, if a single commit is to blame
        self.identity = None  # of the database that `index` was loaded from

    @classmethod
    def create(cls, root, local):
        """Set up a new workspace. Other devices receive it by sync or restore."""
        store = cls(root, local)
        publish(store.root, {WORKSPACE: workspace_file(new_id())})
        return store

    # Local state

    @contextmanager
    def _open(self, timeout=None):
        """Open the local database, or raise HistoryLost if it was there and no longer is."""
        with closing(sqlite3.connect(self.state, timeout=timeout or self.patience, isolation_level=None)) as db:
            with self._damage(Exception):
                db.execute("PRAGMA cache_spill=OFF")  # a large save must not block readers before it commits
                if not self.lock.exists():
                    self._create(db)
                    self.lock.touch()
                db.execute("SELECT seq, ref, name, raw, here FROM records LIMIT 0")
                db.execute("SELECT oid FROM commits LIMIT 0")
                if self.damaged.exists() or "identity" not in self._meta(db):
                    raise HistoryLost
            with self._damage(sqlite3.DatabaseError):
                yield db

    @contextmanager
    def _damage(self, kinds):
        """Turns the errors by which damage to the database shows into HistoryLost."""
        try:
            yield
        except (HistoryLost, OSError, MemoryError):
            raise
        except kinds as exc:
            if is_code(exc, AROUND):
                raise
            self.damaged.touch()  # the next writer must know, even if it would not come across the damage
            self.identity = None
            raise HistoryLost from exc

    @staticmethod
    def _create(db):
        db.execute("BEGIN IMMEDIATE")
        # seq grows with every change to a record, so a reader can ask for what is new.
        db.execute("CREATE TABLE IF NOT EXISTS records (seq INTEGER PRIMARY KEY AUTOINCREMENT, "
                   "ref TEXT UNIQUE NOT NULL, name TEXT NOT NULL, raw BLOB, here INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS commits (oid TEXT PRIMARY KEY)")
        db.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.execute("INSERT OR IGNORE INTO meta VALUES ('identity', ?)", (uuid.uuid4().hex,))
        db.execute("COMMIT")

    @staticmethod
    def _meta(db):
        return dict(db.execute("SELECT key, value FROM meta"))

    @contextmanager
    def _write(self):
        """The single writer in any process. Starts by learning what is new, so that everything
        seen is also remembered. Closing without a commit rolls back."""
        if (db := self._mine()) is not None:
            yield db
            return
        try:
            with self.cache_lock, self._open() as db:
                self._load(db)  # finds any damage before the write begins
        except HistoryLost:
            self._replace_lost_history()
        with self._open() as db:
            # SQLite's own waiting backs off, so a process saving in a tight loop could shut others out.
            deadline = time.monotonic() + self.patience
            db.execute("PRAGMA busy_timeout=0")
            while not db.in_transaction:
                try:
                    db.execute("BEGIN IMMEDIATE")
                except sqlite3.OperationalError as exc:
                    if not is_code(exc, BUSY):
                        raise
                    if time.monotonic() > deadline:
                        raise TimeoutError("storage writer busy; retry") from exc
                    time.sleep(.003)
            db.execute(f"PRAGMA busy_timeout={int(self.patience * 1000)}")
            with self.cache_lock:
                self._load(db)
                self._refresh()
                try:
                    yield db
                finally:  # one transaction, so no other writer can come between looking and remembering
                    with suppress(HistoryLost, sqlite3.DatabaseError), self._damage(sqlite3.DatabaseError):
                        self._remember(db)  # files are already durable; the next recall remembers them or reports the damage

    def _mine(self):
        held = self.held_open
        return held[1] if held and held[0] == threading.get_ident() else None

    @contextmanager
    def prepare_many(self):
        """One look at the folder for all the questions that preparing a large edit asks. Nothing may be saved in it:
        the save looks again and refuses what changed meanwhile."""
        with self._write() as db:
            if self._mine() is not None:
                yield
                return
            self.held_open = threading.get_ident(), db
            self.texts = {}
            try:
                yield
            finally:
                self.held_open, self.texts = None, {}

    def _texts(self, scope):
        """{candidate: memories} of the current known values in this scope."""
        if self._mine() is not None and scope in self.texts:
            return self.texts[scope]
        index, found = self.index, defaultdict(set)
        for memory, rows in index.rows.items():
            if not any(scope in scopes_of(entry) for _, entry, _ in rows):
                continue
            tips = index.view(memory).tips
            for revision, entry, _ in rows:
                if revision in tips and scope in scopes_of(entry) and entry.get("value") is not None:
                    found[candidate(index.workspace, scope, entry["value"])].add(memory)
                    if len(scopes_of(entry)) > 1 and (key := candidates_of(index.workspace, entry).get(scope)):
                        found[key].add(memory)
        if self._mine() is not None:
            self.texts[scope] = found
        return found

    def _replace_lost_history(self):
        with closing(sqlite3.connect(self.lock, timeout=self.patience, isolation_level=None)) as held:
            held.execute("BEGIN EXCLUSIVE")
            try:
                with self._open():
                    return  # another process replaced it
            except HistoryLost:
                pass
            for path in (self.state, Path(f"{self.state}-journal")):
                if path.exists():
                    os.replace(path, self.local / f"set-aside-{uuid.uuid4().hex}-{path.name}")
            with closing(sqlite3.connect(self.state, isolation_level=None)) as db:
                self._create(db)
                db.execute("INSERT INTO meta VALUES ('history_lost', 'yes')")
            self.damaged.unlink(missing_ok=True)

    def accept_lost_history(self):
        """Owner accepts that withdrawals recorded only in the lost database are forgotten."""
        with self._write() as db:
            db.execute("DELETE FROM meta WHERE key='history_lost'")

    def _load(self, db):
        """Take in what other processes saved, as one snapshot."""
        whole = db.in_transaction
        with self._damage(Exception):
            if not whole:
                db.execute("BEGIN")
            self._take(db)
            if not whole:
                db.execute("COMMIT")

    def _take(self, db):
        meta = self._meta(db)
        file = None
        with suppress(OSError):
            file = workspace_in(content(self.folder / WORKSPACE) or b"")
        workspace = meta.get("workspace") or file
        self.mismatch = file != workspace
        if (meta["identity"], workspace) != self.identity:
            if db.execute("PRAGMA quick_check(1)").fetchone()[0] != "ok":  # damage can also hide rows without any error
                raise ValueError("damaged database")
            self.identity, self.index = (meta["identity"], workspace), Index(workspace)
            self.last, self.commits, self.new_commits, self.signature = 0, set(), set(), meta.get("signature")
            self.unsaved, self.changed = {}, set()  # ref -> bytes to remember; refs whose `here` changed
            self.present, self.odd, self.foreign, self.passing, self.abroad = set(), set(), set(), {}, False
            self.lacking = json.loads(meta.get("lacking", "{}"))  # damaged files without tags in HEAD: name -> ref
            if any(not isinstance(ref, str) for ref in self.lacking.values()):
                raise ValueError("damaged database")
        self.adopted = "workspace" in meta
        self.lost = "history_lost" in meta
        if not workspace:
            return
        for seq, name, raw, here in db.execute("SELECT seq, name, raw, here FROM records WHERE seq>? ORDER BY seq", (self.last,)):
            item = read(name, raw, workspace)  # a damaged row comes back as a damaged file of that name
            self.last = seq
            if item is FOREIGN:
                raise ValueError("damaged workspace ID")
            if isinstance(item, Item):
                self.index.add(item)
                self.unsaved.pop(item.ref, None)
                if here and item.ref in self.index.items:
                    self.index.mark(self.index.here, item.ref)
        self.commits.update(oid for oid, in db.execute("SELECT oid FROM commits"))

    def _remember(self, db):
        """Save what `_look` found, and commit. The caller holds the write lock and has just loaded."""
        # Nothing read under a wrong workspace ID may count as read once the ID is corrected.
        if not self.identity[1] or self._strange() or not (self.unsaved or self.changed or self.new_commits or not self.adopted
                                        or self.signature != self._meta(db).get("signature")):
            db.execute("COMMIT")
            return
        items, here = self.index.items, self.index.here
        rows = [(r, items[r].name, raw, r in here) for r, raw in self.unsaved.items() if r in items]
        db.executemany("INSERT OR REPLACE INTO records (ref, name, raw, here) VALUES (?, ?, ?, ?)", rows)
        db.executemany("INSERT OR REPLACE INTO records (ref, name, raw, here) SELECT ref, name, raw, 1 FROM records WHERE ref=?",
                       [(r,) for r in self.changed - self.unsaved.keys()])
        db.executemany("INSERT OR IGNORE INTO commits VALUES (?)", [(c,) for c in self.new_commits])
        facts = {"signature": self.signature, "workspace": self.identity[1], "lacking": json.dumps(self.lacking)}
        db.executemany("INSERT OR REPLACE INTO meta VALUES (?, ?)", [(k, v) for k, v in facts.items() if v is not None])
        last = db.execute("SELECT max(seq) FROM records").fetchone()[0] or 0
        db.execute("COMMIT")
        self.last, self.unsaved, self.changed, self.new_commits, self.adopted = last, {}, set(), set(), True

    # Looking at Git and the folder

    def _learn(self, item, raw, *, here=False, lasting=True):
        """Take in one file. Returns its ref, or None if it does not count."""
        if item is FOREIGN or item is None:
            return None
        if self.index.add(item) and lasting:
            self.unsaved[item.ref] = raw
        if item.ref not in self.index.items:
            return None
        if here and item.ref not in self.index.here:
            self.index.mark(self.index.here, item.ref)
            if lasting:
                self.changed.add(item.ref)
        return item.ref

    def _look(self):
        """Rule 20. Raises GitTrouble or Stopped, after taking in all it can."""
        if not self.identity[1]:
            raise Stopped("workspace_mismatch" if self.folder.is_dir() and not self._restoring() else "records_folder_unavailable")
        for _ in range(4):
            try:
                signature = self.tips.signature()
                if signature != self.signature:
                    self._read_tips(signature)
            except GitTrouble:
                self._scan()
                raise
            usable = self._scan()
            if self.tips.signature() == signature:
                break
        else:
            raise Stopped("busy")
        if not usable:
            raise Stopped("records_folder_unavailable")
        if self._strange():
            raise Stopped("workspace_mismatch")

    def _restoring(self):
        return (self.root / (DIR + ".partial")).exists()

    def _strange(self):
        """A new device whose workspace file fits none of the records it came with."""
        return not self.adopted and (self.foreign or self.abroad) and not any(not i.code for i in self.index.items.values())

    def _read_tips(self, signature):
        index, whole = self.index, True
        if signature:
            for oid, commit in self.tips.commits(self.commits).items():
                try:
                    _, strangers = self._committed(commit) if commit else ((), ())
                except GitTrouble as exc:
                    raise GitTrouble(str(exc), oid) from exc
                complete = True
                for _, plain, item, raw in strangers:
                    complete &= raw is not None or not plain
                    self.abroad |= item is FOREIGN
                    if isinstance(item, Item) and (item.tags or ID.fullmatch(item.ref)):
                        self._learn(item, None if raw is None else unify(raw) if ID.fullmatch(item.ref) else raw)
                if complete:
                    self.commits.add(oid)
                    self.new_commits.add(oid)
                whole &= complete
            head, self.lacking = self.tips.head(), {}
            names, strangers = (), ()
            with suppress(GitTrouble):  # its records were read above, or the owner went on without them
                names, strangers = self._committed(head) if head else ((), ())
            refs = {index.names.get(path.split("/")[-1]) for path in names if not in_held(path)}
            for path, _, item, _ in strangers:
                if isinstance(item, Item) and not in_held(path):
                    refs.add(item.ref)
                    if item.ref not in index.items:
                        self.lacking[path.split("/")[-1]] = item.ref
            for ref in (refs & index.items.keys()) - index.here:  # what HEAD has should be in the folder too
                index.mark(index.here, ref)
                self.changed.add(ref)
        if whole:
            self.signature = signature

    def _committed(self, commit):
        """The paths in a commit's records folder, and [(path, is an ordinary file, item, bytes)] for unfamiliar names."""
        files = self.tips.files(commit)
        strange = [f for f in files if f[0].split("/")[-1] not in self.index.names and f[0] != WORKSPACE]
        found = self.tips.contents([o for _, plain, o in strange if plain], commit)
        raws = [found[o] if plain else None for _, plain, o in strange]
        return [f[0] for f in files], [(path, plain, read(path.split("/")[-1], raw, self.index.workspace), raw)
                                       for (path, plain, _), raw in zip(strange, raws)]

    def _unmet(self):
        """Whether HEAD has a damaged file without tags that is not in the folder in any form."""
        index = self.index
        return any(name not in self.seen and name not in index.names and split_name(name)[0] not in index.items
                   and not index._declined(ref, index.active) for name, ref in self.lacking.items())

    def _scan(self):
        """Which records are in the folder now. Returns whether the folder can be used."""
        index = self.index
        try:
            top = set() if is_link(self.folder) else set(os.listdir(self.folder))
        except OSError:
            top = set()
        usable = bool(top) and (WORKSPACE in top or not self._restoring())
        odd, held, passing, foreign, flawed = set(), defaultdict(list), {}, set(), []
        self.blind, self.linked, self.seen = False, False, set()
        def note(ref, path, in_held):
            odd.add((ref, in_held))
            if in_held:
                held[ref].append(path)
        def visit(folder, names, in_held):
            names = list(names)
            for start in range(0, len(names), 512):
                visit_some(folder, names[start:start + 512], in_held)
        def visit_some(folder, names, in_held):
            raws = contents(folder, [n for n in names if not index.names.get(n) and not (n in self.foreign and NAME.fullmatch(n))])
            for name in names:
                path, ref = folder / name, index.names.get(name)
                try:
                    is_folder = stat.S_ISDIR(os.lstat(path).st_mode) and not is_junction(path)
                except FileNotFoundError:
                    continue
                except OSError:
                    is_folder, self.blind = False, True  # nobody can tell what this is
                if is_folder:
                    try:
                        names_inside = os.listdir(path)
                    except FileNotFoundError:
                        continue
                    except OSError:
                        self.blind = True
                        continue
                    visit(path, names_inside, in_held or folder == self.folder and name.lower() == HELD)
                    continue
                self.seen.add(name)
                if name in self.foreign and NAME.fullmatch(name):
                    foreign.add(name)
                    continue
                if not ref:
                    raw = raws.get(name)
                    if raw is None:  # look again: it may have been replaced, or its name was known until a moment ago
                        raw = contents(folder, [name])[name]
                    if isinstance(raw, FileNotFoundError):
                        continue  # removed since it was listed
                    item = read(name, raw, index.workspace)
                    if item is FOREIGN:
                        foreign.add(name)
                        continue
                    if item is None:
                        self.linked |= is_link(path)  # it may lead to a folder with records
                        continue
                    if not ID.fullmatch(item.ref):
                        flawed.append((name, path, in_held, item, raw))
                        continue
                    ref = self._learn(item, unify(raw), here=not in_held)
                if ref:
                    note(ref, path, in_held)
        visit(self.folder, top - index.names.keys() - {WORKSPACE}, False)
        for name, path, in_held, item, raw in flawed:  # only now is it certain which names are known, in whatever order files were read
            if name in foreign and NAME.fullmatch(name):
                continue
            ref = index.names.get(name)
            if not ref:
                ref = self._learn(item, raw, here=not in_held, lasting=bool(item.tags))
                if ref and not item.tags:
                    passing[ref] = raw
            if ref:
                note(ref, path, in_held)
        for ref in self.passing.keys() - passing.keys():  # an untagged damaged file matters only while it is there
            if ref in index.items:
                index.remove(ref)
        present = top & index.names.keys()
        loose = {ref for ref, in_held in odd if not in_held}
        for ref in {index.names[n] for n in present ^ self.present if n in index.names} | (loose ^ self.odd):
            if ref in index.items:
                active = index.items[ref].name in present or ref in loose
                index.set_active(ref, active)
                if active and ref not in index.here:
                    index.mark(index.here, ref)
                    self.changed.add(ref)
        for ref in index.held ^ held.keys():
            if ref in index.items:
                index.mark(index.held, ref, ref in held)
        self.present, self.odd, self.passing, self.held, self.foreign = present, loose, passing, held, foreign
        return usable

    # Recall

    def _refresh(self):
        """Look for new records and remember any reason to pause recall."""
        self.stopped = self.pause = None
        try:
            self._look()
        except GitTrouble as exc:
            self.unread_commit = exc.commit
            self.pause = "unread_fetch"
        except Stopped as exc:
            self.stopped = self.pause = str(exc)
        else:
            if self.blind:  # a withdrawal may be in there, of any memory
                self.pause = "unreadable_record"

    def recall(self, grants=(), *, scoped=False, topics=False, sources=None, scope_sets=False):
        """Values in the granted scopes, whether that is everything, and if not, why. Scoped values are (scope, text); with topics=True they are
        (scope, text, topic, (date last saved or "", whether that was an import)).
        With scope_sets=True the scope field is a set of granted scopes."""
        def nothing(code):
            return Answer({}, False, (Reason(code),))
        with self.cache_lock:
            try:
                with self._open(timeout=5) as db:
                    self._load(db)
                    if self.lost:
                        return self._answer(grants)
                    try:
                        self._refresh()
                        # Answer before loading again: rows newer than the scan would look missing.
                        answer = self._answer(grants, scoped=scoped, topics=topics, scope_sets=scope_sets)
                        if sources is not None:
                            sources.update((m, entries) for m, entries in self.index.sources.items() if m in answer.values)
                        return answer
                    finally:
                        with suppress(sqlite3.OperationalError):  # a busy writer or a full disk must not stop recall
                            db.execute("PRAGMA busy_timeout=0")
                            db.execute("BEGIN IMMEDIATE")
                            self._load(db)
                            self._remember(db)
            except HistoryLost:
                return nothing("history_lost")
            except (sqlite3.OperationalError, OSError):
                return nothing("busy")

    def _answer(self, grants, *, scoped=False, topics=False, scope_sets=False):
        pause = "history_lost" if self.lost else self.pause
        if pause:
            return Answer({}, False, (Reason(pause),))
        answer = self.index.answer(grants, scoped=scoped, topics=topics, scope_sets=scope_sets)
        codes = ["workspace_mismatch"] * self.mismatch + ["missing_file"] * self._unmet()
        if self.linked and Reason("unreadable_record") not in answer.reasons:
            codes.append("unreadable_record")
        return answer._replace(complete=answer.complete and not codes, reasons=(*answer.reasons, *map(Reason, codes)),
                               notices=(*answer.notices, *([Reason(FOREIGN)] if self.foreign else [])))

    # Decisions

    def make(self, *entries, by="owner", type="explicit", nonce=None, basis=(), **fields):
        """A record for `save`. To retry, save the same record again."""
        with self._write():
            self._ready()
            entries = [dict(e) for e in entries]
            for e in entries:
                for field in TAG_FIELDS:
                    if e.get(field) == []:
                        del e[field]
                if "scopes" in e:
                    if not isinstance(e["scopes"], (list, tuple, set, frozenset)) or not all(
                            isinstance(s, str) for s in e["scopes"]):
                        raise ValueError("scopes must be a collection of scope keys")
                    e["scopes"] = sorted(set(e["scopes"]))
                    if "scope" in e and scopes_of(e) != (e.pop("scope"),):
                        raise ValueError("scope and scopes disagree")
            version = LATEST_VERSION if any(
                "memory" in e and (len(scopes_of(e)) > 1 or e.keys() & set(TAG_FIELDS)
                                   or self.index.upgraded(e["memory"])) for e in entries) else VERSION
            for e in entries:
                if "memory" in e and version == LATEST_VERSION and "scope" in e:
                    e["scopes"] = [e.pop("scope")]
                elif version == VERSION and "scopes" in e and len(scopes_of(e)) == 1:
                    e["scope"], = e.pop("scopes")
            return {"version": version, "workspace": self.index.workspace, "nonce": nonce or new_id(),
                    "basis": {"by": by, "type": type, **dict(basis)}, "entries": entries, **fields}

    def _ready(self):
        if self.stopped:
            raise ValueError(f"this workspace cannot be changed now: {self.stopped}")

    @contextmanager
    def _trial(self, item):
        """The index as it would be with this record saved."""
        index, known, active = self.index, item.ref in self.index.items, item.ref in self.index.active
        flawed = [(i, [g for g in (index.active, index.here, index.held) if i.ref in g]) for i in index.flawed.values()]
        if not known:
            index.add(item)
        index.set_active(item.ref, True)
        try:
            yield index
        finally:
            index.set_active(item.ref, active)
            if not known:
                index.remove(item.ref)
                for twin, groups in flawed:  # adding an intact record drops its damaged copies
                    if index.add(twin):
                        for group in groups:
                            index.mark(group, twin.ref)

    def _item(self, record):
        self._ready()
        raw = encode(record)
        item = read("", raw, self.index.workspace)
        if item is FOREIGN:
            raise ValueError("this record belongs to another workspace")
        return item, raw

    def _check_save(self, item):
        for e in item.entries:
            if "memory" not in e:
                continue
            memory = e["memory"]
            if item.ref not in self.index.items:
                if "scope" in e and self.index.upgraded(memory):
                    raise ValueError("this memory now needs a version 5 record")
                if "scopes" in e and e["kind"] == "add" and self.index.rows.get(memory):
                    raise ValueError("a version 5 add needs a new memory ID")
            if e.keys() & set(TAG_FIELDS):
                from aikb_app.app_settings import together
                from aikb_app.m1.screening import screen_text
                # Words such as "token" are fine in a tag, and so is any tag on a text that was already kept.
                already = screen_text(e["value"]).status == "blocked"
                for typed in e.get("tags_add", ()):
                    for label in {typed, tag_key(typed)}:
                        inputs = (label,) if already else (label, *together(e["value"], label))
                        if any(screen_text(text).status == "blocked" for text in inputs):
                            raise ValueError("a tag needs screening review")
        with self._trial(item) as index:
            for e in item.entries:
                if e.get("value") is not None:
                    for view in (index.view(e["memory"]), index.view(e["memory"], index.active)):
                        if view.state != state_of(e, index.upgraded(e["memory"]), index.workspace):
                            raise ReviewRequired(e["memory"], view)
                        if e.get("tags_add") and len(view.tags) > MAX_USER_TAGS:
                            raise ValueError(f"a memory can have at most {MAX_USER_TAGS} tags")

    def check_save(self, record):
        with self._write():
            item, _ = self._item(record)
            self._check_save(item)

    def has_text(self, scope, text, *, except_memory=None):
        """Compare current known values, even when withheld, in the exact scope."""
        with self._write():
            key = candidate(self.index.workspace, scope, text)
            return bool(self._texts(scope).get(key, set()) - {except_memory})

    def memories(self):
        with self._inspect():
            return sorted(self.index.rows)

    def record(self, ref):
        """Owner-only access to a known record and its activation state."""
        with self._inspect() as db:
            item = self.index.items.get(ref)
            if not item or item.code:
                raise ValueError("Unknown change")
            raw = self._bytes(db, ref)
            return json.loads(FORM.fullmatch(unify(raw))[2]), (
                ref in self.index.active and not self.index._declined(ref, self.index.active))

    def originals(self, refs):
        """Owner-only: {ref: (record, {memory: its details})} of the known records among refs, from one look at the folder.
        Held records are left out: they wait for a review, and until then nothing in the folder counts."""
        with self._inspect() as db:
            found = {}
            for ref in refs:
                item = self.index.items.get(ref)
                if item and not item.code and ref in self.index.here and ref not in self.index.held:
                    record = json.loads(FORM.fullmatch(unify(self._bytes(db, ref)))[2])
                    found[ref] = record, {m: self._details(db, m) for m in {e["memory"] for e in record["entries"] if "memory" in e}}
            return found

    def decisions(self):
        with self._inspect():
            return sorted(ref for ref in self.index.active
                          if any(e["kind"] == "reject" for e in self.index.items[ref].entries))

    def save(self, record, step=lambda phase: None, *, guard=lambda: None):
        """Publish one record, once and whole. Raises ReviewRequired if a value in it would be withheld."""
        with self._write() as db:
            item, raw = self._item(record)
            if item.ref not in self.index.active:
                self._check_save(item)
                guard()
                self._activate(item, raw, step)
                for e in item.entries:
                    if e["kind"] == "dismiss":
                        self._clear_held(e["record"])
            return item.ref

    def save_edits(self, records, expected, guard, *, step=lambda phase: None):
        """Preflight all parts against one snapshot before publishing any of them."""
        with self._write():
            for memory, tips in expected.items():
                if any(sorted(self.index.view(memory, live).tips) != tips for live in (None, self.index.active)):
                    raise ValueError("Memory changed since preview; refresh and try again")
            parts = [self._item(record) for record in records]
            for item, _ in parts:
                self._check_save(item)
            guard()
            for item, raw in parts:
                self._activate(item, raw, step)
            return [f"{item.ref}:{i}" for item, _ in parts for i in range(len(item.entries))]

    def edit_revisions(self, revision):
        """All entries covered by an owner edit's Undo, including other files of the operation."""
        ref = revision.split(":")[0]
        with self._inspect() as db:
            item = self.index.items.get(ref)
            if item is None or item.code:
                return []
            record = json.loads(FORM.fullmatch(unify(self._bytes(db, ref)))[2])
            reason = record["basis"].get("reason")
            if reason not in ("edit tags", "edit scopes"):
                return []
            parts = [item]
            if item.operation:
                parts = [i for i in self.index.items.values() if i.operation and
                         i.operation["id"] == item.operation["id"]]
                if {i.operation.get("part") for i in parts} != set(range(1, item.operation["of"] + 1)):
                    raise ValueError("This edit has not fully arrived.")
            if any(not self.index._here(i.ref, self.index.active) for i in parts):
                raise ValueError("This edit has not fully arrived.")
            return [(f"{i.ref}:{n}", e, reason) for i in sorted(parts, key=lambda p: p.ref)
                    for n, e in enumerate(i.entries)]

    def reverse_tags(self, memory, revision):
        """Reverse this revision's tag operations, leaving later changes to those keys in place."""
        with self._inspect():
            index = self.index
            rows = {r: e for r, e, i in index.rows[memory] if index._here(i.ref, index.active)}
            target = rows[revision]
            ancestors, pending = set(), list(target.get("parents", ()))
            while pending:
                parent = pending.pop()
                if parent not in ancestors and parent in rows:
                    ancestors.add(parent)
                    pending.extend(rows[parent].get("parents", ()))
            before = index.view(memory, {r.split(":")[0] for r in ancestors}).tags
            before = {tag_key(label): label for label in before}
            current = {tag_key(label): label for label in index.view(memory, index.active).tags}
            others = {tag_key(label) for r, e in rows.items() if r != revision and r not in ancestors
                      for field in TAG_FIELDS for label in e.get(field, ())}
            return {
                "tags_add": [before[k] for label in target.get("tags_remove", ())
                             if (k := tag_key(label)) in before and k not in current and k not in others],
                "tags_remove": [label for label in target.get("tags_add", ())
                                if (k := tag_key(label)) not in before and k in current and k not in others],
            }

    def _activate(self, item, raw, step=lambda phase: None):
        self._place(item.name, raw, step)
        self._learn(item, raw, here=True)
        self.index.set_active(item.ref, True)
        self.present.add(item.name)
        self._clear_held(item.ref)

    def _clear_held(self, ref):
        for path in self.held.pop(ref, ()):
            path.unlink(missing_ok=True)
        if ref in self.index.items:
            self.index.mark(self.index.held, ref, False)

    def _place(self, name, raw, step=lambda phase: None):
        """Durably publish a record file. The name fixes the content, so replacing is safe."""
        if is_link(self.folder) or is_link(self.outbox):
            raise ValueError("the records folder is a link")
        for folder in (self.local, self.outbox):
            for stale in folder.glob(self.draft + "*"):
                stale.unlink(missing_ok=True)
        for folder in (self.local, self.outbox):
            if folder == self.outbox:
                folder.mkdir(exist_ok=True)
                self._hide_outbox()
            fd, draft = tempfile.mkstemp(dir=folder, prefix=self.draft)
            os.close(fd)
            try:
                step("created")
                write_file(draft, raw)
                step("flushed")
                os.replace(draft, self.folder / name)
                step("placed")
                break
            except OSError as exc:
                if exc.errno != errno.EXDEV or folder == self.outbox:
                    raise
            finally:
                Path(draft).unlink(missing_ok=True)
        sync_dir(self.folder)

    def _hide_outbox(self):
        """Make Git ignore the outbox, before the first draft is in it. The rule is there whole or not at all."""
        rule, new = self.outbox / ".gitignore", self.outbox / f".gitignore.{self.draft}new"
        if is_link(rule):
            raise ValueError(".aikb-draft/.gitignore is a link")
        new.unlink(missing_ok=True)  # left by a killed save, or a link
        if not rule.exists() or content(rule) != b"*\n":
            write_file(new, b"*\n")
            os.replace(new, rule)
            sync_dir(self.outbox)

    def affected(self, record, *, topics=False, scopes=False):
        """{memory: (before, after)} for the owner to see before saving a rejection, undo or dismissal.
        Each is a value (or topic with topics=True), None, or "held"."""
        with self._write():
            item, _ = self._item(record)
            with self._trial(item) as index:
                memories = set(index.dirty)
                after = {m: index.view(m).state for m in memories}
            before = {m: self.index.view(m).state for m in memories}
            if scopes:
                return {m: (before[m][0] if isinstance(before[m], tuple) else (),
                            after[m][0] if isinstance(after[m], tuple) else ())
                        for m in memories if before[m] != after[m]}
            show = lambda state: state if isinstance(state, str) or state is None else state[4] if topics else state[1]
            return {m: (show(before[m]), show(after[m])) for m in memories if before[m] != after[m]}

    def outstanding(self, memory, value, scope, candidate=None):
        """What the owner must have seen to settle a memory with this value: the parents and candidate of a resolve."""
        if isinstance(candidate, str) and not ID.fullmatch(candidate) or candidate is not None and value is None:
            raise ValueError("a candidate needs a value and a valid ID")
        if not isinstance(scope, str):
            scope = sorted(set(scope))
        with self._write():
            parents, chosen = self.index.outstanding(memory, value, scope, candidate_id=candidate)
            keys = (scope,) if isinstance(scope, str) else tuple(scope)
            fields = candidate_fields(keys, chosen if isinstance(chosen, dict) else
                                      {keys[0]: chosen} if chosen else {})
            scopes = {"scope": scope} if isinstance(scope, str) else {"scopes": scope}
            while parents:
                entry = {"kind": "resolve", "memory": memory, **scopes, "value": value, "parents": parents,
                         **fields}
                trial = entry
                if "scope" in entry and self.index.upgraded(memory):
                    trial = {k: v for k, v in entry.items() if k != "scope"}
                    trial["scopes"] = [scope]
                with self._trial(Item("trial", entries=[trial])) as index:
                    more, _ = index.outstanding(memory, value, scope, parents, candidate_id=chosen)
                if set(more) <= {*parents, "trial:0"}:
                    return entry
                parents = sorted({*more} - {"trial:0"})
            raise ValueError("nothing to settle; save an ordinary add")

    def tip(self, memory):
        """Parents of an ordinary replace or delete."""
        with self._write():
            return sorted(self.index.view(memory).tips)

    # Owner-only inspection. Callers apply assistant grants through recall().

    @contextmanager
    def _inspect(self, *, lost=False):
        """Read a snapshot without waiting for the storage writer."""
        if not lost and (db := self._mine()) is not None:
            yield db
            return
        with self.cache_lock:
            if lost:
                with closing(sqlite3.connect(":memory:", isolation_level=None)) as db:
                    self._create(db)
                    db.execute("INSERT INTO meta VALUES ('history_lost', 'yes')")
                    self._load(db)
                    self._refresh()
                    try:
                        yield db
                    finally:
                        self.identity = None
                return
            with self._open(timeout=5) as db:
                db.execute("BEGIN")
                self._load(db)
                self._refresh()
                try:
                    yield db
                finally:
                    # Remember newly seen withdrawals when possible, as recall does.
                    db.execute("COMMIT")
                    with suppress(sqlite3.OperationalError):
                        db.execute("PRAGMA busy_timeout=0")
                        db.execute("BEGIN IMMEDIATE")
                        self._load(db)
                        self._remember(db)

    def scopes(self, *, readonly=False):
        """Every scope named by a known memory revision, including withdrawn and unmerged ones."""
        with (self._inspect() if readonly else self._write()):
            return sorted({s for rows in self.index.rows.values() for _, e, _ in rows for s in scopes_of(e)})

    def contains_rejected(self, text, scope, max_words=40):
        """Owner-only warning for text containing a known, undismissed rejection in this scope."""
        with self._write():
            index = self.index
            rejected = {key for (kind, key), rows in index.deciding.items() if kind == "candidate"
                        and any(index._here(i.ref, None) or index._here(i.ref, index.active)
                                for _, _, i in rows)}
            return _names_rejected(text, index.workspace, scope, frozenset(rejected), max_words)

    def rejection_refs(self, text, scope, original):
        with self._write():
            index = self.index
            rows = {key: [revision for revision, _, item in changes if index._here(item.ref, None)]
                    for (kind, key), changes in index.deciding.items() if kind == "candidate"}
            found = {original} & rows.keys()
            contains_rejected(text, index.workspace, scope, {key for key, refs in rows.items() if refs},
                              max_words=1000, matches_found=found)
            return sorted(ref for key in found for ref in rows[key])

    def carrying(self, candidates):
        """Memories that carry one of these candidates in any version, so rejecting it would hide them."""
        with self._inspect():
            return {memory for memory, rows in self.index.rows.items()
                    if any(candidates.intersection(candidates_of(self.index.workspace, e).values())
                           for _, e, _ in rows)}

    def owner_snapshot(self, *, source_evidence=False):
        """Current owner summaries and rejection decisions from one read."""
        with self._inspect():
            index = self.index
            scopes = sorted({s for rows in index.rows.values() for _, e, _ in rows for s in scopes_of(e)})
            answer = self._answer(scopes)
            reasons = defaultdict(list)
            for reason in answer.reasons:
                reasons[reason.memory].append(reason.code)
            items, candidates = [], {}
            for memory, rows in index.rows.items():
                if not rows:  # a save interrupted before publication can leave an empty trial entry
                    continue
                known = index.view(memory)
                active = index.view(memory, index.active)
                latest = max(rows, key=lambda row: (row[0] in known.tips,
                            row[2].created_at or "", row[0]))
                _, entry, item = latest
                text = answer.values.get(memory)
                deleted = known.state is None and active.state is None and bool(known.tips)
                # A deletion's parent is the most recent text, even when edits
                # and deletion share a timestamp.
                parents = set(entry.get("parents", ()))
                last_text = max((row for row in rows if row[1].get("value") is not None),
                                key=lambda row: (row[0] in parents, row[0] in known.tips,
                                                 row[2].created_at or "", row[0]),
                                default=latest)[1].get("value")
                if not deleted:  # a disputed or withheld memory shows every version that is open
                    last_text = " / ".join(dict.fromkeys(
                        e["value"] for key, e, _ in rows if key in known.tips and e.get("value") is not None)) or last_text
                summary = dict(memory=memory, value=text, topic=entry.get("topic", "") if text is not None else "", text=text if text is not None else last_text,
                               scope=scopes_of(entry)[0],
                               date=max((index.items[tip.split(":")[0]].created_at or ""
                                         for tip in known.tips), default=item.created_at or "") or None,
                               tips=sorted(known.tips),
                               deleted=deleted, reasons=reasons[memory] + reasons[None])
                if index.upgraded(memory):
                    summary.update(scopes=sorted(known.scopes), tags=list(active.tags[:MAX_USER_TAGS]))
                if text is not None and memory in index.sources:
                    sourced = max((row for row in rows if row[0] in known.tips and row[1].get("source")),
                                  key=lambda row: (row[2].created_at or "", row[0]), default=None)
                    if sourced:
                        summary["source"] = sourced[1]["source"]
                        if source_evidence:
                            summary["source_evidence"] = sourced[1].get("evidence", "")
                items.append(summary)
                for _, e, _ in rows:
                    for key in candidates_of(index.workspace, e).values():
                        previous = candidates.get(key)
                        if previous is None or (summary["date"] or "", memory) > (
                                previous["date"] or "", previous["memory"]):
                            candidates[key] = summary
            rejections = []
            for ref in index.active:
                item = index.items[ref]
                if index._declined(ref, index.active):
                    continue
                rejects = [(n, e) for n, e in enumerate(item.entries) if e["kind"] == "reject"]
                if rejects:  # one decision, whatever number of forms of the statement it names
                    match = next((candidates[e["candidate"]] for _, e in rejects if e["candidate"] in candidates), {})
                    rejections.append(dict(revision=f"{ref}:{rejects[0][0]}", date=item.created_at,
                                           text=match.get("text"), scope=match.get("scope")))
            return items, rejections, scopes

    def undo_details(self, revision):
        """Read the undo target and all directly related histories together."""
        ref, _, number = revision.partition(":")
        with self._inspect() as db:
            item = self.index.items.get(ref)
            if not item or item.code:
                raise ValueError("Unknown change")
            record = json.loads(FORM.fullmatch(unify(self._bytes(db, ref)))[2])
            entry = record["entries"][int(number)]
            active = self.index._here(ref, self.index.active)
            if entry["kind"] == "reject":
                keys = {e["candidate"] for e in record["entries"] if e["kind"] == "reject"}
                ids = [mid for mid, rows in self.index.rows.items()
                       if any(keys.intersection(candidates_of(self.index.workspace, e).values())
                              for _, e, _ in rows)]
            elif entry["kind"] == "add" and item.operation:
                ids = [mid for mid, rows in self.index.rows.items()
                       if any(i.operation and i.operation["id"] == item.operation["id"] for _, _, i in rows)]
            else:
                ids = [entry["memory"]] if "memory" in entry else []
            return record, active, self._details_many(db, ids)

    def details_many(self, ids):
        with self._inspect() as db:
            return self._details_many(db, ids)

    def _details_many(self, db, ids):
        # The undo planner needs history and tips, not recall diagnostics.
        records = {}
        return {mid: self._details(db, mid, diagnostics=False, records=records) for mid in ids}

    def details(self, memory, *, readonly=False):
        """Owner's history, both sets of tips, and undo targets (revision IDs or an import operation).

        History includes inactive and dismissed revisions. Parent links, rather than dates,
        determine ancestry. Undo targets still need review against the latest tips.
        """
        try:
            with (self._inspect() if readonly else self._write()) as db:
                return self._details(db, memory)
        except HistoryLost:
            if not readonly:
                raise
            with self._inspect(lost=True) as db:
                return self._details(db, memory)

    def _details(self, db, memory, *, diagnostics=True, records=None):
        index = self.index
        rows = index.rows.get(memory, ())
        if not rows:
            return None
        known, active = index.view(memory), index.view(memory, index.active)
        revisions = {key: e for key, e, _ in rows}
        if records is None:
            records = {}
        def describe(key, entry, item, undo):
            if item.ref not in records:
                raw = self._bytes(db, item.ref)
                record = json.loads(FORM.fullmatch(unify(raw))[2])
                del record["entries"]
                records[item.ref] = record
            entry = deepcopy(entry)
            if "scopes" in entry and len(entry["scopes"]) == 1:
                entry["scope"], = entry.pop("scopes")
            return {"revision": key, "entry": entry, "record": records[item.ref],
                    "active": item.ref in index.active, "dismissed": index._declined(item.ref, index.active),
                    "undo": undo}

        history = []
        for key, entry, item in sorted(rows):
            undo = {"restore": sorted(p for p in entry.get("parents", ()) if p in revisions)}
            if entry["kind"] == "add":
                undo = {"retract": item.operation["id"]} if item.operation else {"delete": True}
            elif entry["kind"] == "resolve" and not undo["restore"]:
                undo = {"delete": True}
            history.append(describe(key, entry, item, undo))
        related = {("candidate", key) for _, e, _ in rows for key in candidates_of(index.workspace, e).values()}
        related |= {("operation", i.operation["id"]) for _, e, i in rows if i.operation and e["kind"] == "add"}
        related |= {("record", i.ref) for _, _, i in rows}
        related |= {("record", p.split(":")[0]) for _, e, _ in rows for p in e.get("parents", ())}
        decisions = {row[0]: row for k in related for row in index.deciding.get(k, ())}
        targets = ({i.ref for _, _, i in rows} | {i.ref for _, _, i in decisions.values()}
                   | known.affected_damage | active.affected_damage)
        for target in targets:
            for ref in index.dismissed.get(target, ()):
                item = index.items[ref]
                for n, e in enumerate(item.entries):
                    if e["record"] == target:
                        key = f"{ref}:{n}"
                        decisions[key] = (key, e, item)
        history.extend(describe(key, e, i, {"dismiss": i.ref} if e["kind"] == "reject" else {})
                       for key, e, i in sorted(decisions.values()))
        index.settle()
        value = next((index.values[s][memory][0] for s in known.scopes if memory in index.values.get(s, {})), None)
        result = dict(memory=memory, value=value, tags=list(active.tags),
                      history=history, tips=sorted(known.tips), active_tips=sorted(active.tips))
        if not diagnostics:
            return result
        scopes = {s for _, e, _ in rows for s in scopes_of(e)}
        answer = self._answer(scopes)
        return dict(result, value=answer.values.get(memory), scopes=sorted(known.scopes),
                    topic=known.state[4] if answer.values.get(memory) is not None else "",
                    reasons=[r.code for r in answer.reasons if r.memory == memory or r.memory is None],
                    notices=[r.code for r in answer.notices if r.memory == memory])

    def undo_entry(self, operation):
        """The retract that undoes an import (rule 25)."""
        with self._write():
            records = sorted(r for r, i in self.index.items.items() if i.operation and i.operation["id"] == operation
                             and any(e["kind"] == "add" for e in i.entries))
            if not records:
                raise ValueError("no import under this operation is known here")
            return {"kind": "retract", "operation": operation, "records": records}

    def accept(self, *refs):
        """Owner puts held or missing records into effect."""
        with self._write() as db:
            for ref in refs:
                item, raw = self.index.items[ref], self._bytes(db, ref)
                if raw is None or not ID.fullmatch(ref):
                    raise ValueError("the content of this record is not available")
                self._activate(item, raw)

    def _bytes(self, db, ref):
        row = db.execute("SELECT raw FROM records WHERE ref=?", (ref,)).fetchone()
        return self.unsaved.get(ref) or (row and row[0])

    def skip_commit(self, oid):
        """Owner goes on without a commit that Git can no longer read."""
        with self._write():
            self.commits.add(oid)
            self.new_commits.add(oid)

    def adopt_workspace(self):
        """Owner confirms that this folder is the workspace local state knows."""
        with self._write():
            self._ready()
            self._place(WORKSPACE, workspace_file(self.index.workspace))

    def repair(self, only=None):
        """Rewrite records that were here and are now missing or cut off in the folder. A file that holds something
        else may be somebody's edit, so it is rewritten only if `only` names it. Returns the refs of what was written."""
        with self._write() as db:
            fixed = []
            if self.stopped == "records_folder_unavailable" and self.adopted and not is_link(self.folder):
                self.folder.mkdir(exist_ok=True)
                self._place(WORKSPACE, workspace_file(self.index.workspace))
                self._look()
            elif self.stopped:
                self._ready()
            for ref in sorted(self.index.here if only is None else self.index.here & set(only)):
                item, raw = self.index.items[ref], self._bytes(db, ref)
                if item.code or ref in self.index.held or only is None and self.index._declined(ref, self.index.active):
                    continue  # putting back a held record would let it in without a review
                if ref in self.index.active and item.name not in self.present:
                    continue  # there under another name
                try:
                    there = unify(content(self.folder / item.name) or b"")
                    good = there == raw or only is None and not raw.startswith(there)
                except FileNotFoundError:
                    good = False
                if not good:
                    self._activate(item, raw)
                    fixed.append(ref)
            return fixed

    # Backup

    def backup(self, destination):
        """Write what export() gives into an empty folder. Returns the manifest."""
        destination = Path(destination)
        if any(destination.iterdir()):
            raise ValueError("backup requires an empty directory")
        manifest, files = self.export()
        (destination / DIR / HELD).mkdir(parents=True)
        write_files({destination / path: raw for path, raw in files.items() if path != "manifest.json"})
        write_file(destination / "manifest.json", files["manifest.json"])
        sync_dir(destination)
        return manifest

    def export(self):
        """Everything this device knows (rule 28): the manifest, and all files of a backup as {path: bytes}."""
        with self._open() as db, self.cache_lock:
            db.execute("BEGIN")
            self._load(db)
            if self.lost:
                raise HistoryLost
            try:
                self._look()
            except (GitTrouble, Stopped) as exc:
                raise ValueError("this device may hold withdrawals it has not read") from exc
            if self.blind:
                raise ValueError("a folder inside the records folder cannot be read")
            index, files, records = self.index, {}, []
            saved = dict(db.execute("SELECT ref, raw FROM records"))
            db.execute("COMMIT")
            saved.update(self.unsaved)
            for ref, item in sorted(index.items.items()):
                raw = saved.get(ref)
                active = ref in index.active
                if ID.fullmatch(ref) and (raw is None or read(item.name, raw, index.workspace).ref != ref):
                    raise ValueError("local state is damaged; repair it first")
                if ref in self.passing:
                    raw = self.passing[ref]
                state = "damaged" if DAMAGE.fullmatch(ref) else "active" if active else "held"
                row = {"id": ref, "tags": list(item.tags), "state": state}
                if raw is not None:
                    folder = "" if active else HELD + "/"
                    path = folder + item.name
                    if f"{DIR}/{path}" in files:
                        path = folder + file_name(ref, item.tags)
                    files[f"{DIR}/{path}"] = raw
                    row.update(path=path, sha256=hashlib.sha256(raw).hexdigest())
                records.append(row)
            manifest = {"version": VERSION, "workspace": index.workspace, "records": records}
        files[f"{DIR}/{WORKSPACE}"] = workspace_file(manifest["workspace"])
        files["manifest.json"] = (json.dumps(manifest, sort_keys=True, indent=1) + "\n").encode()
        return manifest, files


class BackupDiffers(ValueError):
    """Some files are missing or altered. `ids` names them; pass accept_damage=True to go on without them."""
    def __init__(self, ids):
        super().__init__(f"{len(ids)} files in this backup are missing or altered")
        self.ids = ids


def restore(source, destination, accept_damage=False):
    """Restore a backup, a folder or what export() gives, into a folder without records (rules 29 and 30).
    One at a time per destination.
    Returns the names of files the manifest does not list; they are left out."""
    given = source if isinstance(source, dict) else None
    source, target = None if given is not None else Path(source) / DIR, Path(destination) / DIR
    try:
        manifest = json.loads((source.parent / "manifest.json").read_bytes() if given is None else given["manifest.json"])
        workspace, rows = manifest["workspace"], manifest["records"]
        if manifest["version"] != VERSION or not ID.fullmatch(workspace):
            raise ValueError("unsupported backup version")
        for row in rows:
            if not isinstance(row.get("path", ""), str) or not isinstance(row.get("sha256", ""), str):
                raise ValueError("backup manifest is damaged")
            name = NAME.fullmatch(file_name(row["id"], row["tags"]))
            if not name or row["state"] not in ("active", "held", "damaged"):
                raise ValueError("backup manifest is damaged")
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("backup manifest is damaged") from exc
    files, listed, bad = {WORKSPACE: workspace_file(workspace)}, {WORKSPACE}, []
    linked = {"": given is None and is_link(source), HELD: given is None and (is_link(source) or is_link(source / HELD))}
    for row in rows:
        raw, path, active = None, row.get("path"), False
        if path is not None:
            listed.add(path)
            folder, _, base = path.rpartition("/")
            if folder not in linked or not NAME.fullmatch(base) or path == "/" + base:
                raise ValueError("backup manifest is damaged")
            with suppress(OSError):
                if not linked[folder]:
                    raw = content(source / path) if given is None else given.get(f"{DIR}/{path}")
            item = read(base, raw, workspace) if raw is not None else None
            if (raw is None or hashlib.sha256(raw).hexdigest() != row.get("sha256") or not isinstance(item, Item)
                    or item.ref != row["id"]):
                bad.append(row["id"])
                raw = None
            else:
                active, name = not folder, base if row["state"] == "damaged" else item.name
        if raw is None:  # an empty file of that name keeps its tags in force
            raw, name = b"", file_name(row["id"], row["tags"])
        files[name if active else f"{HELD}/{name}"] = raw
    if bad and not accept_damage:
        raise BackupDiffers(bad)
    if given is None:
        found = [(Path(folder).relative_to(source) / n).as_posix() for folder, _, names in os.walk(source) for n in names]
    else:
        found = [path.removeprefix(DIR + "/") for path in given if path.startswith(DIR + "/")]
    extra = sorted(set(found) - listed)
    publish(target.parent, files)
    return extra
