"""Read legacy Markdown through an explicit, read-only folder scope.

Receipt-managed files use a reserved directory in migrated workspaces so a
2.0 import can never replace an existing 1.x Markdown document.
"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import os
import re
import threading
import unicodedata
import time
from functools import lru_cache
from itertools import chain, islice
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from aikb_app import note_cache, note_dates, ranking, scope_names
from aikb_app.m1 import screening
from aikb_app.m1.screening import ALLOWED_DOMAINS

ROOT_SCOPE = "legacy-root"
MANAGED_DIR = ".aikb-memories"
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_EXCERPT = 1800
SKIP_DIRS = {"node_modules", "venv", "__pycache__", "build", "dist"}
SCOPE_NAME = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\Z")
# The only front matter that search looks past: a closed block of "key: value" lines and "key:" lists.
_VALUE = r"""(?:"[^"\\\n]*"|'[^'\n]*'|\[(?:[^][{}"'#\n]|"[^"\\\n]*"|'[^'\n]*')*+\]|\w(?:[^:#\n]|:(?=\S))*+)[ \t]*\n"""
_ENTRY = rf"[A-Za-z][\w-]*(?: [\w-]+){{0,3}}:(?:[ \t]+{_VALUE}|[ \t]*\n(?:[ \t]*-[ \t]+{_VALUE})*+)"
_FRONT_MATTER = re.compile(rf"---[ \t]*\n((?:[ \t]*\n)*+(?:{_ENTRY}(?:[ \t]*\n)*+)++)---[ \t]*(?:\n|\Z)")
_SENSITIVE = re.compile(r"(?i)pass|pwd|secret|token|credential|key(?!words?\b)|auth(?!ors?\b)|cookie|session|bearer|private|cert|login")
MAX_VERDICTS = 100_000
MAX_RESULTS = 50
MEMORY_BOOST = 1.25  # text the user approved outranks an equally relevant note


def is_migrated(meta: dict[str, Any]) -> bool:
    return meta.get("format_version") == 3 or (meta.get("format_version") == 2 and meta.get("migrated_from_format") == 1)


def requires_upgrade(root: Path, meta: dict[str, Any]) -> bool:
    if meta.get("format_version") == 1:
        return True
    has_legacy_markers = (root / "_index.md").is_file() or (root / "_state.yaml").is_file()
    return has_legacy_markers and not is_migrated(meta) and meta.get("format_version") is None


def _is_link(path: Path) -> bool:
    try:
        return note_cache.is_link(path.lstat())
    except FileNotFoundError:
        return False  # a target that is about to be created


def safe_path(root: Path, path: Path) -> bool:
    try:
        relative = path.relative_to(root)
        return (
            path.resolve().is_relative_to(root)
            and not any(_is_link(root / Path(*relative.parts[:i])) for i in range(1, len(relative.parts) + 1))
        )
    except (OSError, ValueError, RuntimeError):
        return False


def _eligible_dir(path: Path) -> bool:
    return not path.name.startswith((".", "_")) and path.name not in SKIP_DIRS and not _is_link(path)


def available_domains(root: Path, meta: dict[str, Any]) -> list[str]:
    domains = set(ALLOWED_DOMAINS)
    if is_migrated(meta):
        domains.add(ROOT_SCOPE)
        for directory in root.iterdir():
            if directory.is_dir() and _eligible_dir(directory) and SCOPE_NAME.fullmatch(directory.name):
                domains.add(directory.name)
        domains |= scope_names.own(root)
    return sorted(domains)


def managed_target(domain: str, project: str | None) -> str:
    if project:
        return f"{domain}/{MANAGED_DIR}/projects/{project}.md"
    return f"{domain}/{MANAGED_DIR}/memories.md"


@lru_cache(maxsize=2048)
def _folder_names(folder: Path, details: tuple[int, ...]) -> frozenset[str]:
    return _names(folder)


def _names(folder: Path) -> frozenset[str]:
    return frozenset(unicodedata.normalize("NFC", name) for name in os.listdir(folder))


def _exact_name(folder: Path, name: str) -> bool:
    """Whether the folder has this name in just these capitals.

    This decides access, so names are only kept where the time of the last change can't be set by a program,
    and never for a folder that changed so recently that another change could carry the same time.
    """
    try:
        info = folder.stat()
        kept = note_cache.DETAILS_TELL and 0 <= info.st_ctime_ns < time.time_ns() - note_cache.SETTLE_NS
        names = _folder_names(folder, (info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns)) if kept else _names(folder)
        return unicodedata.normalize("NFC", name) in names
    except OSError:
        return False


def _files(root: Path, domain: str) -> Iterator[tuple[Path, tuple[int, ...]]]:
    """Notes in one scope, each with a signature that changes when the file does."""
    if domain == ROOT_SCOPE:
        for file, found in note_cache.walk(root, root, safe_path, lambda name: False):
            if (file.name.lower() if os.name == "nt" else file.name).endswith(".md"):
                yield file, found
        return
    directory = root / domain
    # The name has to match exactly: where "recipes" also opens "Recipes", access to one is not access to the other.
    if not directory.is_dir() or not _exact_name(root, domain):
        return
    for file, found in note_cache.walk(root, directory, safe_path, lambda name: not name.startswith((".", "_")) and name not in SKIP_DIRS):
        if not file.name.startswith(".") and file.suffix.lower() == ".md":
            yield file, found


def is_legacy_note(root: Path, path: Path, domains: set[str], folders: dict[tuple[str, ...], bool] | None = None) -> bool:
    """With `folders`, each folder is checked once for as long as the caller keeps that dict: one pass over
    many notes, as `note_cache.walk` does it. The file itself is always checked."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    if not parts or path.suffix.lower() != ".md":
        return False
    if folders is not None:
        above = parts[:-1]  # as text: on Windows two paths that differ only in capitals are equal
        if above not in folders:
            folders[above] = safe_path(root, path.parent) and all(
                _exact_name(root.joinpath(*above[:i]), part) and _eligible_dir(root.joinpath(*above[:i + 1]))
                for i, part in enumerate(above))
        try:
            if not folders[above] or _is_link(path):
                return False
        except (OSError, ValueError):
            return False
        return not path.name.startswith(".") and (
            ROOT_SCOPE in domains if len(parts) == 1 else parts[0] in domains and parts[0] != ROOT_SCOPE)
    if not safe_path(root, path):
        return False
    if len(parts) == 1:
        return ROOT_SCOPE in domains and not path.name.startswith(".")
    return (
        parts[0] in domains
        and all(_exact_name(root.joinpath(*parts[:i]), part) for i, part in enumerate(parts[:-1]))
        and parts[0] != ROOT_SCOPE
        and all(_eligible_dir(root / Path(*parts[:i])) for i in range(1, len(parts)))
        and not path.name.startswith(".")
    )


def _project(relative: Path, domain: str) -> str | None:
    parts = relative.parts
    if domain in {"projects", "personal-projects", "side-gigs"} and len(parts) >= 2:
        return Path(parts[1]).stem
    if len(parts) >= 3 and parts[1] == "projects":
        return Path(parts[2]).stem
    return None


_FENCE = re.compile(r" {0,3}(?:(`{3,})[^`\n]*|(~{3,}).*)$")
_HEADING = re.compile(r"^(#{1,6})[^\S\n]+(.+)$")


def _code_lines(lines: list[str]) -> set[int]:
    """The lines inside fenced code blocks. A block that is never closed is no block: it would swallow every heading after it."""
    fences = [(i, (match[1] or match[2]), not line.strip().strip("`~")) for i, line in enumerate(lines)
              if (match := _FENCE.match(line.rstrip("\n")))]
    inside, at, never = set(), 0, {}
    while at < len(fences):
        start, mark, _ = fences[at]
        end = None if len(mark) >= never.get(mark[0], len(mark) + 1) else next(
            (n for n in range(at + 1, len(fences)) if fences[n][2] and fences[n][1][0] == mark[0] and len(fences[n][1]) >= len(mark)), None)
        if end is None:
            never[mark[0]] = min(len(mark), never.get(mark[0], len(mark)))
            at += 1
        else:
            inside.update(range(start, fences[end][0] + 1))
            at = end + 1
    return inside


def _section_rows(file: Path, text: str, *, fences: bool = True):
    """Keep empty headings and count each occurrence within its full heading path.

    A "# comment" in a fenced code block is no heading. Up to rc.7 it was: fences=False reads a note that way.
    """
    heading, leading, locator = file.stem, True, "[1]"
    stack, counts, lines = [], {}, []
    every = text.splitlines(keepends=True)
    code = _code_lines(every) if fences else ()
    for number, line in enumerate(every):
        match = None if number in code else _HEADING.match(line.rstrip("\n"))
        if match:
            if lines or not leading:
                yield heading, "".join(lines), leading, locator
            level, heading = len(match[1]), match[2].strip()
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading))
            path = tuple(title for _, title in stack)
            counts[path] = counts.get(path, 0) + 1
            locator = json.dumps([*path, counts[path]], ensure_ascii=False, separators=(",", ":"))
            lines, leading = [], False
        else:
            lines.append(line)
    if lines or not leading:
        yield heading, "".join(lines), leading, locator


def _sections(file: Path) -> Iterator[tuple[str, str, bool]]:
    """Heading and text as shown in Notes."""
    if file.stat().st_size > MAX_FILE_BYTES:
        return
    text = file.read_text(encoding="utf-8-sig", errors="replace")
    if re.match(r"# AIKB (?:Personal|Work)(?: Memories| · .+)\n\nWorkspace: `[^`]+`\n", text):
        return
    for heading, body, leading, _ in _section_rows(file, text):
        yield heading, _section_body(body), leading


def _section_body(body):
    return "\n".join(line for line in body.splitlines() if "<!-- aikb:claim=" not in line).strip()


def _digest(raw):
    return hashlib.sha256(raw).hexdigest()


def _visible(place: str, content: str, leading: bool, blocked: Callable[[str], bool]) -> str:
    """The text of a section that may be searched and shown, or nothing.

    Screening rejects "---" lines, so it hides whatever follows front matter. That one case is looked
    past: the metadata is left out, and the text after it has to pass every rule itself.
    """
    if not content or not blocked(place + content):
        return content
    block = _FRONT_MATTER.match(content) if leading else None
    if block and not _SENSITIVE.search(block[1]):
        body = content[block.end():].strip()
        if not blocked(place + block[1] + body) and not blocked(place + body):
            return body
    return ""


_verdicts: tuple[Any, dict[bytes, bool]] = (None, {})
_screen_lock = threading.RLock()


def _screener() -> Callable[[str], bool]:
    """Whether screening blocks a text. Verdicts are remembered by content, in memory only.

    Only a digest of the exact screened text is kept, so an edited note is always screened again.
    Changed screening rules start a new cache. Access is checked before this, on every search.
    """
    global _verdicts
    rules = [p for _, p in (*screening.SECRET_PATTERNS, *screening.INJECTION_PATTERNS)]
    with _screen_lock:
        if _verdicts[0] != rules:
            _verdicts = (rules, {})
        known = _verdicts[1]

    def blocked(text: str) -> bool:
        key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).digest()
        with _screen_lock:
            if key not in known:
                if len(known) >= MAX_VERDICTS:
                    known.clear()
                known[key] = any(rule.search(text) for rule in rules)
            return known[key]

    return blocked


_notes: tuple[Any, note_cache.Reader] = (None, note_cache.Reader())
_memories = note_cache.Reader()


def _safe_sections(root: Path, file: Path, blocked: Callable[[str], bool], *, provenance=False):
    """Read a note once. Only screened text and, when requested, digests are cached."""
    if not safe_path(root, file) or not file.is_file():
        raise OSError("not a plain file inside the workspace")
    with file.open("rb") as stream:
        raw = stream.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise OSError("note is too large")
    text = raw.decode("utf-8-sig", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
    if re.match(r"# AIKB (?:Personal|Work)(?: Memories| · .+)\n\nWorkspace: `[^`]+`\n", text):
        return 0, ([], None)
    relative = file.relative_to(root).as_posix()
    rows = list(_section_rows(file, text))
    counts = Counter(heading for heading, _, _, _ in rows)
    sections, revisions = [], {}
    for heading, body, leading, locator in rows:
        visible = _visible(f"{relative}\n{heading}\n", _section_body(body), leading, blocked)
        if provenance:
            revisions[locator] = _digest(body.encode("utf-8"))
        if visible:
            selector = "@section " + locator if counts[heading] > 1 else heading
            sections.append((heading, visible, selector, locator))
    size = sum(sum(map(len, row)) for row in sections)
    if provenance:
        # A memory saved up to rc.7 can point to a section as it was read then.
        if any(line.lstrip(" ").startswith(("```", "~~~")) for line in text.splitlines()):
            earlier = {locator: _digest(body.encode("utf-8")) for _, body, _, locator in _section_rows(file, text, fences=False)}
            earlier = {locator: digest for locator, digest in earlier.items() if revisions.get(locator) != digest}
        else:
            earlier = {}
        size += sum(len(locator) + len(digest) for locator, digest in earlier.items())
        size += sum(len(locator) + len(digest) for locator, digest in revisions.items())
    return size, (sections, (_digest(raw), revisions, _digest(text.encode("utf-8")), earlier) if provenance else None)


def _reader() -> note_cache.Reader:
    """Notes already read under the current screening rules. New rules start again from the files."""
    global _notes
    with _screen_lock:
        if _notes[0] != _verdicts[0]:
            _notes = (_verdicts[0], note_cache.Reader())
        return _notes[1]


def _background_batch(read, batch, stop):
    """Only two daemon readers, with no outstanding work once stopped."""
    if not batch:
        return
    items = iter(batch)
    def worker():
        for item in items:
            if stop.is_set():
                return
            try:
                read(item)
            except Exception:
                pass  # foreground search will retry and report its own errors

    workers = [threading.Thread(target=worker, name="aikb-note-warmup-reader", daemon=True)
               for _ in range(2)]
    for worker_thread in workers:
        worker_thread.start()
    for worker_thread in workers:
        worker_thread.join()
    time.sleep(0)  # yield the scheduler without a Windows timer delay


def _grants(service):
    return {name: grant for name, grant in service._load_grants().get("assistants", {}).items()
            if isinstance(grant, dict) and grant.get("mode") in ("read-only", "read-write") and not grant.get("paused")}


def forget_unreadable(service, grants=None):
    """Forget cached notes in scopes without any remaining readers."""
    if grants is None:
        grants = _grants(service)
    domains = {scope for grant in grants.values() for scope in grant.get("domains", [])}
    for reader in (_reader(), _memories):
        with reader.lock:
            for group in list(reader.groups):
                if group[0] == service.workspace_dir and group[1] not in domains:
                    reader.keep_only(group, set())


def _documents(
    root: Path, meta: dict[str, Any], *, domains: set[str],
    domain: str | None, project: str | None, projects: list[str] | None, fresh: set[Path] | None = None,
    scopes: set[str] | None = None, snapshots=None, stop: threading.Event | None = None, grants=None,
) -> Iterator[ranking.Document]:
    """Every section in scope that is safe to show. Blocked text stops here, before ranking.

    Scopes and folders are checked every time. Only the reading of unchanged files is skipped.
    `fresh` collects the files that were read just now.
    """
    if not is_migrated(meta):
        return
    with _screen_lock:
        blocked, reader = _screener(), _reader()
    eligible = set(available_domains(root, meta)) & domains
    if domain is not None:
        eligible &= {domain}
    wanted = []
    for scope in sorted(eligible):
        listed = []
        for item in _files(root, scope):
            if stop is not None and stop.is_set():
                return
            listed.append(item)
        reader.keep_only((root, scope), {file for file, _ in listed})
        for file, found in listed:
            relative = file.relative_to(root)
            note_project = _project(relative, scope)
            if meta.get("format_version") == 3 and file.name.lower() == "memories.md":
                continue
            exact = scope + ("/" + note_project if note_project else "")
            if scopes is not None and exact not in scopes:
                continue
            if (project is None or project == note_project) and (projects is None or note_project in projects):
                wanted.append((scope, file, found, relative.as_posix(), note_project))
    due = reader.due(((root, scope), file) for scope, file, *_ in wanted)
    def read(item):
        scope, file, found, relative, note_project = item
        read_now: set[Path] = set()
        if stop is not None and stop.is_set():
            return read_now, []

        def load():
            if stop is not None and stop.is_set():
                raise OSError("warmup stopped")
            return _safe_sections(root, file, blocked)

        try:
            if snapshots is not None and file in snapshots:
                read_now.add(file)
                sections, _ = snapshots[file] or ([], None)
            else:
                sections, _ = reader.get((root, scope), file, found, load, due=due, fresh=read_now)
        except (OSError, UnicodeError):
            return set(), []
        return read_now, [ranking.Document(relative, heading, content, (scope, note_project, selector))
                          for heading, content, selector, _ in sections]

    if stop is not None:
        for start in range(0, len(wanted), 8):
            if stop.is_set():
                return
            current = grants() if grants is not None else None
            batch = wanted[start:start + 8]
            if current is not None:
                batch = [item for item in batch if any(
                    item[0] in grant.get("domains", []) and
                    (grant.get("projects") is None or item[4] in grant["projects"])
                    for grant in current)]
            _background_batch(read, batch, stop)
        return
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="aikb-note-search") as pool:
        for start in range(0, len(wanted), 64):
            batch = wanted[start:start + 64]
            cached = all(reader.cached((root, scope), file, found, due) for scope, file, found, *_ in batch)
            for read_now, documents in (map(read, batch) if cached else pool.map(read, batch)):
                if fresh is not None:
                    fresh.update(read_now)
                yield from documents


class NoteWarmup:
    """One cancellable background pass over the currently granted legacy notes."""

    def __init__(self, service: Any, assistant: str | None = None, *, previous=None) -> None:
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, args=(service, assistant, previous),
                                       name="aikb-note-warmup", daemon=True)
        self.thread.start()

    def _run(self, service: Any, assistant: str | None, previous) -> None:
        if previous is not None:
            previous.join()
        if self.stop.is_set():
            return
        try:
            meta = service._read_meta()
            if not is_migrated(meta):
                return
            note_dates.warm(service.workspace_dir)
            seen = granted = None

            def current():
                """The grants now. Loading them starts Git, so only when the file has changed; a search checks in full."""
                nonlocal seen, granted
                try:
                    found = service.grants_path.stat()
                    signature = (found.st_mtime_ns, found.st_size, found.st_ino)
                except FileNotFoundError:
                    signature = ()
                if signature != seen:
                    all_grants = _grants(service)
                    forget_unreadable(service, all_grants)
                    granted = [grant for name, grant in all_grants.items() if assistant is None or name == assistant]
                    seen = signature
                return granted

            grants = current()
            domains = {scope for grant in grants for scope in grant.get("domains", [])}
            for _ in _documents(service.workspace_dir, meta, domains=domains,
                                domain=None, project=None, projects=None, stop=self.stop, grants=current):
                pass
            # Memories in the current format are not kept in notes.
            for domain in sorted(domains & ALLOWED_DOMAINS) if meta.get("format_version") != 3 else ():
                if self.stop.is_set():
                    return
                if not any(domain in grant.get("domains", []) and grant.get("projects") is None
                           for grant in current()):
                    continue
                for _ in memory_texts(service.workspace_dir, domain, searching=True, stop=self.stop,
                                      grants=current):
                    pass
        except (OSError, ValueError):
            # Search will retry with a current listing and grant.
            return
        finally:
            try:
                forget_unreadable(service)
            except (OSError, ValueError):
                pass

    def close(self) -> None:
        self.stop.set()
        self.thread.join(timeout=0.9)  # leave time for process shutdown

    def take_over(self) -> None:
        self.stop.set()
        self.thread.join()


def _outdated(root: Path, documents: list[ranking.Document], fresh: set[Path]) -> set[str]:
    """Paths of notes about to be shown whose file no longer says so. They are forgotten, so the next
    pass reads them again. This catches edits that keep the size and time, and links put in place meanwhile."""
    with _screen_lock:
        blocked, reader = _screener(), _reader()
    wrong = set()
    current = {}
    for document in documents:
        if isinstance(document.payload, dict) or root / document.title in fresh:
            continue
        if document.title not in current:
            try:
                current[document.title] = _safe_sections(root, root / document.title, blocked)[1][0]
            except (OSError, UnicodeError):
                current[document.title] = []
        if not any((document.heading, document.body, document.payload[2]) == row[:3]
                   for row in current[document.title]):
            wrong.add(document.title)
            reader.forget((root, document.payload[0]), root / document.title)
    return wrong


def memory_texts(root: Path, domain: str, *, searching: bool, stop: threading.Event | None = None, grants=None) -> Iterator[tuple[Path, str]]:
    """Files that may hold approved memories. A search skips unchanged files known to hold none."""
    if stop is not None and stop.is_set():
        return
    directory = root / domain
    if not searching:
        for file in sorted(directory.rglob("*.md")):
            if safe_path(root, file):
                yield file, file.read_text(encoding="utf-8")
        return
    files = []
    for file, found in note_cache.walk(root, directory, safe_path, lambda name: True):
        if stop is not None and stop.is_set():
            return
        if (file.name.lower() if os.name == "nt" else file.name).endswith(".md"):
            files.append((file, found))
    files.sort()
    group = (root, domain)
    _memories.keep_only(group, {file for file, _ in files})
    due = _memories.due((group, file) for file, _ in files)

    def load(item):
        file, found = item
        text = None
        if stop is not None and stop.is_set():
            return None

        def read() -> tuple[int, bool]:
            nonlocal text
            if stop is not None and stop.is_set():
                raise OSError("warmup stopped")
            if not safe_path(root, file):
                raise OSError("not a plain file inside the workspace")
            if stop is not None and stop.is_set():
                raise OSError("warmup stopped")
            text = file.read_text(encoding="utf-8")
            return 0, "<!-- aikb:claim=" in text

        try:
            if _memories.get(group, file, found, read, due=due):
                if text is None:  # memories themselves are read every time
                    read()
                return file, text
        except OSError:
            _memories.forget(group, file)
        return None

    if stop is not None:
        for start in range(0, len(files), 8):
            if stop.is_set():
                return
            if grants is not None and not any(
                domain in grant.get("domains", []) and grant.get("projects") is None
                for grant in grants()
            ):
                return
            _background_batch(load, files[start:start + 8], stop)
        return
    with ThreadPoolExecutor(max_workers=4) as pool:
        for start in range(0, len(files), 64):
            batch = files[start:start + 64]
            cached = all(_memories.cached(group, file, found, due) for file, found in batch)
            for result in (map(load, batch) if cached else pool.map(load, batch)):
                if result is not None:
                    yield result


def memory_document(memory: dict[str, Any]) -> ranking.Document:
    if scopes := memory.get("scopes"):
        domains, projects = zip(*(scope.partition("/")[::2] for scope in scopes))
        return ranking.Document(" ".join([memory["predicate"], *sorted(set(projects) - {""})]), "",
                                memory["value"], memory, MEMORY_BOOST,
                                labels=" ".join([*sorted(set(domains)), memory["kind"]]))
    return ranking.Document(f"{memory['predicate']} {memory['project'] or ''}", "", memory["value"], memory, MEMORY_BOOST,
                            labels=f"{memory['domain']} {memory['kind']}")


def _note_result(document: ranking.Document, terms: list[str]) -> dict[str, Any]:
    path, section, content = document.title, document.heading, document.body
    # Center longer excerpts on the first match rather than truncating
    # before the relevant text. The complete note stays on disk.
    match = ranking.first_match(terms, content) if document.focus is None else document.focus
    start = max(0, match - MAX_EXCERPT // 4)
    excerpt = content[start:start + MAX_EXCERPT]
    if start:
        excerpt = "…" + excerpt
    if start + MAX_EXCERPT < len(content):
        excerpt += "…"
    identity = hashlib.sha256(f"legacy:{path}:{document.payload[2]}".encode()).hexdigest()
    scope, note_project, selector = document.payload
    return {
        "claim_id": identity, "slot_key": identity, "kind": "legacy-markdown",
        "predicate": section, "value": excerpt, "domain": scope,
        "project": note_project, "target_file": path, "section": selector,
        "sources": ["legacy-markdown"], "user_corrected": False,
    }


def search(
    root: Path, meta: dict[str, Any], query: str, memories: list[dict[str, Any]], *, domains: set[str],
    domain: str | None, project: str | None, projects: list[str] | None, meaning: Any = None, scopes: set[str] | None = None, snapshots=None,
) -> list[dict[str, Any]]:
    """Rank approved memories and migrated notes together. `memories` must already be access-filtered."""
    outdated: set[str] = set()
    for _ in range(3):
        fresh: set[Path] = set()
        notes = _documents(root, meta, domains=domains, domain=domain, project=project, projects=projects, fresh=fresh, scopes=scopes, snapshots=snapshots)
        if query.strip():
            rank = meaning.rank if meaning else ranking.rank
            found: Iterable[ranking.Document] = rank(query, chain(map(memory_document, memories), notes))
        else:
            found = notes
        found = list(islice(found, MAX_RESULTS))
        outdated = _outdated(root, found, fresh)
        if not outdated:
            break
    terms = ranking.query_terms(query)
    results = [] if query.strip() else list(memories)
    for document in found:
        if isinstance(document.payload, dict):
            result = document.payload
        elif document.title in outdated:
            continue
        else:
            result = _note_result(document, terms)
        if document.similarity is not None:
            result = {**result, "relevance": round(document.similarity, 4)}
        results.append(result)
    return results
