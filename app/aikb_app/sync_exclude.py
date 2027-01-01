"""The workspace's local Never sync rules."""
import os
from pathlib import Path
import stat
import tempfile
from contextlib import contextmanager

from aikb_app import device_grants, filelock, memory_store
from aikb_app.record_sync import Stop
from aikb_app.storage import ledger

START = b"# AIKB: never sync, start"
END = b"# AIKB: never sync, end"
TRACKED = "This one is already in your repository."
OVERRIDDEN = "Another rule lets this file sync. AIKB undid the Never sync rule."


def _file(repo):
    path = repo.root / os.fsdecode(repo.out("rev-parse", "--git-path", "info/exclude").removesuffix(b"\n").removesuffix(b"\r"))
    if ledger.is_link(path.parent) or ledger.is_link(path):
        raise Stop("never_link", message="AIKB cannot use a link for the Never sync list.")
    return path


def _read(path):
    try:
        if not stat.S_ISREG(path.lstat().st_mode):
            raise Stop("never_list", message="AIKB could not read the Never sync list.")
        return path.read_bytes()
    except FileNotFoundError:
        return None


def _block(raw):
    lines = (raw or b"").splitlines(keepends=True)
    names = [line.rstrip(b"\r\n") for line in lines]
    starts = [i for i, line in enumerate(names) if line == START]
    ends = [i for i, line in enumerate(names) if line == END]
    newline = b"\r\n" if lines and lines[0].endswith(b"\r\n") else b"\n"
    if not starts and not ends:
        return b"", [], raw or b"", newline
    if len(starts) != 1 or len(ends) != 1 or starts[0] >= ends[0]:
        raise Stop("never_list", message="AIKB could not read the Never sync list.")
    start, end = starts[0], ends[0]
    patterns = [os.fsdecode(line) for line in names[start + 1:end]]
    return b"".join(lines[:start]), patterns, b"".join(lines[end + 1:]), newline


def _render(block, patterns):
    before, _, after, newline = block
    if not patterns:
        return before + after
    return before + newline.join([START, *map(os.fsencode, patterns), END, b""]) + after


@contextmanager
def _edit(repo):
    path = _file(repo)
    path.parent.mkdir(exist_ok=True)
    lock = path.with_name("exclude.lock")
    if ledger.is_link(lock):
        raise Stop("never_link", message="AIKB cannot use a link for the Never sync list.")
    with lock.open("a+b") as stream:
        try:
            filelock.lock_nb(stream.fileno())
        except filelock.LockHeld:
            raise Stop("never_busy", message="The Never sync list is busy. Try again.") from None
        try:
            raw = _read(_file(repo))
            yield path, raw, _block(raw)
        finally:
            filelock.unlock(stream.fileno())


def _ignored(repo, paths):
    if not paths:
        return set()
    # A leading ./ keeps a name beginning with : from being read as an instruction.
    data = b"".join(b"./" + os.fsencode(path) + b"\0" for path in paths)
    result = repo.run("check-ignore", "-z", "--stdin", data=data, env={"GIT_LITERAL_PATHSPECS": "0"})
    if result.returncode not in (0, 1):
        raise Stop("never_check", message="AIKB could not check the Never sync rules.")
    return {os.fsdecode(path.removeprefix(b"./")) for path in result.stdout.split(b"\0") if path}


def left_out(repo, names):
    """Those of the names that a rule keeps out of the sync, apart from the Never sync list."""
    if not names:
        return []
    never = set(_block(_read(_file(repo)))[1])
    data = b"".join(b"./" + os.fsencode(name) + b"\0" for name in names)
    result = repo.run("check-ignore", "-v", "-z", "--stdin", data=data, env={"GIT_LITERAL_PATHSPECS": "0"})
    if result.returncode not in (0, 1):
        raise Stop("never_check", message="AIKB could not check the Never sync rules.")
    parts = [os.fsdecode(part) for part in result.stdout.split(b"\0")]
    return sorted(path.removeprefix("./") for source, _, pattern, path in zip(*(parts[i::4] for i in range(4)))
                  if not pattern.startswith("!") and not (pattern in never and source.replace("\\", "/").endswith("info/exclude")))


