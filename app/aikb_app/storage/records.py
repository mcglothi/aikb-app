"""AIKB records and replay, without I/O. FORMAT-5.md extends the rules in FORMAT-4.md."""
from base64 import b32decode, b32encode
from collections import defaultdict, namedtuple
from datetime import date
from functools import lru_cache
import hashlib
import json
import re
import secrets
import unicodedata

VERSION, LATEST_VERSION = 4, 5  # singleton writes and workspace marker still use 4
DIR, HELD, EXT = "_records", "held", ".aikb-record"
LIMIT = 1 << 20  # bytes in a record, with LF line endings
MAX_ENTRIES, MAX_TAGS = 100, 8
MAX_USER_TAGS = 50
TAG_FIELDS = ("tags_add", "tags_remove")

B = "[a-z2-7]"
ID, DAMAGE, REVISION = (re.compile(p) for p in (B + "{26}", f"x-{B}{{26}}", B + "{26}:(0|[1-9][0-9]{0,2})"))
NAME = re.compile(rf"((?:x-)?{B}{{26}})((?:\.{B}{{10}}(?:-{B}{{10}}){{0,{MAX_TAGS - 1}}})?)\.aikb-record")
FORM = re.compile(rb"# AIKB record ([a-z2-7]{26})\n\n```json\n([^\n]*)\n```\n")
SCOPE = re.compile("[a-z0-9][a-z0-9/_-]{0,63}")
DATE = re.compile("[0-9]{4}-[0-9]{2}-[0-9]{2}(T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9]Z)?")
BLANK = "\t\n\v\f\r \x85\xa0\u1680\u2028\u2029\u202f\u205f\u3000" + "".join(map(chr, range(0x2000, 0x200B)))
BLANKS = re.compile(f"[{BLANK}]+")
LINE_BREAK = re.compile("[\n\v\f\r\x1c-\x1e\x85\u2028\u2029]")
ASCII_LOWER = {c: c + 32 for c in range(ord("A"), ord("Z") + 1)}


def b32(raw, length):
    return b32encode(hashlib.sha256(raw).digest())[:length].decode().lower()


def new_id():
    return b32encode(secrets.token_bytes(17)).decode()[:26].lower()


def tag(kind, workspace, key):
    return b32(f"aikb-tag:{kind}:{workspace}:{key}".encode(), 10)


def _candidate_layout(text):
    return BLANKS.sub(" ", unicodedata.normalize("NFC", text)).strip(" ")


def _candidate_prefix(workspace, scope):
    return f"aikb-candidate:{workspace}:{scope}:".encode()


def candidate(workspace, scope, text):
    """What a rejection names: a statement, wherever and in whatever layout it is suggested."""
    return b32(_candidate_prefix(workspace, scope) + _candidate_layout(text).translate(ASCII_LOWER).encode(), 26)


def contains_rejected(text, workspace, scope, rejected, max_words=40, matches_found=None):
    """Check the whole text and embedded runs of up to 40 words against rejection hashes.

    Languages written without spaces remain limited to runs bounded by punctuation.
    """
    if not rejected:
        return False
    whole = candidate(workspace, scope, text)
    if whole in rejected:
        if matches_found is None:
            return True
        matches_found.add(whole)
    words = _candidate_layout(text).split(" ")
    prefix = _candidate_prefix(workspace, scope)
    # Reject almost every window with five digest bytes; confirm matches using
    # candidate() itself. This avoids base32 encoding millions of non-matches.
    prefixes = {b32decode(key[:8].upper()) for key in rejected}

    def word_character(c):
        return c.isalnum() or unicodedata.category(c).startswith("M")

    def edges(word):
        """Where a statement may begin and end in this word: with all its punctuation, or with up to
        three marks next to the word itself. More would let hostile text take minutes."""
        if word.isalnum():
            return (0,), (len(word),)
        start = next((i for i, c in enumerate(word) if word_character(c)), None)
        if start is None:  # punctuation alone is not a word to trim
            return (0,), (len(word),)
        end = next(i for i in range(len(word), 0, -1) if word_character(word[i - 1]))
        left = {0, *range(max(0, start - 3), start + 1)}
        right = {len(word), *range(end, min(len(word), end + 3) + 1)}
        # Also try a bounded number of interior punctuation marks on either side.
        # Hyphens, apostrophes and connector punctuation can join parts of a word.
        def separates(c):
            return c not in "-‐‑'’‘＇" and unicodedata.category(c) in ("Pd", "Ps", "Pe", "Pi", "Pf", "Po")
        for positions, edges_, offset in ((range(start + 1, end - 1), left, 1),
                                          (range(end - 2, start, -1), right, 0)):
            count = 0
            for i in positions:
                if separates(word[i]):
                    edges_.add(i + offset)
                    count += 1
                    if count == 4:
                        break
        return sorted(left), sorted(right)

    bounds = [edges(w) for w in words]

    @lru_cache(maxsize=8192)
    def matches(value):
        folded = value.lower() if value.isascii() else value.translate(ASCII_LOWER)
        return (hashlib.sha256(prefix + folded.encode()).digest()[:5] in prefixes
                and candidate(workspace, scope, value) in rejected)

    for start, first in enumerate(words):
        for end in range(start, min(len(words), start + max_words)):
            last = words[end]
            for left in bounds[start][0]:
                for right in bounds[end][1]:
                    if start == end:
                        value = first[left:right]
                    else:
                        value = " ".join([first[left:], *words[start + 1:end], last[:right]])
                    if value and matches(value):
                        if matches_found is None:
                            return True
                        matches_found.add(candidate(workspace, scope, value))
                        if rejected <= matches_found:
                            return True
    return bool(matches_found)


