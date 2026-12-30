"""Upgrade an AIKB 1.x folder to 2.0 in the same Git repository, and go back.

The upgrade is one ordinary commit. It is built inside the Git folder, without touching the person's files, and uploaded
without force. Only then is the folder brought up to it, by the same code that places a sync's changes. So:
- until the upload succeeds, nothing the person sees has changed;
- after it, a crash is finished by doing the same work again;
- a second computer that finds the remote upgraded just takes that commit. There is never a second upgrade.

Notes are never rewritten. Going back is also a new commit, so other computers follow it with an ordinary pull.
"""
from contextlib import contextmanager, suppress
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import subprocess
import sys

from aikb_app import convert, device_grants, filelock, meld, memory_store, note_dates, platform_dirs, record_sync
from aikb_app.legacy_guard import install as guard
from aikb_app.legacy_guard.source import SOURCE as GUARD_SOURCE
from aikb_app.record_sync import ATTRIBUTES, MARKER, STORE_MARKER, Stop
from aikb_app.storage import ledger, records

JOURNAL, PLACING, LOCK, INDEX = "aikb-upgrade.json", "aikb-upgrade-files.json", "aikb-upgrade.lock", "aikb-upgrade.index"

WORDS = {
    "ready": "Ready to upgrade.",
    "ready_to_join": "Another computer has already upgraded this AIKB. This one can join it.",
    "ready_to_go_back": "Ready to go back to AIKB 1.x.",
    "ready_to_follow_back": "Another computer went back to AIKB 1.x. This one can follow.",
    "upgraded": "Your AIKB is upgraded.",
    "joined": "This computer now uses the upgraded AIKB.",
    "went_back": "This AIKB is back on 1.x.",
    "already": "This AIKB is already on 2.0.",
    "not_2": "This AIKB is not on 2.0, or it was not upgraded from 1.x.",
    "not_1x": "This folder is not an AIKB 1.x folder that can be upgraded.",
    "git_missing": "Install Git first. AIKB uses it to keep your notes safe during the upgrade.",
    "no_git_repo": "This folder is not a Git repository. Upgrading needs one, so that nothing can be lost.",
    "linked_worktree": "This folder is a linked Git worktree. Upgrade the main folder instead.",
    "records_folder": "This AIKB already has something named “_records”, which 2.0 needs. Rename yours, then try again.",
    "folder_case": "This AIKB has a folder whose name differs from “.aikb” only in capital letters. Rename it, then try again.",
    "commit_refused": "Git refused to make the commit, so nothing was changed. If you sign your commits, check that signing works, then try again.",
    "marker_in_the_way": "A file at “.aikb/workspace.json” is in the way. Move it, then try again.",
    "unsupported_tools": "Some 1.x tools here were changed in a way AIKB does not recognise, so it cannot lock them safely. Nothing was changed.",
    "diverged": "This computer and the remote both have new changes. Sync with AIKB 1.x first, then try again.",
    "sync_first": "Sync this computer first, then try again.",
    "finish_files": "The upgrade needs to change these files, and you have unsaved changes in them. Commit or undo them in Git, then try again.",
    "not_private": "AIKB could not confirm that the remote is private, so nothing was uploaded or changed.",
    "disk_full": "There is not enough free space for the backup.",
    "backup_failed": "The backup could not be made or checked, so nothing was changed.",
    "changed": "Something changed since you looked. Check the preview again.",
    "push_refused": "The upload was refused, so nothing was changed. If the repository's main branch is protected, allow yourself to push to it. A Git hook on this computer can also refuse it. Then try again.",
    "unsure": "The connection dropped during the upload. Your folder is unchanged. AIKB will check again when you are online.",
    "unfinished": "AIKB started this and has not finished it yet. Nothing is lost.",
    "not_upgraded": "The earlier attempt did not go through. Nothing was changed.",
    "running": "An upgrade is already running.",
}


def _answer(status, **more):
    if status == "git_missing":
        more["install"] = sys.platform == "darwin"  # AIKB can open Apple's installer
    return dict(more, status=status, message=more.get("message") or WORDS.get(status) or record_sync.WORDS.get(status) or record_sync.WORDS["git_unavailable"])