def listed(repo):
    _, patterns, _, _ = _block(_read(_file(repo)))
    if not patterns:
        return [], 0
    with tempfile.TemporaryDirectory() as folder:
        rules = Path(folder) / "exclude"
        rules.write_bytes(b"\n".join(map(os.fsencode, patterns)) + b"\n")
        names = repo.paths("ls-files", "-z", "--others", "--ignored", f"--exclude-from={rules}")
    return patterns, len(_ignored(repo, names))


def _pattern(path):
    name = path.rstrip(" ")
    escaped = "".join("\\" + char if char in "#!*?[]\\" else char for char in name)
    return "/" + escaped + "\\ " * (len(path) - len(name))


def _target(root, path):
    name = path.removesuffix("/")
    if (any(char in name for char in "\0\r\n") or any(part.casefold() in ("", ".", "..", ".git") for part in name.split("/"))
            or os.name == "nt" and ("\\" in name or ":" in name)):
        return None
    file = root / name
    if any(ledger.is_link(root / parent) for parent in Path(name).parents if parent != Path(".")):
        return None
    if path.endswith("/"):
        return name + "/"
    if not ledger.is_link(file) and file.is_dir():
        return None
    return name


def _tests(root, path):
    yield path
    if path.endswith("/"):
        for folder, dirs, names in os.walk(root / path):
            links = [name for name in dirs if ledger.is_link(Path(folder) / name)]
            dirs[:] = [name for name in dirs if name not in links]
            for name in names + links:
                yield (Path(folder) / name).relative_to(root).as_posix()


def add(repo, paths):
    skipped = []
    with _edit(repo) as (file, raw, block):
        old = block[1]
        head = repo.head()
        tracked = set(repo.paths("ls-files", "-z"))
        if head:
            tracked.update(repo.paths("ls-tree", "-r", "-z", "--name-only", head))
        ignore_case = repo.run("config", "--bool", "core.ignorecase").stdout.strip() == b"true"
        if ignore_case:
            tracked = {device_grants.same_name(name) for name in tracked}
        folders = {parent.as_posix() for name in tracked for parent in Path(name).parents}
        checks = {}
        for path in dict.fromkeys(paths):
            target = _target(repo.root, path)
            if target is None:
                skipped.append(dict(path=path, reason="invalid", message="This name cannot be added to Never sync."))
                continue
            name = target.removesuffix("/")
            key = device_grants.same_name(name) if ignore_case else name
            if key in tracked or key in folders or any(parent.as_posix() in tracked for parent in Path(key).parents):
                skipped.append(dict(path=path, reason="tracked", message=TRACKED))
                continue
            checks[_pattern(target)] = (path, list(_tests(repo.root, target)))
        added = sorted(checks.keys() - set(old))
        new = set(added)
        if added:
            memory_store._atomic_write(file, _render(block, old + added))
        try:
            ignored = _ignored(repo, {name for _, names in checks.values() for name in names})
            keep = []
            for pattern, (path, names) in checks.items():
                if all(name in ignored for name in names):
                    if pattern in new:
                        keep.append(pattern)
                else:
                    skipped.append(dict(path=path, reason="overridden", message=OVERRIDDEN))
            if len(keep) != len(added):
                if keep:
                    memory_store._atomic_write(file, _render(block, old + keep))
                else:
                    _restore(file, raw)
        except BaseException:
            if added:
                _restore(file, raw)
            raise
    return dict(status="ok", patterns=keep, skipped=skipped)


def _restore(file, raw):
    if raw is None:
        file.unlink(missing_ok=True)
    else:
        memory_store._atomic_write(file, raw)


def remove(repo, patterns):
    with _edit(repo) as (file, _, block):
        existing = set(block[1])
        removed = [pattern for pattern in dict.fromkeys(patterns) if pattern in existing]
        if removed:
            keep = existing - set(removed)
            memory_store._atomic_write(file, _render(block, [pattern for pattern in block[1] if pattern in keep]))
    return dict(status="ok", patterns=removed)