# Validation

def _match(pattern):
    return lambda v: isinstance(v, str) and pattern.fullmatch(v)


def _text(v):
    return isinstance(v, str)


def _value(v):
    return _text(v) and v.strip(BLANK) != ""


def valid_topic(value):
    return (isinstance(value, str) and 1 <= len(value) <= 60
            and 1 <= len(value.split()) <= 6
            and all(not unicodedata.category(c).startswith("C")
                    and (not c.isspace() or c == " ") for c in value))


TOPIC_ERROR = "Enter a topic of one to six words, up to 60 characters."


def topic_fields(topic):
    """An empty label clears it; absent labels occupy no bytes in a record."""
    if topic is None or topic == "":
        return {}
    if not valid_topic(topic):
        raise ValueError(TOPIC_ERROR)
    return {"topic": topic}


def tag_key(value):
    return unicodedata.normalize("NFC", _candidate_layout(value).casefold())


def _user_tags(values):
    return (isinstance(values, list) and 1 <= len(values) <= MAX_USER_TAGS
            and all(isinstance(v, str) and 1 <= len(v) <= 40 and tag_key(v) and not LINE_BREAK.search(v)
                    for v in values)
            and len(set(map(tag_key, values))) == len(values))


def scopes_of(entry):
    return tuple(entry["scopes"]) if "scopes" in entry else (entry["scope"],) if "scope" in entry else ()


def candidates_of(workspace, entry):
    """Original candidate keys by scope, including the implicit keys of early v5 entries."""
    scopes = scopes_of(entry)
    if not scopes or entry.get("value") is None:
        return {}
    if "candidates" in entry:
        return entry["candidates"]
    keys = {s: candidate(workspace, s, entry["value"]) for s in scopes} if len(scopes) > 1 else {}
    if "candidate" in entry:
        keys[scopes[0]] = entry["candidate"]
    return keys


def candidate_fields(scopes, keys):
    if len(scopes) > 1:
        return {"candidates": keys}
    return {"candidate": keys[scopes[0]]} if scopes and scopes[0] in keys else {}


def _list(of, least=1):
    return lambda v: isinstance(v, list) and len(v) >= least and all(map(of, v)) and len(set(v)) == len(v)


def _object(required, optional=()):
    optional = dict(optional)
    def test(v):
        return (isinstance(v, dict) and required.keys() <= v.keys() <= required.keys() | optional.keys()
                and all((required.get(k) or optional[k])(x) for k, x in v.items()))
    return test


def _date(v):
    try:
        return isinstance(v, str) and DATE.fullmatch(v) and date.fromisoformat(v[:10])
    except ValueError:  # no such day
        return False


def _count(v):
    return type(v) is int and v >= 1


_id = _match(ID)
_about = {"memory": _id, "scope": _match(SCOPE)}
_parents = {"parents": _list(_match(REVISION))}
_detail = {"topic": valid_topic, "candidate": _id, "evidence": _text, "valid_from": _date, "valid_to": _date, "observed_at": _date,
           "source": _object({}, {"note": _text, "section": _text, "revision": _text})}
def _entry(required, optional=()):
    return _object({"kind": _text, **required}, optional)


_scope_list = _list(_match(SCOPE))