def _guarded(work):
    """Turn every expected failure into a status with a plain message."""
    def run(*args, **more):
        try:
            return work(*args, **more)
        except Stop as stop:
            return _answer(stop.status, **stop.more)
        except platform_dirs.WorkspaceChanged as exc:
            return _answer("error", message=str(exc))
        except memory_store.Unavailable as exc:
            return dict(status=str(exc), message=memory_store.WORDS.get(str(exc), str(exc)))
        except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
            return _answer("git_unavailable")
    run.__doc__ = work.__doc__
    return run


def pending(root):
    """Whether an upgrade was cut short. Cheap: it runs no program. Check it before the folder's format."""
    return os.path.lexists(Path(root) / ".git" / JOURNAL)


# Looking

def _repo(root):
    if not filelock.git_executable():
        raise Stop("git_missing")
    if not os.path.lexists(root / ".git"):
        raise Stop("no_git_repo")
    if not (root / ".git").is_dir():
        raise Stop("linked_worktree")
    repo = record_sync._Repo(root)
    if not repo.branch():
        raise Stop("no_branch")
    repo.check_free()
    if repo.paths("ls-files", "-u", "-z"):
        raise Stop("git_busy")
    if not repo.head():
        raise Stop("no_git_repo")
    if repo.text("rev-parse", "--is-shallow-repository") == "true":
        raise Stop("shallow")
    return repo


def _remote(repo, remote):
    """(remote name or None, its branch, its commit or None). None means this AIKB lives on this computer only."""
    names = repo.text("remote").splitlines()
    if not names:
        return None, None, None
    if remote not in names:
        raise Stop("git_unavailable")
    branch = record_sync._upstream(repo, remote, repo.branch().removeprefix("refs/heads/"))
    return remote, branch, record_sync._fetch(repo, remote, branch)


def _is_2(repo, commit):
    return record_sync._format(repo.file(commit, MARKER) or b"") == 3


def _check_upgraded(repo, commit):
    """The same checks as sync makes before it takes anything from a remote."""
    workspace = ledger.workspace_in(repo.file(commit, STORE_MARKER) or b"")
    if not workspace:
        raise Stop("remote_not_ready")
    store = type("Store", (), {"index": type("Index", (), {"workspace": workspace})})
    record_sync._check_remote(repo, store, commit)


def _tools(repo, entries):
    """{path: new content} for the 1.x tools that need the lock."""
    found, problems = {}, []
    spelled = {p.lower(): p for p in entries}
    for path in [guard.RUNTIME, guard.SERVER, *guard.SCRIPTS, *guard.MODULES, *guard.SHELL]:
        mode, blob = entries.get(path, (None, None))
        if not mode:
            if path.lower() in spelled:  # a Mac or Windows would run it, but the lock would miss it
                problems.append(spelled[path.lower()])
            continue
        try:
            if mode in (record_sync.LINK, record_sync.SUBMODULE):
                raise guard.Unsupported("is a link")
            now = repo.out("cat-file", "blob", os.fsdecode(blob)).decode("utf-8")
            plain = guard.BLOCK_RE.sub("", now)
            if guard.BEGIN in plain:
                raise guard.Unsupported("damaged lock")
            wanted = guard.guarded(path, plain)
        except (guard.Unsupported, SyntaxError, UnicodeError):
            problems.append(path)
            continue
        if wanted != now:
            found[path] = wanted.encode("utf-8")
    if problems:
        raise Stop("unsupported_tools", files=problems)
    return found


