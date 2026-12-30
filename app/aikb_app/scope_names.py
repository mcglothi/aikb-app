"""The owner's own scopes and what scopes are called. Files are never changed, so two computers can add them and merge."""
from contextlib import suppress
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import re
import unicodedata

FOLDER = ".aikb/scopes"
FILE = re.compile(r"[a-z2-7]{26}\.json")
KEY = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
SCOPE = re.compile(r"[a-z0-9][a-z0-9/_-]{0,63}")
WHEN = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}Z")
FORM = "%Y-%m-%dT%H:%M:%S.%fZ"
NAME_LIMIT = 40
BUILT_IN = {"personal", "work"}


class Said(ValueError):
    """Words for the person, shown as they are."""


def _entry(raw):
    """One file: a scope with a name, or with a name of None when the owner took it off the list."""
    try:
        one = json.loads(raw)
        scope, name, at = one["scope"], one["name"], one["at"]
        if (len(one) == 3 and all(isinstance(v, str) for v in (scope, at)) and SCOPE.fullmatch(scope) and WHEN.fullmatch(at)
                and at < "9000" and datetime.strptime(at, FORM) and (name is None or isinstance(name, str) and clean(name) == name)):
            return scope, name, at
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
        pass
    return None


def valid(path, raw):
    file = Path(path)
    return file.parent.as_posix() == FOLDER and bool(FILE.fullmatch(file.name)) and len(raw) <= 4096 and _entry(raw) is not None


def clean(name):
    name = " ".join(unicodedata.normalize("NFC", name).split()) if isinstance(name, str) else ""
    if not name or len(name) > NAME_LIMIT or not name.isprintable() or "/" in name:
        raise Said("Use a name of up to 40 characters, without a slash.")
    return name


def _entries(root):
    """What the files say. One that cannot be read counts as not there, so it stops neither the list nor a search."""
    from aikb_app import legacy_markdown as notes

    folder = Path(root) / FOLDER
    if notes.safe_path(Path(root), folder):
        for path in folder.glob("*.json"):
            with suppress(OSError):
                if FILE.fullmatch(path.name) and not notes._is_link(path) and path.is_file() and path.stat().st_size <= 4096:
                    if one := _entry(path.read_bytes()):
                        yield path.name, one


def read(root):
    """{scope: name}, the newest file for each. A scope without a name was taken off the list."""
    latest = {}
    for file, (scope, name, at) in _entries(root):
        latest[scope] = max(latest.get(scope, ("", "", None)), (at, file, name), key=lambda v: v[:2])
    return {scope: name for scope, (_, _, name) in latest.items()}


def own(root):
    """Top-level scopes the owner made. An assistant sees one only after the owner allows it."""
    return {scope for scope, name in read(root).items() if name is not None and "/" not in scope} - BUILT_IN


def _save(root, scope, name):
    from aikb_app import legacy_markdown as notes
    from aikb_app.memory_store import _atomic_write
    from aikb_app.storage.records import new_id

    path = Path(root) / FOLDER / (new_id() + ".json")
    if not notes.safe_path(Path(root), path):
        raise Said("AIKB cannot save scopes in this folder.")
    latest = max((at for _, (_, _, at) in _entries(root)), default="")
    at = datetime.now(timezone.utc).strftime(FORM)
    if at <= latest:  # a clock that runs behind must not undo what the owner just chose
        at = (datetime.strptime(latest, FORM) + timedelta(microseconds=1)).isoformat(timespec="microseconds") + "Z"
    path.parent.mkdir(exist_ok=True)
    _atomic_write(path, json.dumps(dict(scope=scope, name=name, at=at), ensure_ascii=False).encode())


def _label(scope, names):
    return names.get(scope) or scope


def _taken(name, scope, names, known):
    folded = name.casefold()
    return any(folded in (one.casefold(), _label(one, names).casefold()) for one in known if one != scope)


def add(root, name, known):
    name = clean(name)
    names = read(root)
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:28].strip("-") or "scope"
    if _taken(name, None, names, {s for s in known if "/" not in s}):
        raise Said("You already have a scope with that name.")
    from aikb_app.legacy_markdown import ROOT_SCOPE, SKIP_DIRS
    # A key that was used before would bring back what assistants were once allowed to see.
    used = {s.partition("/")[0].casefold() for s in {*known, *names}} | {str(s).casefold() for s in {ROOT_SCOPE, *SKIP_DIRS}}
    used |= {p.name.casefold() for p in Path(root).iterdir()}
    key, number = base, 2
    while key in used:
        key, number = f"{base}-{number}", number + 1
    if not KEY.fullmatch(key):
        raise Said("Use a name with letters or digits.")
    _save(root, key, name)
    return key


def rename(root, scope, name, known):
    name = clean(name)
    if scope not in known:
        raise Said("This scope is no longer there.")
    if _taken(name, scope, read(root), {s for s in known if s.count("/") == scope.count("/")}):
        raise Said("You already have a scope with that name.")
    _save(root, scope, name)


def remove(root, scope):
    if scope not in own(root):
        raise Said("Only a scope you added can be taken off the list.")
    _save(root, scope, None)