def _kinds(about, detail):
    return {
        "add": _entry({**about, "value": _value}, detail),
        "replace": _entry({**about, **_parents, "value": _value}, detail),
        "delete": _entry({**about, **_parents}),
        "resolve": _entry({**about, "value": lambda v: v is None or _value(v), "parents": _list(
            lambda v: _text(v) and any(p.fullmatch(v) for p in (REVISION, DAMAGE, ID)))}, detail),
        "reject": _entry({"candidate": _id}),
        "retract": _entry({"operation": _id, "records": _list(_id)}),
        "dismiss": _entry({"record": lambda v: _text(v) and (ID.fullmatch(v) or DAMAGE.fullmatch(v))}),
    }


KINDS = {
    VERSION: _kinds(_about, _detail),
    LATEST_VERSION: _kinds({"memory": _id, "scopes": lambda v: _scope_list(v) and v == sorted(v)},
                          {**_detail, "candidates": lambda v: isinstance(v, dict) and all(map(_id, v.values())),
                           **dict.fromkeys(TAG_FIELDS, _user_tags)}),
}
RECORD = _object(
    {"version": lambda v: type(v) is int and v in KINDS, "workspace": _id, "nonce": _id,
     "entries": lambda v: isinstance(v, list) and 1 <= len(v) <= MAX_ENTRIES,
     "basis": _object({"type": lambda v: v in ("explicit", "policy"), "by": _text}, {"policy": _text, "reason": _text})},
    {"created_at": _date, "imported_from": _text, "extracted_by": _text,
     "operation": _object({"id": _id}, {"part": _count, "of": _count})})


def check(record):
    """Raise ValueError unless this is a valid record, seen as one combined action."""
    if not RECORD(record):
        raise ValueError("a field is unknown, missing or malformed")
    entries = record["entries"]
    validators = KINDS[record["version"]]
    for e in entries:
        if not (isinstance(e, dict) and isinstance(e.get("kind"), str) and e["kind"] in validators and validators[e["kind"]](e)):
            raise ValueError("an entry is malformed")
        if e.get("value", "") is None and e.keys() & (_detail.keys() | set(TAG_FIELDS)):
            raise ValueError("a resolve to nothing has no details")
        if "candidates" in e and (e.get("value") is None or "candidate" in e
                                  or len(scopes_of(e)) < 2 or e["candidates"].keys() != set(scopes_of(e))):
            raise ValueError("a candidate is needed for each scope")
        if set(map(tag_key, e.get("tags_add", ()))) & set(map(tag_key, e.get("tags_remove", ()))):
            raise ValueError("a tag is both added and removed")
        if e["kind"] == "add" and "tags_remove" in e:
            raise ValueError("a new memory has no tags to remove")
    kinds = {e["kind"] for e in entries}
    if "dismiss" in kinds and len(kinds) > 1:
        raise ValueError("a dismissal stands alone")
    if kinds & {"resolve", "retract", "dismiss"} and record["basis"]["type"] != "explicit":
        raise ValueError("this decision needs explicit approval")
    memories = [e["memory"] for e in entries if "memory" in e]
    if len(set(memories)) < len(memories):
        raise ValueError("two entries concern one memory")
    if ({e["candidate"] for e in entries if e["kind"] == "reject"}
            & {key for e in entries for key in candidates_of(record["workspace"], e).values()}):
        raise ValueError("a suggestion is both used and rejected")
    if record["basis"]["type"] == "policy" and any(
            e["kind"] == "add" and (len(scopes_of(e)) != 1
                or e.get("candidate") != candidate(record["workspace"], scopes_of(e)[0], e["value"])) for e in entries):
        raise ValueError("a policy add needs the candidate of its own text")
    if len(tags_of(record)) > MAX_TAGS:
        raise ValueError(f"a record can change at most {MAX_TAGS} memories; split it under one operation")


TAGGED = {"replace": ("memory", "memory"), "delete": ("memory", "memory"), "resolve": ("memory", "memory"),
          "reject": ("candidate", "candidate"), "retract": ("operation", "operation"), "dismiss": ("record", "record")}


def tags_of(record):
    return sorted({tag(kind, record["workspace"], e[key]) for e in record["entries"] if e["kind"] != "add"
                   for kind, key in [TAGGED[e["kind"]]]})


# Files

def encode(record):
    check(record)
    line = json.dumps(record, ensure_ascii=False, sort_keys=True).encode()  # raises on an unpaired surrogate
    _check_text(record, line)
    raw = b"# AIKB record " + b32(line, 26).encode() + b"\n\n```json\n" + line + b"\n```\n"
    if len(raw) > LIMIT:
        raise ValueError("record too large; split it under one operation")
    return raw