def _upgrade_files(repo, parent, workspace):
    entries = repo.entries("ls-tree", "-r", "-z", parent)
    files = _tools(repo, entries)
    files[guard.GUARD_REL] = GUARD_SOURCE.encode("utf-8")
    files[ATTRIBUTES] = convert._merge_gitattributes(repo.file(parent, ATTRIBUTES))
    files[STORE_MARKER] = ledger.workspace_file(workspace)
    with suppress(OSError):  # a clone without its history has no days to read, and is no reason to stop. Sync looks again
        files[note_dates.FILE] = note_dates.capture(repo.root, parent, repo.file(parent, note_dates.FILE)) or None
    old = {}
    with suppress(ValueError):
        old = json.loads(repo.file(parent, MARKER) or b"{}")
    old = old if isinstance(old, dict) else {}
    files[MARKER] = (json.dumps({**old, "format_version": 3, "workspace_id": workspace, "migrated_from_format": 1,
                                 "upgrade_base": parent}, indent=2) + "\n").encode()
    return {p: raw for p, raw in files.items() if repo.file(parent, p) != raw}


def _back_files(repo, parent):
    """The upgrade's own changes, reversed on top of whatever the notes and tools are now."""
    entries = repo.entries("ls-tree", "-r", "-z", parent)
    base = json.loads(repo.file(parent, MARKER))["upgrade_base"]
    if not repo.head(base) or not repo.contains(parent, base):
        raise Stop("not_2")
    theirs = repo.entries("ls-tree", "-r", "-z", base)
    files = {p: None for p in entries if p.startswith(ledger.DIR + "/") and p not in theirs}
    for path in [guard.RUNTIME, guard.SERVER, *guard.SCRIPTS, *guard.MODULES, *guard.SHELL]:
        raw = repo.file(parent, path)
        if raw and guard.BEGIN.encode() in raw and guard.BEGIN.encode() not in (repo.file(base, path) or b""):
            files[path] = guard.BLOCK_RE.sub("", raw.decode("utf-8")).encode("utf-8")
    for path in (MARKER, guard.GUARD_REL, note_dates.FILE):
        files[path] = repo.file(base, path)
    now, line = repo.file(parent, ATTRIBUTES), ledger.ATTRIBUTES.encode().strip()
    before = repo.file(base, ATTRIBUTES)
    if now is not None and line not in (before or b"").splitlines():
        kept = b"".join(row for row in now.splitlines(keepends=True) if row.strip() != line)
        files[ATTRIBUTES] = before if before is not None and kept.split() == before.split() else kept if kept.strip() else None
    return {p: raw for p, raw in files.items() if repo.file(parent, p) != raw}