def _check_text(record, line):
    if b"\\u" in line:  # both can only be written as escapes
        text = "".join(_strings(record))
        if "\0" in text or any("\ud800" <= c <= "\udfff" for c in text):
            raise ValueError("text contains U+0000 or an unpaired surrogate")


def _strings(v):
    if isinstance(v, str):
        yield v
    elif isinstance(v, (dict, list)):
        for x in (v if isinstance(v, list) else [*v, *v.values()]):
            yield from _strings(x)


def file_name(ref, tags):
    return ".".join(filter(None, [ref, "-".join(tags)])) + EXT


def split_name(name):
    """(piece of 26, tags) of any file name, however it was mangled (rule 8)."""
    pieces = [p for p in re.split("[^a-z2-7]+", name.lower()) if p]
    start = next((i + 1 for i, p in enumerate(pieces) if len(p) == 26), 0)
    return pieces[start - 1] if start else "", [p for p in pieces[start:] if len(p) == 10][:MAX_TAGS]


class Item:
    """One known file: an intact record, or something that may be one (`code` says what is wrong)."""
    __slots__ = ("ref", "code", "entries", "operation", "tags", "piece", "name", "created_at", "imported")

    def __init__(self, ref, code=None, entries=(), operation=None, tags=(), piece="", name=None, created_at=None, imported=False):
        self.ref, self.code, self.entries, self.operation = ref, code, entries, operation
        self.tags, self.piece, self.name = tags, piece, name or file_name(ref, tags)
        self.created_at, self.imported = created_at, imported


FOREIGN = "other_workspace"


def _unique(pairs):
    result = dict(pairs)
    if len(result) < len(pairs):
        raise ValueError("duplicate key")
    return result


def _refuse(constant):
    raise ValueError(constant)


def unify(raw):
    return raw.replace(b"\r\n", b"\n")


def read(name, raw, workspace):
    """An Item for a file of any name (rules 1 to 9), FOREIGN, or None if it is no record.
    `raw` is None if the content cannot be had."""
    form = FORM.fullmatch(unify(raw)) if raw else None
    if form and form.end() <= LIMIT and b32(form[2], 26).encode() == form[1]:
        ref, code = form[1].decode(), "invalid_record"
        try:
            record = json.loads(form[2].decode(), object_pairs_hook=_unique, parse_constant=_refuse)
            if isinstance(record, dict) and type(record.get("version")) is int and record["version"] > LATEST_VERSION:
                code = "newer_version"
            else:
                check(record)
                _check_text(record, form[2])
                if record["workspace"] != workspace:
                    return FOREIGN
                return Item(ref, None, record["entries"], record.get("operation"), tags_of(record),
                            created_at=record.get("created_at"), imported="imported_from" in record)
        except (ValueError, RecursionError):  # UnicodeError is a ValueError
            pass
        return Item(ref, code, tags=split_name(name)[1])
    piece, tags = split_name(name)
    if not (piece or (raw or b"").startswith(b"# AIKB record") or ".aikb" in name.lower() and not name.startswith(".")):
        return None
    if (own := NAME.fullmatch(name)) and own[1].startswith("x-"):
        ref, piece = own[1], ""  # named by this app; the original name is gone
    else:
        ref = "x-" + b32(f"{piece}.{'-'.join(tags)}\n".encode() + (raw or b""), 26)
    return Item(ref, "unreadable_record" if raw is None else "damaged_record", tags=tags, piece=piece,
                name=file_name(piece or ref, tags))


# Replay

View = namedtuple("View", "tips problems state scopes used damage affected_damage tags")
Reason = namedtuple("Reason", "code memory", defaults=(None,))
Answer = namedtuple("Answer", "values complete reasons notices", defaults=((), ()))
OPEN = "held"  # the state of a memory that cannot be shown
VIRTUAL = {"kind": "retract"}


def state_of(e, strict=False, workspace=None):
    """Rule 17: the parts in which tips, and the active and known states, must agree."""
    if e.get("value") is None:
        return None
    state = (scopes_of(e), e["value"], e.get("valid_from"), e.get("valid_to"), e.get("topic", ""))
    if strict:
        state += (tuple(sorted(candidates_of(workspace, e).items())), e.get("evidence"), e.get("observed_at"),
                  tuple(sorted(e.get("source", {}).items())) if "source" in e else None)
    return state


def _kept_candidates(workspace, scopes, value, parent):
    keys = candidates_of(workspace, parent)
    return {s: keys[s] if s in keys else candidate(workspace, s, value)
            for s in scopes if s in keys or s not in scopes_of(parent) or len(scopes) > 1}


def _replay_tags(rows, parents, ordered):
    """Walk from children to parents so only descendant operations suppress older ones."""
    seen, added, removed = defaultdict(set), {}, set()
    for rev in reversed(ordered):
        newer = seen.pop(rev, set())
        entry = rows[rev]
        adds = {tag_key(v): v for v in entry.get("tags_add", ())}
        removes = set(map(tag_key, entry.get("tags_remove", ())))
        for key in adds.keys() - newer:
            added[key] = min(added.get(key, adds[key]), adds[key])
        removed.update(removes - newer)
        if after := newer | adds.keys() | removes:
            for p in parents[rev]:
                if p in rows:
                    seen[p].update(after)
    return tuple(added[k] for k in sorted(added.keys() - removed))


class Index:
    """Known and active records, and what each memory amounts to. The order of changes never matters."""

    def __init__(self, workspace):
        self.workspace = workspace
        self.sources = {}
        self.items, self.active, self.here, self.held = {}, set(), set(), set()
        self.names = {}                      # canonical file name -> ref, for intact records
        self.rows = defaultdict(list)        # memory -> [(revision, entry, item)]
        self.linked = defaultdict(set)       # ("candidate" | "operation" | "record", key) -> memories
        self.deciding = defaultdict(list)    # the same keys -> [(revision, entry, item)] that reject or retract them
        self.dismissed = defaultdict(set)    # ref -> refs of the records that dismiss it
        self.flawed = {}                     # items with a code
        self.parts = {}                      # operation -> (of, {part: count})
        self.dirty = set()
        self.values = defaultdict(dict)      # scope -> {memory: (value, topic, saved)}
        self.user_tags = {}                   # memory -> display labels for active, recallable memories
        self.trouble = {}                    # memory -> (reason codes, notice codes, scopes)
        self.damage = {}                     # memory -> refs of the flawed items that affect it

    def _links(self, item):
        for e in item.entries:
            if "memory" in e:
                for key in candidates_of(self.workspace, e).values():
                    yield ("candidate", key), e["memory"]
                if e["kind"] == "add" and item.operation:
                    yield ("operation", item.operation["id"]), e["memory"]
                for p in e.get("parents", ()):
                    yield ("record", p.split(":")[0]), e["memory"]

    @staticmethod
    def _decisions(item):
        for n, e in enumerate(item.entries):
            if e["kind"] == "reject":
                yield ("candidate", e["candidate"]), (f"{item.ref}:{n}", e, item)
            elif e["kind"] == "retract":
                for key in [("operation", e["operation"]), *(("record", r) for r in e["records"])]:
                    yield key, (f"{item.ref}:{n}", e, item)

    def add(self, item):
        """Returns whether it was new. An intact record replaces damaged copies that carry its ID,
        and damaged bytes replace the same file when it was unreadable."""
        flawed = list(self.flawed.values())
        twin = lambda code: (i for i in flawed if i.code == code and (i.piece, i.tags) == (item.piece, item.tags))
        if item.ref in self.items and len(item.tags) <= len(self.items[item.ref].tags):
            return False  # known; the same newer record may turn up again under a more complete name
        if item.piece in self.items or item.code == "unreadable_record" and any(twin("damaged_record")):
            return False
        old = [i for i in flawed if i.ref == item.ref or i.piece == item.ref]
        for i in old + (list(twin("unreadable_record")) if item.code == "damaged_record" else []):
            self.remove(i.ref)
        self.items[item.ref] = item
        if item.code:
            self.flawed[item.ref] = item
        if ID.fullmatch(item.ref):
            self.names[item.name] = item.ref
        for n, e in enumerate(item.entries):
            if "memory" in e:
                self.rows[e["memory"]].append((f"{item.ref}:{n}", e, item))
            elif e["kind"] == "dismiss":
                self.dismissed[e["record"]].add(item.ref)
        for key, memory in self._links(item):
            self.linked[key].add(memory)
        for key, row in self._decisions(item):
            self.deciding[key].append(row)
        self._part(item, 1)
        self._touch(item)
        return True

    def remove(self, ref):
        item = self.items[ref]
        self._touch(item)
        del self.items[ref]
        self.flawed.pop(ref, None)
        self.names.pop(item.name, None)
        for group in (self.active, self.here, self.held):
            group.discard(ref)
        for e in item.entries:
            if "memory" in e:
                memory = e["memory"]
                remaining = [r for r in self.rows[memory] if r[2] is not item]
                if remaining:
                    self.rows[memory] = remaining
                else:
                    del self.rows[memory]
            elif e["kind"] == "dismiss":
                self.dismissed[e["record"]].discard(ref)
        for key, row in self._decisions(item):
            self.deciding[key] = [r for r in self.deciding[key] if r[2] is not item]
        self._part(item, -1)

    def _part(self, item, change):
        o = item.operation
        if o and "of" in o:
            of, parts = self.parts.setdefault(o["id"], (o["of"], defaultdict(int)))
            parts[o.get("part")] += change

    def set_active(self, ref, active):
        if active != (ref in self.active):
            (self.active.add if active else self.active.discard)(ref)
            self._touch(self.items[ref])

    def mark(self, group, ref, member=True):
        if member != (ref in group):
            (group.add if member else group.discard)(ref)
            self._touch(self.items[ref])

    def _touch(self, item):
        if item.code:
            self.dirty.update(self.rows)
            return
        for e in item.entries:
            if "memory" in e:
                self.dirty.add(e["memory"])
            elif e["kind"] == "dismiss" and e["record"] in self.items:
                target = self.items[e["record"]]
                if target is not item and not any(t["kind"] == "dismiss" for t in target.entries):
                    self._touch(target)
        for key in [("record", item.ref), *(key for key, _ in self._decisions(item))]:
            self.dirty |= self.linked.get(key, set())

    def _declined(self, ref, live):
        return ref in self.dismissed and any(live is None or d in live for d in self.dismissed[ref])

    def _here(self, ref, live):
        return (live is None or ref in live) and not self._declined(ref, live)

    def upgraded(self, memory):
        return any("scopes" in e for _, e, _ in self.rows.get(memory, ()))

    def view(self, memory, live=None):
        """Section 4, for the records in `live`, or for all known ones."""
        rows, parents, items, used = {}, {}, {}, set()
        for key, e, item in self.rows.get(memory, ()):
            used.add(item.ref)
            if self._here(item.ref, live):
                rows[key], parents[key], items[key] = e, e.get("parents", ()), item
        operations = {i.operation["id"] for k, i in items.items() if rows[k]["kind"] == "add" and i.operation}
        cited = {p for ps in parents.values() for p in ps}
        related = [("operation", o) for o in operations] + [("record", r) for r in {p.split(":")[0] for p in cited}]
        for key, e, item in {r[0]: r for k in related for r in self.deciding.get(k, ())}.values():
            used.add(item.ref)
            if self._here(item.ref, live):
                parents[key] = ([k for k in rows if rows[k]["kind"] == "add" and items[k].operation
                                 and items[k].operation["id"] == e["operation"]]
                                + [p for p in cited if p.split(":")[0] in e["records"]])
                operations.add(e["operation"])
                items[key] = item
        for key in items.keys() - rows.keys():
            rows[key] = VIRTUAL

        problems, damage, affected_damage, blocks = {}, set(), set(), defaultdict(set)
        keys = {k: candidates_of(self.workspace, e) for k, e in rows.items()}
        candidates = {c for mapping in keys.values() for c in mapping.values()}
        for c in candidates:
            for key, _, item in self.deciding.get(("candidate", c), ()):
                used.add(item.ref)
                if self._here(item.ref, live):
                    blocks[c].add(key)
        if self.flawed and rows:
            mine = {tag(kind, self.workspace, key) for kind, keys in (
                ("memory", [memory]), ("candidate", candidates), ("operation", operations),
                ("record", {i.ref for i in items.values()})) for key in keys}
            for ref, item in self.flawed.items():
                if mine.intersection(item.tags):
                    affected_damage.add(ref)
                    used.update(self.dismissed.get(ref, ()))  # a dismissal, too, counts only once it is active
                    if not self._declined(ref, live):
                        problems[ref] = item.code
                        damage.add(ref)

        covers, settled, ordered = {}, set(), []
        strict = self.upgraded(memory)
        def visit(key):
            e, known = rows[key], [p for p in parents[key] if p in rows]
            if "scope" in e and any("scopes" in rows[p] for p in known):
                problems[key] = "invalid_record"
            resolving = e["kind"] == "resolve"
            covers[key] = {}
            for c in keys[key].values():
                same = [covers[p][c] for p in known if c in covers[p]]
                covers[key][c] = (set(parents[key]).union(*same) if resolving
                                  else set.intersection(*same) if same else set())
            if resolving:
                settled.update(parents[key])
                keeps = [_kept_candidates(self.workspace, scopes_of(e), e["value"], rows[p])
                         for p in known if keys[p] and e["value"] is not None and rows[p]["value"] == e["value"]]
                if keeps and keys[key] not in keeps:
                    problems[key] = "invalid_record"
                return
            if e["kind"] not in ("replace", "delete"):
                return
            for p in parents[key]:
                if p not in rows:
                    other = self.items.get(p.split(":")[0])
                    if other:
                        used.add(other.ref)
                    there = other and self._here(other.ref, live) and int(p.split(":")[1]) < len(other.entries)
                    problems[key if there else p] = "invalid_record" if there else "missing_parent"
            real = [rows[p] for p in known if rows[p] is not VIRTUAL]
            if any(scopes_of(p) != scopes_of(e) for p in real) or e["kind"] == "replace" and (
                    len({state_of(rows[p], "scopes" in e, self.workspace) for p in known}) > 1
                    or any(p.get("value") is not None and candidates_of(self.workspace, p) != keys[key] for p in real)):
                problems[key] = "invalid_record"
        stack = list(rows)
        while stack:  # parents first, without recursion; an ID covers its parents, so there are no cycles
            key = stack[-1]
            waiting = [] if key in covers else [p for p in parents[key] if p in rows and p not in covers]
            if waiting:
                stack += waiting
            else:
                stack.pop()
                if key not in covers:
                    visit(key)
                    ordered.append(key)

        problems = {k: c for k, c in problems.items() if k not in settled}
        tips = rows.keys() - {p for ps in parents.values() for p in ps}
        states = {state_of(rows[k], strict, self.workspace) for k in tips}
        deleted_scopes = {scopes_of(rows[k]) for k in tips if rows[k].get("value") is None and rows[k] is not VIRTUAL}
        for k in tips:
            if rows[k].get("value") is not None:
                for c, covered in covers[k].items():
                    problems.update(dict.fromkeys(blocks[c] - covered, "rejected"))
        scopes = {scope for k in tips for e in ([rows[k]] if rows[k] is not VIRTUAL else
                  [rows[p] for p in parents[k] if p in rows]) for scope in scopes_of(e)}
        state = OPEN if problems or len(states) > 1 or strict and len(deleted_scopes) > 1 else next(iter(states), None)
        tags = _replay_tags(rows, parents, ordered) if strict else ()
        return View(tips, problems, state, scopes, used, damage, affected_damage, tags)

    def _settle(self, memory):
        rows = self.rows.get(memory, ())
        for values in self.values.values():
            values.pop(memory, None)
        self.sources.pop(memory, None)
        self.user_tags.pop(memory, None)
        self.trouble.pop(memory, None)
        self.damage.pop(memory, None)
        if not rows:
            return
        known = self.view(memory)
        refs = known.used | {d for r in known.used for d in self.dismissed.get(r, ())}
        absent = refs - self.active
        active = self.view(memory, self.active) if absent else known
        damage = known.damage | {r for r in active.damage if self.dismissed.get(r)}  # the dismissal is not active yet
        if damage:
            self.damage[memory] = damage
        if known.state != OPEN and known.state == active.state:
            if known.state:
                dates = [self.items[tip.split(":")[0]] for tip in known.tips]
                if self.upgraded(memory):
                    # Private metadata edits must not change the date used to rank this text.
                    entries = {key: (e, item) for key, e, item in rows if item.ref in self.active}
                    pending, dates, seen = list(active.tips), [], set()
                    while pending:
                        rev = pending.pop()
                        if rev in seen:
                            continue
                        seen.add(rev)
                        entry, item = entries[rev]
                        parents = [p for p in entry.get("parents", ()) if p in entries
                                   and state_of(entries[p][0]) and state_of(entries[p][0])[1:] == active.state[1:5]]
                        if parents and "scopes" in entry:
                            pending.extend(parents)
                        else:
                            dates.append(item)
                last = max(dates, key=lambda i: (i.created_at or "", not i.imported, i.ref))
                for scope in known.state[0]:
                    self.values[scope][memory] = (known.state[1], known.state[4], (last.created_at or "", last.imported))
                if active.tags:
                    self.user_tags[memory] = active.tags[:MAX_USER_TAGS]
                tips = known.tips | active.tips
                sources = [e["source"] for key, e, _ in rows if key in tips and e.get("source")]
                if sources:
                    self.sources[memory] = sources
            return
        own = {i.ref for _, _, i in rows}
        if not known.damage and not own & (self.active | self.here | self.held):
            self.trouble[memory] = (), ("waiting_addition",), known.scopes
            return
        codes = set(known.problems.values())
        if known.state == OPEN and not known.problems:
            codes.add("disputed")
        if known.state != active.state:
            codes |= {"missing_file" if r in self.here and r not in self.held else "waiting_for_merge" for r in absent}
        self.trouble[memory] = tuple(sorted(codes)), (), known.scopes | active.scopes

    def settle(self):
        for memory in self.dirty:
            try:
                self._settle(memory)
            except Exception:  # a fault in this program must not cost more than the memory it concerns
                self.trouble[memory] = ("internal_error",), (), {s for _, e, _ in self.rows[memory] for s in scopes_of(e)}
        self.dirty.clear()

    def answer(self, grants, *, scoped=False, topics=False, scope_sets=False):
        """Rules 22 and 23. Reasons name no scope, file or tag."""
        if isinstance(grants, str):
            raise ValueError("grants must be a collection of scopes")
        self.settle()
        grants = set(grants)
        values = {}
        for scope in sorted(grants):
            for m, (v, topic, saved) in self.values.get(scope, {}).items():
                if scope_sets and m in values:
                    values[m][0].add(scope)
                elif m not in values:
                    label = {scope} if scope_sets else scope
                    values[m] = (label, v, topic, saved) if topics else (label, v) if scoped or scope_sets else v
        reasons, notices = set(), set()
        for memory, (why, notes, scopes) in self.trouble.items():
            if grants & scopes or not scopes:
                about = memory if scopes else None
                reasons |= {Reason(c, about) for c in why}
                notices |= {Reason(c, about) for c in notes}
        if self.flawed:
            placed = set().union(*self.damage.values()) | {
                p for rows in self.rows.values() for _, e, _ in rows if e["kind"] == "resolve" for p in e["parents"]}
            reasons |= {Reason(i.code) for r, i in self.flawed.items() if r not in placed and not self._declined(r, self.active)}
        if any(sum(n > 0 for n in parts.values()) < of and not self.deciding.get(("operation", o))
               and any(grants.intersection(scopes_of(e)) for item in self.items.values()
                       if item.operation and item.operation["id"] == o for e in item.entries)
               for o, (of, parts) in self.parts.items()):
            notices.add(Reason("partial_operation"))
        order = lambda r: (r.code, r.memory or "")
        return Answer(values, not reasons, tuple(sorted(reasons, key=order)), tuple(sorted(notices, key=order)))

    def outstanding(self, memory, value, scope, extra=(), candidate_id=None):
        """(parents, candidate) for the app's resolve, after rule 17. `extra` are parents it already has."""
        adds = {k for k, e, i in self.rows.get(memory, ()) if e["kind"] == "add"}
        views = [self.view(memory), self.view(memory, self.active)]
        cites = set(extra) | adds | {k for v in views for k in v.tips | v.problems.keys()}
        rows = {k: e for k, e, _ in self.rows.get(memory, ())}
        scopes = (scope,) if isinstance(scope, str) else tuple(sorted(set(scope)))
        keeps = {p: _kept_candidates(self.workspace, scopes, value, rows[p])
                 for p in cites & rows.keys() if candidates_of(self.workspace, rows[p]) and rows[p]["value"] == value}
        current = [keys for p, keys in keeps.items() if p in views[0].tips]
        chosen = min(current or keeps.values(), key=lambda keys: tuple(sorted(keys.items()))) if keeps else {}
        if value is not None and not keeps and len(scopes) > 1:
            chosen = {s: candidate(self.workspace, s, value) for s in scopes}
        if candidate_id is not None:
            if not isinstance(candidate_id, str):
                chosen = candidate_id
            elif len(scopes) == 1:
                chosen = {scopes[0]: candidate_id}
            else:
                raise ValueError("name a candidate for each scope")
            if keeps and chosen not in keeps.values():
                raise ValueError("the resolve must keep a cited candidate")
        cites |= {k for c in chosen.values() for k, _, i in self.deciding.get(("candidate", c), ())
                  if self._here(i.ref, None) or self._here(i.ref, self.active)}
        if not rows:
            # A new memory has no view yet. Seed the resolve with damage that
            # would affect its first entry, so the trial can settle it.
            mine = {tag("memory", self.workspace, memory)}
            mine.update(tag("candidate", self.workspace, c) for c in chosen.values())
            cites |= {r for r, i in self.flawed.items()
                      if mine.intersection(i.tags) and not self._declined(r, self.active)}
        return sorted(cites), chosen if len(scopes) != 1 else chosen.get(scopes[0])