def _in_the_way(repo, paths):
    """Files the upgrade would change that hold unsaved work, and how many others do."""
    rows, dirty = repo.out("--no-optional-locks", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames").split(b"\0"), set()
    for row in filter(None, rows):
        dirty.add(os.fsdecode(row[3:]))
    dirty |= {p for p in paths if repo.head() and not repo.file("HEAD", p) and os.path.lexists(repo.root / p)}  # ignored ones too
    # Progress arriving with an upgrade is appended beside whatever is already here.
    return sorted(p for p in dirty & set(paths) if not meld.is_log(p)), len(dirty - set(paths))


def _names(repo, commit):
    """Names in the repository that 2.0 needs for itself, or that Mac and Windows would confuse with its own."""
    paths = list(repo.entries("ls-tree", "-r", "-z", commit))
    tops = {p.partition("/")[0] for p in paths}
    for status, found in (("records_folder", {t for t in tops if device_grants.same_name(t) == ledger.DIR}),
                          ("folder_case", {t for t in tops if device_grants.same_name(t) == ".aikb" != t}),
                          ("device_grants_in_git", {p for p in paths if device_grants.is_grants(p)})):
        if found:
            raise Stop(status, files=sorted(found))


def _plan(root, remote, safety, back, sign=False):
    if pending(root):
        raise Stop("unfinished")
    if back != memory_store.is_format3(root):
        raise Stop("not_2" if back else "already")
    repo = _repo(root)
    head = repo.head()
    if back:
        check_current = not sign  # run() has already checked under the operation lock
        marker = json.loads((root / MARKER).read_bytes())
        if marker.get("migrated_from_format") != 1 or not marker.get("upgrade_base"):
            raise Stop("not_2")
        record_sync._recall(root, check_current=check_current)  # a computer that has not read its records yet does so now
        store = memory_store._store(root)
        if not hasattr(store, "index"):
            raise memory_store.Unavailable("records_folder_unavailable")
        if memory_store.unfinished(root, check_current=check_current):
            raise Stop("sync_first")
        unsynced = len(record_sync._ours(repo, store))
    else:
        names = {p.name.lower(): p.name for p in root.iterdir()}
        if ledger.DIR in names:
            raise Stop("records_folder", files=[names[ledger.DIR]])
        if record_sync._format(repo.file("HEAD", MARKER) or b'{"format_version": 1}') != 1:
            raise Stop("not_1x")
        if os.path.lexists(root / MARKER) and repo.file("HEAD", MARKER) is None:
            raise Stop("marker_in_the_way")
    name, branch, theirs = _remote(repo, remote)
    plan = dict(remote=name, branch=branch, ref=repo.branch(), head=head, theirs=theirs, follow=bool(theirs) and _is_2(repo, theirs) != back,
                unsynced=unsynced if back else 0)
    if plan["follow"]:
        base = repo.run("merge-base", head, theirs).stdout.decode().strip()
        if not base:
            raise Stop("unrelated")
        if not back:
            _check_upgraded(repo, theirs)
            _names(repo, head)
        if back and not repo.contains(theirs, head):
            # Work here that the other computer never saw. Return this folder to 1.x by itself, then take theirs.
            files = _back_files(repo, head)
            plan.update(target=_build(repo, head, files, "Return to AIKB 1.x", sign), then=theirs,
                        paths=sorted({*files, *repo.changes(base, theirs)}))
        else:
            plan.update(target=theirs, paths=sorted(repo.changes(base, theirs)))
    else:
        if theirs and record_sync._format(repo.file(theirs, MARKER) or b'{"format_version": 1}') != (3 if back else 1):
            raise Stop("remote_not_ready")
        if theirs and not repo.contains(head, theirs) and (back or not repo.contains(theirs, head)):
            raise Stop("sync_first" if back else "diverged")
        parent = theirs if theirs and repo.contains(theirs, head) else head
        if not back:
            _names(repo, parent)
        files = _back_files(repo, parent) if back else _upgrade_files(repo, parent, records.new_id())
        plan["target"] = _build(repo, parent, files, "Return to AIKB 1.x" if back else f"Upgrade AIKB to 2.0\n\nThe last AIKB 1.x version is {parent}", sign)
        plan["paths"] = sorted({*files, *repo.changes(head, parent)})
        hidden = [] if back else repo.paths("--no-literal-pathspecs", "check-ignore", "--no-index", "-z", "--stdin", data=b"\0".join(
            map(os.fsencode, (MARKER, STORE_MARKER, guard.GUARD_REL, f"{ledger.DIR}/{records.new_id()}{ledger.EXT}"))))
        if hidden:
            raise Stop("ignored_records", files=hidden)
        if name:
            plan["warning"] = _private(safety)
        plan["unsent"] = int(repo.text("rev-list", "--count", f"{theirs}..{head}" if theirs else head)) if name else 0
    blocked, plan["unsaved"] = _in_the_way(repo, plan["paths"])
    if blocked:
        raise Stop("finish_files", files=blocked)
    record_sync._merge(repo, None, plan["ref"], plan["target"], lambda phase: None, look=True)  # it must fit before anything happens
    plan["confirmation"] = hashlib.sha256(json.dumps([back, plan["follow"], head, theirs, plan["ref"], [p for p in plan["paths"] if p != note_dates.FILE]]).encode()).hexdigest()
    return repo, plan


def _unreviewed(root):
    """How many suggestions nobody decided on in 1.x. They are counted, never read into 2.0."""
    count = 0
    with suppress(OSError):
        for file in list((root / "_runtime/candidates").glob("*.yaml")):
            with suppress(OSError):
                info = file.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > 5_000_000:
                    continue
                raw = file.read_bytes()
                item = re.search(rb"^( *)- ", raw, re.M)  # deeper lines are the words of a suggestion
                if item:
                    count += len(re.findall(rb"^" + item[1] + rb"(?:- |  )status:[ \t]*[\"']?queued[\"']?[ \t]*(?:#.*)?\r?$", raw, re.M))
    return count


def _show(plan, back):
    status = {(0, 0): "ready", (0, 1): "ready_to_join", (1, 0): "ready_to_go_back", (1, 1): "ready_to_follow_back"}[back, plan["follow"]]
    return _answer(status, confirmation=plan["confirmation"], files=plan["paths"], unsaved_elsewhere=plan["unsaved"],
                   commits_to_upload=plan.get("unsent", 0), remote=plan["remote"], warning=plan.get("warning"), backup_folder=str(backups()))


@_guarded
def preview(root, remote="origin", *, safety, back=False):
    """What an upgrade (or going back) would do here. Changes none of the person's notes, and uploads nothing."""
    root = Path(root).resolve()
    return dict(_show(_plan(root, remote, safety, back)[1], back), unreviewed=0 if back else _unreviewed(root))


# Doing

def backups():
    return platform_dirs.state_dir() / "backups"


def _backup(repo, commits):
    """The whole Git history in one checked file, outside the workspace. Any Git can clone it."""
    sizes = dict(row.split(": ") for row in repo.text("count-objects", "-v").splitlines() if ": " in row)
    need = 1024 * (int(sizes.get("size", 0)) + int(sizes.get("size-pack", 0))) * 5 // 4 + (20 << 20)
    folder = backups()
    folder.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(folder).free < need:
        raise Stop("disk_full")
    file = folder / f"aikb-{dt.datetime.now():%Y-%m-%d-%H%M%S}-{commits[0][:8]}-{os.urandom(3).hex()}.bundle"
    part = file.with_suffix(".part")
    try:
        made = repo.run("bundle", "create", str(part), "HEAD", "--all", timeout=1800)
        checked = made.returncode or repo.run("bundle", "verify", str(part), timeout=1800).returncode
        if checked or commits[0].encode() not in repo.out("bundle", "list-heads", str(part)):
            raise Stop("backup_failed")
        os.chmod(part, 0o600)
        os.replace(part, file)
    finally:
        with suppress(OSError):
            part.unlink()
    return str(file)


def _build(repo, parent, files, message, sign):
    """A commit on top of `parent` with these files changed. Touches neither the person's files nor their index."""
    index = repo.dir / INDEX
    env = {"GIT_INDEX_FILE": str(index)}
    entries = repo.entries("ls-tree", "-r", "-z", parent)
    rows = {}
    for path, raw in files.items():
        blob = None if raw is None else repo.out("hash-object", "-w", "--stdin", data=raw).strip()
        rows[path] = None if raw is None else (entries.get(path, (b"100644",))[0], blob)
    try:
        index.unlink(missing_ok=True)
        repo.out("read-tree", parent, env=env)
        repo.out("update-index", "-z", "--index-info", data=record_sync._index_info(rows), env=env)
        tree = repo.out("write-tree", env=env).decode().strip()
    finally:
        index.unlink(missing_ok=True)
    signing = ["-S"] if sign and repo.run("config", "--bool", "commit.gpgsign").stdout.strip() == b"true" else []
    done = repo.run("commit-tree", *signing, "-p", parent, "-m", message, tree, timeout=120)
    if done.returncode:
        raise Stop("commit_refused")
    commit = done.stdout.decode().strip()
    if set(repo.changes(parent, commit)) != set(files):
        raise Stop("git_unavailable")
    return commit


def _export(root):
    """The memories as text the person can read, because 1.x cannot."""
    scopes = memory_store.known_scopes(root, check_current=False)
    answer = memory_store.recall(root, scopes, check_current=False)
    found = {}
    for m in answer["memories"]:
        found.setdefault("/".join(filter(None, (m["domain"], m["project"]))), []).append("- " + m["value"].replace("\n", "\n  "))
    if not found and answer["complete"]:
        return None
    lines = ["# Memories from AIKB 2.0", ""]
    if not answer["complete"]:
        lines += ["Some memories could not be read, so they are missing here. They are still in the backup and in your Git history.", ""]
    for scope, rows in sorted(found.items()):
        lines += [f"## {scope}", "", *rows, ""]
    file = backups() / f"aikb-memories-{dt.datetime.now():%Y-%m-%d-%H%M%S}-{os.urandom(3).hex()}.md"
    file.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_file(file, "\n".join(lines).encode("utf-8"))
    os.chmod(file, 0o600)
    return str(file)


def _write(journal, data):
    part = journal.with_suffix(".part")
    part.unlink(missing_ok=True)
    ledger.write_file(part, json.dumps(data).encode())
    os.replace(part, journal)
    ledger.sync_dir(journal.parent)


def _finish(root, repo, data, step):
    """Bring the folder up to the uploaded commit. Safe to repeat."""
    ref, place = data["ref"], repo.dir / PLACING
    if repo.branch() != ref:
        raise Stop("branch_moved")
    record_sync._recover(repo, place, ref, step)
    if not repo.contains(repo.head(), data["target"]):
        record_sync._merge(repo, place, ref, data["target"], step)
    if data.get("then") and not repo.contains(repo.head(), data["then"]):
        try:
            record_sync._merge(repo, place, ref, data["then"], step)
        except Stop as stop:
            if stop.status != "notes_conflict":
                raise
            # The person's own notes disagree. This folder is on 1.x now, and syncing there settles it.
    if data["back"]:
        _clear_records(root, repo)
    elif not memory_store._workspace_id(root):
        raise Stop("remote_not_ready")
    with memory_store._stores_lock:
        for key in [k for k in memory_store._stores if k[0] == root]:
            memory_store._stores.pop(key)
    step("placed")
    (repo.dir / JOURNAL).unlink(missing_ok=True)
    return _answer("went_back" if data["back"] else "joined" if data["follow"] else "upgraded", backup=data.get("backup"), export=data.get("export"),
                   remote=data.get("remote"))


def _clear_records(root, repo):
    """2.0 looks for this folder. What is left of it, such as a damaged file, goes to the backups. The person's own files stay."""
    folder = root / ledger.DIR
    if ledger.is_link(folder) or not folder.is_dir():  # nothing outside the AIKB is moved
        return
    mine = set(repo.paths("ls-files", "-z", "--", ledger.DIR))
    left = [p for p in folder.rglob("*") if p.is_file() and p.relative_to(root).as_posix() not in mine]
    if left:
        to = backups() / f"aikb-records-{dt.datetime.now():%Y-%m-%d-%H%M%S}-{os.urandom(3).hex()}"
        for file in left:
            place = to / file.relative_to(folder)
            place.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(file, place)
    for path in sorted((p for p in folder.rglob("*") if p.is_dir()), reverse=True) + [folder]:
        with suppress(OSError):
            os.rmdir(path)


def _finish_or_wait(root, repo, data, step):
    """Once uploaded, there is no way but forward. Say what is in the way, and keep the journal."""
    try:
        return _finish(root, repo, data, step)
    except Stop as stop:
        found = _answer(stop.status, **stop.more)
        return dict(found, status="unfinished", why=stop.status, message=f"{WORDS['unfinished']} {found['message']}")


def _private(safety):
    """The warning to show about who may read the repository, if any."""
    found = safety()
    if not found.get("allowed"):
        if found.get("organization"):
            raise Stop("organization", message=found["message"], organization=found["organization"])
        raise Stop("not_private", **({"message": f"{found['message']} Nothing was uploaded or changed."} if found.get("message") else {}))
    return found.get("warning")


def lock_path(root, git_dir):
    if os.name != "nt":
        return git_dir / LOCK
    # An open file inside the workspace prevents Windows from renaming it.
    info = root.stat()
    path = platform_dirs.state_dir() / "upgrade-locks" / f"{info.st_dev}-{info.st_ino}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


@contextmanager
def operation_lock(file, busy="running"):
    with file.open("a+b") as lock:
        try:
            filelock.lock_nb(lock.fileno())
        except filelock.LockHeld:
            raise Stop(busy) from None
        try:
            yield
        finally:
            filelock.unlock(lock.fileno())


def _locked(file, work, busy="running"):
    with operation_lock(file, busy):
        return work()


@_guarded
def run(root, confirmation, remote="origin", *, safety, back=False, step=lambda phase: None):
    """Upgrade, join another computer's upgrade, or go back: whatever `preview` showed with this confirmation."""
    root = Path(root).resolve()

    def work():
        platform_dirs.require_save(root)
        repo, plan = _plan(root, remote, safety, back, sign=True)
        if not confirmation or confirmation != plan["confirmation"]:
            raise Stop("changed")
        if plan["unsynced"]:  # so the backup and the history have every memory
            store = memory_store._store(root)
            with memory_store._app_lock(store.local, wait=True):
                record_sync._commit(repo, store)
            repo, plan = _plan(root, remote, safety, back, sign=True)
        journal = repo.dir / JOURNAL
        data = dict(back=back, follow=plan["follow"], ref=plan["ref"], remote=plan["remote"], branch=plan["branch"], uploaded=True,
                    target=plan["target"], then=plan.get("then"))

        def begin():
            """From here on no memory is saved until this is finished, so none can miss the text file and the backup."""
            _write(journal, data)
            if back:
                store = memory_store._store(root)
                with memory_store._app_lock(store.local, wait=True):
                    late = record_sync._ours(repo, store) or memory_store._prepared(store.local)
                if late:
                    journal.unlink()
                    raise Stop("changed")
            step("journaled")
        if back:
            data["export"] = _export(root)
        data["backup"] = _backup(repo, [plan["head"]])
        step("backed_up")
        if plan["follow"]:
            begin()
            return _finish_or_wait(root, repo, data, step)
        target = data["target"]
        if plan["remote"]:
            data["uploaded"] = False
        begin()
        if plan["remote"]:
            try:
                _private(safety)
            except Stop:
                journal.unlink()
                raise
            sent = repo.run("push", "-q", plan["remote"], f"{target}:refs/heads/{plan['branch']}", timeout=600)
            step("sent")
            if sent.returncode:
                listed = repo.run("ls-remote", plan["remote"], f"refs/heads/{plan['branch']}", timeout=120)
                now = listed.stdout.decode().split()[:1]
                if listed.returncode:
                    raise Stop("unsure")
                if now != [target]:
                    journal.unlink()
                    raise Stop("push_refused" if now == ([plan["theirs"]] if plan["theirs"] else []) else "changed")
            data["uploaded"] = True
            _write(journal, data)
            step("uploaded")
        return _finish_or_wait(root, repo, data, step)

    repo = _repo(root)
    if back and memory_store.is_format3(root) and not pending(root):
        sync = memory_store._store(root).local / "sync.lock"
        return _locked(lock_path(root, repo.dir), lambda: _locked(sync, work, "sync_running"))
    return _locked(lock_path(root, repo.dir), work)


@_guarded
def resume(root, *, step=lambda phase: None):
    """Finish an upgrade that was cut short, or forget it if it never reached the remote."""
    root = Path(root).resolve()
    if not pending(root):
        return _answer("already" if memory_store.is_format3(root) else "not_upgraded")
    repo = record_sync._Repo(root)

    def work():
        platform_dirs.require_save(root)
        journal = repo.dir / JOURNAL
        try:
            data = json.loads(journal.read_bytes())
            target = data["target"]
        except FileNotFoundError:
            return _answer("already" if memory_store.is_format3(root) else "not_upgraded")
        except (ValueError, KeyError, TypeError):
            target = None
        if not target or not repo.head(target):
            # The note about it is damaged. Finish any files that were being placed, then look at the folder as it is.
            record_sync._recover(repo, repo.dir / PLACING, repo.branch(), step)
            os.replace(journal, journal.with_suffix(".damaged"))
            return _answer("not_upgraded", message="AIKB could not read its note about the earlier attempt, so it set the note aside. Check again to go on.")
        if not data["uploaded"]:
            theirs = record_sync._fetch(repo, data["remote"], data["branch"])
            if not theirs or not repo.contains(theirs, target):
                journal.unlink()
                return _answer("not_upgraded")
            data["uploaded"] = True
            _write(journal, data)
        return _finish_or_wait(root, repo, data, step)

    return _locked(lock_path(root, repo.dir), work)
