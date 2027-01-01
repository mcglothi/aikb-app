"""Sync a workspace that stores memories as records with the person's own Git remote.

AIKB commits its own files only: new records, the workspace markers, and .gitattributes if AIKB wrote it. The
person's notes are never staged or stashed. Withdrawals take effect as soon as they are fetched, before any merge.

A merge is worked out inside the Git folder before touching the notes. Each displaced file is checked against the
version we expected, and placing the new file refuses to replace a fresh editor save. Merge hooks do not run.

One push is one ordinary, never forced, push of the branch that was checked out when the sync began.
"""
from contextlib import nullcontext, suppress
from contextvars import ContextVar
import json
import os
import signal
from pathlib import Path
import shlex
import shutil
import sqlite3
import subprocess
import time
import uuid

from aikb_app import archive, device_grants, filelock, meld, memory_store, messages, note_dates, note_memories, platform_dirs, scope_names
from aikb_app.storage import ledger, records

MARKER = ".aikb/workspace.json"
STORE_MARKER = f"{ledger.DIR}/{ledger.WORKSPACE}"
ATTRIBUTES = ".gitattributes"
LOCKS = ("index.lock", "HEAD.lock", "packed-refs.lock", "shallow.lock")
MOVING = "aikb-sync-moving"
BUSY = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply")
ROUNDS = 4  # another device may push between our fetch and our push

WORDS = {
    "synced": "Everything is up to date.",
    "upload_blocked": "Nothing was uploaded, because AIKB could not confirm that your repository is private. Your memories are safe on this computer.",
    "ready_to_push": "Your changes are ready. To upload them, check the box above, then sync again.",
    "push_failed": "Your repository did not accept the upload. Your memories are safe on this computer. Check that your sign-in may change that repository, then sync again.",
    "push_race": "Your other computers keep sending changes. Sync again in a moment.",
    "offline": "Your repository cannot be reached. Your memories are safe on this computer. Check your connection and sign-in, then sync again.",
    "finish_notes": "Some files changed on this computer. Select those files to save them before syncing again.",
    "notes_conflict": "The same file was changed on two computers. Nothing is lost: your version is here, and the other one is in your repository.",
    "secret_note": "A file may contain a password or key, and your settings refuse those. Leave it out, or change this under Settings.",
    "too_large": "One of these files is larger than 95 MB, which GitHub does not accept. Leave it out, or move it out of this folder.",
    "cannot_keep_both": "AIKB cannot keep both versions of these files by itself. Merge them in Git, then sync again. Your version is as you left it.",
    "merge_refused": "Git would not combine the changes from your other computers. A signing rule may have stopped it. Nothing was changed.",
    "file_in_use": "A file could not be replaced. Close the programs that use it and check that it is not read-only, then sync again.",
    "submodule": "Another computer added or removed a Git submodule, which AIKB does not handle. Merge that in Git, then sync again.",
    "same_names": "Another computer has files whose names differ only in capital letters or accents, and this one cannot hold both. Rename one there, then sync again.",
    "other_drive": "This folder and its Git data are on different drives, so AIKB cannot sync it safely. Merge the changes in Git, then sync again.",
    "old_git": "Both computers have changes, and combining them needs Git 2.38 or newer. Update Git, then sync again.",
    "hidden_files": "Another computer changed files that Git is set to hide here (sparse checkout). Merge the changes in Git, then sync again.",
    "shallow": "This folder has only part of its Git history. Run “git fetch --unshallow”, then sync again.",
    "branch_moved": "The Git branch changed during the sync. Sync again.",
    "new_branch": "Your repository has no branch with this name yet. Push it once in Git, then sync again.",
    "ignored_notes": "Your repository has files that Git ignores on this computer, and they would replace yours. Move or rename yours, then sync again.",
    "ignored_records": "Git is set to ignore AIKB's memory files, so they cannot be synced. Remove that rule from your Git ignore settings, then sync again.",
    "git_locked": "Another Git program is using this folder, or one stopped halfway. If none is running, delete the lock files listed here, then sync again.",
    "git_busy": "Git is in the middle of another operation in this folder. Finish or cancel it, then sync again.",
    "nested": "This folder is inside another Git repository. Move it somewhere else, so it can have a repository of its own.",
    "unrelated": "This folder and your repository did not start from the same AIKB. Connect an empty repository, or open a fresh copy of that one.",
    "notes_changed": "A file changed after AIKB listed it, so nothing was saved. Look at the list again.",
    "no_branch": "Git is showing an older version of this folder. Switch back to your branch in Git, then try again.",
    "commit_refused": "Git refused to save the changes. A Git hook or signing rule may have stopped it. Your files are as you left them.",
    "different_workspace": "That repository holds a different AIKB. Nothing was changed.",
    "log_names": "A file has almost the same name as a progress log of AIKB. Rename or remove it, then synchronize again.",
    "remote_not_ready": "Your repository does not hold an AIKB of this version. Upgrade it on one computer first, and update AIKB on the others.",
    "device_grants_in_git": "The file that says what your assistants may read is in Git, and it must stay on one computer. Take .aikb/grants.json out of Git, then sync again.",
    "sync_running": "A sync is already running.",
    "git_unavailable": "Git could not finish the sync. Your memories are safe on this computer. Sync again, and restart AIKB if it happens twice.",
}


class Stop(Exception):
    """Ends a sync with a status from WORDS."""
    def __init__(self, status, **more):
        super().__init__(status)
        self.status, self.more = status, more


background_git = ContextVar("background_git", default=False)


def quiet_git_env():
    if not background_git.get():
        return {}
    return dict(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="never", GIT_ASKPASS="",
                SSH_ASKPASS="", SSH_ASKPASS_REQUIRE="never", GIT_SSH_COMMAND="ssh -o BatchMode=yes",
                GH_PROMPT_DISABLED="1", GIT_NO_REPLACE_OBJECTS="1")


def sign_in_needed(done):
    return background_git.get() and any(reason in done.stderr.lower() for reason in (
        b"authentication failed", b"permission denied", b"could not read username",
        b"terminal prompts disabled", b"could not read password", b"logon failed", b"interactive authentication",
        b"invalid username or token", b"returned error: 401", b"returned error: 403"))


def _quiet_helper(value, *, windows=os.name == "nt"):
    if value in ("", "manager", "manager-core", "cache", "store"):
        return value
    if value.startswith("!"):
        with suppress(ValueError):
            words = shlex.split(value[1:], posix=not windows)
            if windows and words:
                words[0] = words[0].strip("\"'").replace("\\", "/")
            if len(words) == 3 and Path(words[0]).name.lower() in ("gh", "gh.exe") and words[1:] == ["auth", "git-credential"]:
                return "!" + shlex.join(words)
    return None


def _run_command(command, *, cwd, env, data=None, timeout=60):
    stop = background_git.get()
    cancellable = hasattr(stop, "is_set")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    with getattr(stop, "launch", nullcontext()):
        if cancellable and stop.is_set():
            raise Stop("busy")
        git = subprocess.Popen(command, cwd=cwd, env=env, stdin=subprocess.PIPE,
                               stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=flags,
                               start_new_session=cancellable and os.name != "nt")
    with git:
        try:
            deadline = time.monotonic() + timeout
            data = data or b""
            while True:
                remaining = max(0, deadline - time.monotonic())
                try:
                    out, err = git.communicate(data, timeout=min(0.1, remaining) if cancellable else remaining)
                    return subprocess.CompletedProcess(command, git.returncode, out, err)
                except subprocess.TimeoutExpired:
                    if not cancellable or stop.is_set() or time.monotonic() >= deadline:
                        raise
                    data = None
        except subprocess.TimeoutExpired:
            if cancellable and os.name != "nt":
                with suppress(ProcessLookupError):
                    os.killpg(git.pid, signal.SIGTERM)
                with suppress(subprocess.TimeoutExpired):
                    git.communicate(timeout=0.2)
                with suppress(ProcessLookupError):
                    os.killpg(git.pid, signal.SIGKILL)
            elif cancellable:
                with suppress(OSError, subprocess.SubprocessError):
                    subprocess.run(["taskkill", "/PID", str(git.pid), "/T", "/F"], capture_output=True,
                                   timeout=0.4, creationflags=flags)
                git.kill()
            else:
                git.terminate()
                try:
                    git.communicate(timeout=10)
                except subprocess.TimeoutExpired:
                    git.kill()
            raise


class _Repo:
    def __init__(self, root):
        self.root = root
        self.git = filelock.git_executable() or "git"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith("GIT_") or k.startswith(("GIT_CONFIG", "GIT_SSH", "GIT_ASKPASS", "GIT_AUTHOR", "GIT_COMMITTER"))}
        self.env.update(GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", GIT_LITERAL_PATHSPECS="1", LC_ALL="C")
        self.env.update(quiet_git_env())
        self._quiet_credentials = None
        if not self.env.get("GIT_AUTHOR_EMAIL") and self.run("config", "user.email").returncode:
            for who in ("AUTHOR", "COMMITTER"):
                self.env.update({f"GIT_{who}_NAME": "AIKB", f"GIT_{who}_EMAIL": "aikb@localhost.invalid"})
        self.dir = Path(self.text("rev-parse", "--absolute-git-dir"))
        self.shared = Path(os.path.abspath(self.root / self.text("rev-parse", "--git-common-dir")))  # differs in a linked worktree

    def run(self, *args, data=None, timeout=60, cwd=None, env=()):
        """Automatic maintenance would hold our pipes open, so it is off for these commands."""
        stop = background_git.get()
        if hasattr(stop, "is_set") and stop.is_set():
            raise Stop("busy")
        command = [self.git, "-c", "gc.auto=0", "-c", "maintenance.auto=false", *args]
        if stop:
            command[1:1] = ["-c", "credential.interactive=false",
                            "-c", "http.followRedirects=false", "-c", "protocol.ext.allow=never",
                            "-c", "fetch.recurseSubmodules=false"]
            if args[0] in ("credential", "fetch", "ls-remote", "push"):
                command[1:1] = self._credential_options()
        return _run_command(command, cwd=cwd or self.root, env={**self.env, **dict(env)}, data=data, timeout=timeout)

    def _credential_options(self):
        if self._quiet_credentials is None:
            config = self.run("config", "--null", "--get-regexp", r"^credential(\..*)?\.helper$")
            options = ["-c", "credential.helper="]
            for entry in filter(None, os.fsdecode(config.stdout).split("\0")):
                key, _, value = entry.partition("\n")
                helper = _quiet_helper(value)
                if helper is not None:
                    options.extend(("-c", f"{key}={helper}"))
            self._quiet_credentials = options
        return self._quiet_credentials

    def paths(self, *args, data=None):
        """The paths that a Git command lists with -z."""
        done = self.run(*args, data=data)
        if done.returncode not in (0, 1):  # 1 is how `check-ignore` says "none"
            raise Stop("git_unavailable")
        return [os.fsdecode(p) for p in done.stdout.split(b"\0") if p]

    def out(self, *args, data=None, **more):
        done = self.run(*args, data=data, **more)
        if done.returncode:
            raise Stop("git_unavailable")
        return done.stdout

    def text(self, *args):
        return os.fsdecode(self.out(*args)).strip()

    def head(self, ref="HEAD"):
        done = self.run("rev-parse", "-q", "--verify", ref + "^{commit}")
        return done.stdout.decode().strip() if not done.returncode else None

    def file(self, commit, path):
        done = self.run("cat-file", "blob", f"{commit}:{path}")
        return None if done.returncode else done.stdout

    def branch(self):
        """The full name of the branch that is checked out, or ""."""
        return self.run("symbolic-ref", "-q", "HEAD").stdout.decode().strip()

    def changes(self, old, new):
        """{path: (entry in old, entry in new)}, with None where there is no file."""
        rows, found = self.out("diff-tree", "-r", "-z", "--no-abbrev", "--no-renames", old, new).split(b"\0"), {}
        for about, path in zip(rows[::2], rows[1::2]):
            mode, new_mode, blob, new_blob, _ = about[1:].split()
            found[os.fsdecode(path)] = tuple(None if m == b"000000" else (m, b) for m, b in ((mode, blob), (new_mode, new_blob)))
        return found

    def entries(self, *args):
        """{path: (mode, blob)} from `ls-files -s` or `ls-tree`."""
        found = {}
        for row in self.out(*args).split(b"\0"):
            if row:
                about, _, path = row.partition(b"\t")
                parts = about.split()
                found[os.fsdecode(path)] = (parts[0], parts[2] if parts[1] in (b"blob", b"commit") else parts[1])
        return found

    def check_free(self):
        locks = {folder / name for folder in (self.dir, self.shared) for name in LOCKS if os.path.lexists(folder / name)}
        for folder in {self.dir, self.shared}:
            locks.update(folder.glob("refs/**/*.lock"))  # Git allows no branch with such a name
        if locks:
            raise Stop("git_locked", files=sorted(map(str, locks)))
        if any(os.path.lexists(self.dir / name) for name in BUSY):
            raise Stop("git_busy")

    def contains(self, commit, other):
        return self.run("merge-base", "--is-ancestor", other, commit).returncode == 0


def _format(raw):
    with suppress(ValueError, AttributeError, TypeError):
        return json.loads(raw).get("format_version")
    return None


# AIKB's own files

def _ours(repo, store):
    """AIKB's files that Git does not have yet, and whether each is staged. Missing or damaged records are never committed as such: Git still has them."""
    rows = repo.out("status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames", "--",
                    ledger.DIR, MARKER, ATTRIBUTES, note_memories.CHOICES, scope_names.FOLDER).split(b"\0")
    workspace, found = store.index.workspace, {}
    hidden = repo.paths("ls-files", "--others", "--ignored", "--exclude-standard", "-z", "--", ledger.DIR, MARKER)
    if any(p in (MARKER, STORE_MARKER) or records.NAME.fullmatch(p.rpartition("/")[2]) for p in hidden):
        raise Stop("ignored_records")
    for row in filter(None, rows):
        state, path = row[:2].decode(), os.fsdecode(row[3:])
        file = repo.root / path
        if "D" in state or ledger.is_link(file) or not file.is_file():
            continue
        if path.startswith((note_memories.CHOICES + "/", scope_names.FOLDER + "/")):
            valid = scope_names.valid if path.startswith(scope_names.FOLDER + "/") else note_memories.valid_choice
            if (state in ("??", "A ") and file.stat().st_size <= 4096
                    and not ledger.is_link(file.parent) and valid(path, file.read_bytes())):
                found[path] = state == "A "
            continue
        raw = file.read_bytes()
        if path in (ATTRIBUTES, MARKER, STORE_MARKER) and state[0] not in " ?":
            staged = repo.file("", path)
            if staged is None or staged.replace(b"\r\n", b"\n") != raw.replace(b"\r\n", b"\n"):
                continue  # the person has staged another version
        if path == ATTRIBUTES:
            before = (repo.file("HEAD", path) or b"") if repo.head() else b""
            if raw.replace(b"\r\n", b"\n").rstrip() != before.replace(b"\r\n", b"\n").rstrip() + (b"\n" if before.strip() else b"") + ledger.ATTRIBUTES.encode().rstrip():
                continue  # it holds the person's own changes
        elif path == MARKER:
            if _format(raw) != 3:
                continue
        elif path == STORE_MARKER:
            if ledger.workspace_in(raw) != workspace:
                continue
        else:
            item = records.read(file.name, raw, workspace) if records.NAME.fullmatch(file.name) else None
            if state not in ("??", "A ", "AM") or not isinstance(item, records.Item) or item.code:
                continue
        found[path] = state[0] not in " ?"
    return found


def _is_record(path):
    return path.startswith(ledger.DIR + "/") and records.NAME.fullmatch(path.rpartition("/")[2]) is not None


def _commit(repo, store):
    """Commit AIKB's new files. What the person has staged stays staged and uncommitted."""
    paths = _ours(repo, store)
    if not paths:
        return 0
    _commit_files(repo, paths, "AIKB: save memories")
    return sum(map(_is_record, paths))


def _is_log(path):
    return messages.is_mailbox(path) or meld.is_log(path)


def _commit_mailboxes(repo, result):
    """Commit the messages that agents and the person left, as 1.x does. One that seems to hold a password or key stays here."""
    folder = repo.root / messages.INBOX
    entries, held, reports_held, head = {}, 0, 0, repo.head()
    with messages._locked(repo.root, save=False):
        messages.finish_interrupted(repo.root)
        paths = [p for f in folder.glob("*.ndjson") if messages.is_mailbox(p := messages.INBOX + f.name)
                 and not messages._has_link(repo.root, f)]
        if not messages._has_link(repo.root, repo.root / meld.FOLDER):
            paths.extend(p.relative_to(repo.root).as_posix() for p in meld._paths(repo.root))
        if paths:
            ignored = set(repo.paths("--no-literal-pathspecs", "check-ignore", "-z", "--stdin", data=b"\0".join(map(os.fsencode, paths))))
            paths = sorted(set(paths) - ignored)
            if any(map(meld.is_log, ignored)):
                result["progress_ignored"] = True
        for path in paths:
            saved = repo.file(head, path) if head else None
            if meld.is_log(path):
                data, more = meld.log_to_save(repo.root, path, saved)
                reports_held += more
            else:
                data, more = messages.box_to_save(repo.root, path, saved)
                held += more
            if data is not None:
                entries[path] = (b"100644", repo.out("hash-object", "-w", "--stdin", data=data).strip())
    if held:
        result["messages_held"] = held
    if reports_held:
        result["progress_held"] = reports_held
    if entries:
        commit_exactly(repo, entries, "AIKB: save messages and progress" if any(map(meld.is_log, entries)) else "AIKB: save messages")


DATES_ASIDE = "aikb-note-dates.jsonl"  # in .git, while no commit has them


def _commit_dates(repo):
    """Commit the days on which the notes last changed, if there are new ones. They are no reason to stop a sync: if the file
    cannot be written or a hook refuses it, the next sync tries again. AIKB writes this file itself, so it keeps no hand edits."""
    file = repo.root / note_dates.FILE
    if not repo.head() or ledger.is_link(file.parent) or file.is_dir() or set(repo.paths("ls-files", "-z", "--", note_dates.FILE)) - {note_dates.FILE}:
        return
    for work in (_save_dates, _settle_dates):
        try:
            work(repo)
        except (OSError, subprocess.SubprocessError):
            pass
        except Stop as stop:
            if stop.status != "commit_refused":
                raise


def _save_dates(repo):
    aside = repo.dir / DATES_ASIDE
    saved, here = repo.file("HEAD", note_dates.FILE), note_dates.on_disk(repo.root)
    wanted = note_dates.capture(repo.root, repo.head(), saved, here, aside.read_bytes() if aside.is_file() else None)
    if note_dates.read(wanted) != note_dates.read(saved):  # what it says counts: a hook may change the spacing
        _put_aside(repo, wanted)
        note_dates.place(repo.root, wanted)  # first, because a hook may add the file from here
        commit_exactly(repo, {note_dates.FILE: (b"100644", repo.out("hash-object", "-w", "--stdin", data=wanted).strip())}, "AIKB: save note dates")
    aside.unlink(missing_ok=True)


def _put_aside(repo, raw):
    """In one step, or a crash could leave half of it."""
    fresh = repo.dir / (DATES_ASIDE + ".tmp")
    fresh.write_bytes(raw)
    os.replace(fresh, repo.dir / DATES_ASIDE)


def _settle_dates(repo):
    """Whatever happened to the file or in Git's index, both become what the last commit says. Else they would block the next merge."""
    path = ("--", note_dates.FILE)
    if repo.out("ls-files", "-v", "-z", *path)[:1] not in (b"", b"H"):  # marks that hide changes from Git
        for mark in ("--no-assume-unchanged", "--no-skip-worktree"):
            repo.run("update-index", mark, *path)
    if not repo.out("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored", *path):
        return
    if repo.entries("ls-tree", "-z", "HEAD", *path):  # Git itself puts it back, as it would for anyone: line endings, filters, mode
        repo.run("-c", f"core.hooksPath={os.devnull}", "checkout", "-q", "HEAD", *path)
        return
    repo.out("update-index", "-z", "--index-info", data=_index_info({note_dates.FILE: None}))
    here = note_dates.on_disk(repo.root)  # nothing to go back to
    if here is not None and not (repo.dir / DATES_ASIDE).exists():
        _put_aside(repo, here)
    (repo.root / note_dates.FILE).unlink(missing_ok=True)


def _commit_files(repo, paths, message):
    """Commit exactly these files of AIKB's own: {path: whether the person had staged it}."""
    listed = b"\0".join(map(os.fsencode, paths))
    spec = ("--pathspec-from-file=-", "--pathspec-file-nul")
    done = repo.run("add", *spec, data=listed).returncode or repo.run("commit", "-q", "--only", "-m", message, *spec, data=listed, timeout=120).returncode
    if done:
        ours = b"\0".join(os.fsencode(p) for p, staged in paths.items() if not staged)
        if ours and repo.head():
            repo.run("reset", "-q", *spec, data=ours)
        elif ours:
            repo.run("rm", "-q", "--cached", *spec, data=ours)
        repo.check_free()
        raise Stop("commit_refused")


def commit_exactly(repo, entries, message):
    """Commit these blobs, {path: (mode, blob) or None}, without reading the files again. Anything else that is staged stays staged."""
    index = repo.dir / "aikb-notes.index"
    env = {"GIT_INDEX_FILE": str(index)}
    before = repo.entries("ls-files", "-s", "-z")
    try:
        index.unlink(missing_ok=True)
        head = repo.head()
        repo.out("read-tree", *([head] if head else ["--empty"]), env=env)
        repo.out("update-index", "-z", "--index-info", data=_index_info(entries), env=env)
        # Staged first: after a crash here the files are simply staged, and can be saved again.
        repo.out("update-index", "-z", "--index-info", data=_index_info(entries))
        if repo.run("commit", "-q", "-m", message, env=env, timeout=120).returncode:
            repo.out("update-index", "-z", "--index-info", data=_index_info({p: before.get(p) for p in entries}))
            repo.check_free()
            raise Stop("commit_refused")
        # The person's own Git hook may have changed or added files in the commit. Their index follows, except where they had staged something.
        made, old = repo.entries("ls-tree", "-r", "-z", repo.head()), repo.entries("ls-tree", "-r", "-z", head) if head else {}
        hooked = {p: made.get(p) for p in made.keys() | old.keys() | entries.keys()
                  if made.get(p) != (entries[p] if p in entries else old.get(p)) and (p in entries or before.get(p) == old.get(p))}
        hooked = _beside(hooked, {p: e for p, e in (before | entries).items() if e})
        if hooked:
            repo.out("update-index", "-z", "--index-info", data=_index_info(hooked))
    finally:
        index.unlink(missing_ok=True)


# Merging

LINK, SUBMODULE = b"120000", b"160000"


_key = device_grants.same_name


class _Swap:
    """Replaces files of the workspace. `versions` are {path: entry} from trees, the wanted one last."""

    def __init__(self, repo, trees, versions):
        self.repo, self.wanted, self.known, self.stage = repo, versions[-1], {}, repo.dir / "aikb-sync"
        self.modes = os.name != "nt" and repo.run("config", "--bool", "core.filemode").stdout.strip() != b"false"
        self.versions = versions
        entries = [version.get(path) for version in versions for path in self.wanted]
        self.links = {p for p in self.wanted if any((v.get(p) or (b"",))[0] == SUBMODULE for v in versions)}
        if any(not v.get(p) or v[p][0] != SUBMODULE for v in versions for p in self.links):
            raise Stop("submodule")
        names = [_key(p) for p, entry in self.wanted.items() if entry]
        if len(set(names)) < len(names) and repo.run("config", "--bool", "core.ignorecase").stdout.strip() == b"true":
            raise Stop("same_names", files=[p for p, entry in self.wanted.items() if entry and names.count(_key(p)) > 1])
        self.clean()
        if any(entries):
            self.stage.mkdir()
            if os.stat(self.stage).st_dev != os.stat(repo.root).st_dev:
                raise Stop("other_drive")
        for i, (tree, version) in enumerate(zip(trees, versions)):
            self._check_out(self.stage / str(i), tree, {p: e for p, e in version.items() if e and p not in self.links})
            for path, entry in version.items():
                if entry and path not in self.links:
                    self.known.setdefault(_key(path), []).append((self._look(self.stage / str(i) / path), entry[1], i))
        self.new = self.stage / str(len(versions) - 1)
        self.wants = {p: [(self._look(self.new / p), e[1], len(versions) - 1)] for p, e in versions[-1].items() if e and p not in self.links}

    def clean(self):
        if os.path.lexists(self.stage):
            filelock.remove_tree(self.stage)
        with suppress(OSError):  # only goes when nothing waits in it
            os.rmdir(self.repo.dir / MOVING)

    def _check_out(self, folder, tree, version):
        """Git writes these files as it would in the workspace, following the rules in that tree's .gitattributes."""
        if not version:
            return
        folder.mkdir()
        env = {"GIT_DIR": str(self.repo.dir), "GIT_WORK_TREE": str(folder), "GIT_INDEX_FILE": f"{folder}.index"}
        rules = {p: e for p, e in self.repo.entries("ls-tree", "-r", "-z", tree).items()
                 if p.rpartition("/")[2] == ATTRIBUTES and e[0] not in (LINK, SUBMODULE)}
        self.repo.out("update-index", "-z", "--index-info", data=_index_info({**rules, **version}), cwd=folder, env=env)
        for paths in (rules, version.keys() - rules.keys()):
            if paths:
                self.repo.out("checkout-index", "-z", "--stdin", data=b"\0".join(map(os.fsencode, paths)) + b"\0",
                              cwd=folder, env=env, timeout=300)

    def _look(self, path):
        """What is there: None, "folder", "unreadable", or its kind and content."""
        path = archive.fs_path(path)
        try:
            if ledger.is_link(path):
                return "link", os.fsencode(os.readlink(path))
            if path.is_dir():
                return "folder"
            if not path.is_file():
                return "unreadable" if os.path.lexists(path) else None
            return "file", path.read_bytes(), self.modes and bool(path.stat().st_mode & 0o100)
        except (FileNotFoundError, NotADirectoryError):
            return None
        except OSError:
            return "unreadable"

    def _is(self, path, now, versions):
        """Whether a file is one of these versions. Other line endings are fine if Git stores the same with that version's rules."""
        def alike(look, blob, i):
            if now == look:
                return True
            if not (now[0] == look[0] == "file" and now[2] == look[2]) or now[1].replace(b"\r\n", b"\n") != look[1].replace(b"\r\n", b"\n"):
                return False
            folder = self.stage / str(i)
            return blob == self.repo.out("hash-object", "--stdin", f"--path={path}", data=now[1], cwd=folder,
                                         env={"GIT_DIR": str(self.repo.dir), "GIT_WORK_TREE": str(folder)}).strip()
        return any(alike(*version) for version in versions)

    def _state(self, path, going=(), seen=None):
        """("done" | "write" | "remove", []), or (None, what is in the way). Files whose key is in `going` will be removed first."""
        for folder in reversed(Path(path).parents[:-1]):
            now = self._look(self.repo.root / folder)
            if now is None:
                break
            if now != "folder" and _key(folder.as_posix()) in going:
                return "write" if self.wanted[path] else "done", []
            if now != "folder":
                return ("done", []) if not self.wanted[path] else (None, [folder.as_posix()])
        now, wanted = self._look(self.repo.root / path), self.wanted[path]
        if seen is not None:
            seen[path] = now
        if now is None:
            if not wanted:
                return "done", []
            return ("write", []) if any(not v.get(path) for v in self.versions) else (None, [path])  # the person deleted it
        if now == "folder":
            if not wanted:
                return "done", []
            inside = [(Path(at) / name).relative_to(self.repo.root).as_posix()
                      for at, folders, names in os.walk(self.repo.root / path)
                      for name in names + [f for f in folders if ledger.is_link(Path(at) / f)]]
            others = [p for p in inside if _key(p) not in going]
            return (None, others or [path]) if others or not going else ("write", [])
        if now == "unreadable":
            return None, [path]
        if wanted and self._is(path, now, self.wants[path]):
            return "done", []
        if self._is(path, now, self.known.get(_key(path), ())):
            return "write" if wanted else "remove", []
        return None, [path]

    def check(self, index):
        """What the person changed, or keeps where a file has to go."""
        going = {_key(p) for p, entry in self.wanted.items() if not entry}
        found = [p for path in self.wanted if path not in self.links for p in self._state(path, going)[1]]
        return sorted({*found, *self.staged(index)})

    def staged(self, index):
        return [p for p in self.wanted if index.get(p) not in [v.get(p) for v in self.versions]]

    def run(self, step, *, skip=()):
        paths = sorted(self.wanted.keys() - self.links - set(skip))
        for path in [p for p in paths if not self.wanted[p]] + [p for p in paths if self.wanted[p]]:
            step("before_file")
            seen = {}
            todo, blocked = self._state(path, seen=seen)
            if skip and blocked:
                continue
            if blocked:
                raise Stop("finish_notes", files=blocked)
            if todo == "done":
                continue
            try:
                self._change(path, todo, seen[path], step)
            except FileExistsError:
                raise Stop("finish_notes", files=[path]) from None
            except PermissionError:
                raise Stop("file_in_use", files=[path]) from None
            step("after_file")

    def _change(self, path, todo, seen, step):
        file = archive.fs_path(self.repo.root / path)
        displaced = None
        if seen is not None:
            # Outside the staging tree, so cleanup cannot delete an editor's save. After a crash, _put_back finds it here.
            folder = self.repo.dir / MOVING / uuid.uuid4().hex
            displaced = archive.fs_path(folder / path)
            displaced.parent.mkdir(parents=True)
            try:
                archive.retry_io(os.rename, file, displaced)
            except FileNotFoundError:
                raise FileExistsError(path) from None
            step("file_moved")
        try:
            if displaced is not None and self._look(displaced) != seen:
                raise FileExistsError(path)
            if todo == "write":
                new = archive.fs_path(self.new / path)
                if file.name == ATTRIBUTES and not ledger.is_link(new):
                    new = shutil.copy2(new, self.stage / f"attributes-{uuid.uuid4().hex}")
                file.parent.mkdir(parents=True, exist_ok=True)
                self._put(new, file)
            elif os.path.lexists(file):
                raise FileExistsError(path)
        except BaseException:
            if displaced is not None:
                try:
                    self._put(displaced, file)
                except OSError:
                    raise self._kept(folder, path) from None
                filelock.remove_tree(folder)
            raise
        if displaced is not None:
            if self._look(displaced) != seen:
                raise self._kept(folder, path)
            filelock.remove_tree(folder)
        if todo == "remove":
            for folder in file.parents:
                if folder in (self.repo.root, self.repo.root / ledger.DIR, self.repo.root / ".aikb"):
                    break
                try:
                    os.rmdir(folder)
                except OSError:
                    break

    @staticmethod
    def _put(source, file):
        if os.name == "nt":
            archive.retry_io(os.rename, source, file)  # Windows rename refuses to replace.
        else:
            try:
                os.link(source, file, follow_symlinks=False)
            except FileExistsError:
                raise
            except (OSError, NotImplementedError):  # no hard links on this drive
                if os.path.lexists(file):
                    raise FileExistsError(file) from None
                os.rename(source, file)
                return
            with suppress(OSError):
                os.unlink(source)

    def _kept(self, folder, path):
        kept = self.repo.dir / "aikb-sync-kept" / folder.name
        kept.parent.mkdir(exist_ok=True)
        archive.retry_io(os.rename, folder, kept)
        copy = str(kept / path)
        return Stop("finish_notes", files=[path], kept_local=copy, message=f"{path} changed while syncing. A copy was kept at {copy}.")


def _put_back(repo):
    """A crash between moving a file away and placing the new one leaves its place empty. The old one returns first."""
    for folder in sorted((repo.dir / MOVING).glob("*")):
        for file in [file for file in folder.rglob("*") if ledger.is_link(file) or not file.is_dir()]:
            place = archive.fs_path(repo.root / file.relative_to(folder))
            if not os.path.lexists(place):
                place.parent.mkdir(parents=True, exist_ok=True)
                _Swap._put(archive.fs_path(file), place)
        if any(ledger.is_link(file) or not file.is_dir() for file in folder.rglob("*")):  # its place is taken: keep it
            (repo.dir / "aikb-sync-kept").mkdir(exist_ok=True)
            archive.retry_io(os.rename, folder, repo.dir / "aikb-sync-kept" / folder.name)
        else:
            filelock.remove_tree(folder)
    with suppress(OSError):
        os.rmdir(repo.dir / MOVING)


def _index_info(version):
    rows = sorted(version.items(), key=lambda row: row[1] is not None)  # removals first
    return b"".join(b"%s %s\t%s\0" % (*(entry or (b"0", b"0" * 40)), os.fsencode(path)) for path, entry in rows)


def _beside(ours, index):
    """The entries that fit beside the rest of the index. Git drops what is in the way of a path, so a file the person staged there wins."""
    theirs = index.keys() - ours.keys()
    folders, names = {parent for p in theirs for parent in _above(p)}, set(map(_key, theirs))
    return {p: entry for p, entry in ours.items() if entry is None or _key(p) not in folders | names and not names & _above(p)}


def _apply(repo, note, ref, base, target, step, *, look=False):
    """Bring the workspace, the index and the branch from `base` to `target`. Safe to repeat after a crash at any point.
    With `look`, only check that it would work."""
    changes = repo.changes(base, target)
    # These logs can have new lines while Sync is running, so they take in changes in place.
    boxes = {p: change[1] for p, change in changes.items() if _is_log(p)}
    swap = _Swap(repo, (base, target), [{p: change[i] for p, change in changes.items() if p not in boxes} for i in (0, 1)])
    try:
        hidden = {p[2:] for p in repo.paths("ls-files", "-t", "-z") if p.startswith("S ")} & changes.keys()
        if hidden:
            raise Stop("hidden_files", files=sorted(hidden))
        blocked = swap.check(repo.entries("ls-files", "-s", "-z"))
        if blocked:
            ignored = repo.paths("--no-literal-pathspecs", "check-ignore", "-z", "--stdin", data=b"\0".join(map(os.fsencode, blocked)))
            raise Stop("ignored_notes", files=ignored) if ignored else Stop("finish_notes", files=blocked)
        for path in boxes:
            if meld.is_log(path):
                meld._check_file(repo.root, repo.root / path)
        if look:
            return
        note.write_text(json.dumps({"base": base, "target": target, "ref": ref}), encoding="utf-8")
        step("noted")
        swap.run(step)
        if boxes:
            with messages._locked(repo.root, save=False):
                messages.finish_interrupted(repo.root)
                for path in sorted(boxes):
                    step("before_mailbox")
                    if meld.is_log(path):
                        meld.take_in_log(repo.root, path, repo.file(target, path))
                    else:
                        messages.take_in_box(repo.root, path, repo.file(base, path), repo.file(target, path))
        step("before_index")
        if repo.branch() != ref or repo.head() != base:
            raise Stop("branch_moved")
        repo.check_free()
        staged = swap.staged(repo.entries("ls-files", "-s", "-z"))
        if staged:
            raise Stop("finish_notes", files=staged)
        if changes:
            ready = note.with_name(note.name + ".new")
            ready.write_text(json.dumps({"base": base, "target": target, "ref": ref, "indexed": True}), encoding="utf-8")
            os.replace(ready, note)
            step("index_next")
            repo.out("update-index", "-z", "--index-info", data=_index_info({**swap.wanted, **boxes}))
            repo.run("update-index", "-q", "--refresh")
        step("before_branch")
        if repo.run("update-ref", "-m", "AIKB: merge changes from another device", ref, target, base).returncode:
            repo.check_free()
            raise Stop("branch_moved")
        step("after_branch")
        note.unlink(missing_ok=True)
    finally:
        swap.clean()


def _recover(repo, note, ref, step, *, abandon=False):
    """Finish a merge that was cut short. If the person has moved on since, take back only what is untouched."""
    repo.check_free()
    if os.path.lexists(repo.dir / "aikb-sync"):
        filelock.remove_tree(repo.dir / "aikb-sync")
    _put_back(repo)
    try:
        found = json.loads(note.read_bytes())
        base, target = found["base"], found["target"]
        head = repo.head()
        if head == target or not all(repo.head(c) for c in (base, target)):
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError):
        note.unlink(missing_ok=True)
        return
    if head == base and found["ref"] == ref and not abandon:
        return _apply(repo, note, ref, base, target, step)
    changes, now = repo.changes(base, target), repo.entries("ls-tree", "-r", "-z", head) if head else {}
    files = [p for p in changes if not _is_log(p)]
    versions = [{p: changes[p][i] for p in files} for i in (0, 1)] + [{p: now.get(p) for p in files}]
    try:
        swap = _Swap(repo, (base, target, head), versions)
    except Stop:
        note.unlink(missing_ok=True)  # an unusual change: leave everything as it is
        return
    try:
        index = repo.entries("ls-files", "-s", "-z")
        # What the merge had put in the index and the person has not committed goes back too.
        ours = {p: was for p, (was, new) in changes.items() if found.get("indexed") and was != new and index.get(p) == new
                and (now.get(p) == was or _is_log(p) and now.get(p) != new)}
        ours = _beside(ours, index)
        if ours:
            repo.out("update-index", "-z", "--index-info", data=_index_info(ours))
            index.update(ours)
        swap.run(step, skip={p for p in changes if index.get(p) != now.get(p)} | {""})
        # Progress is append-only. Keep received reports and deletion markers even if Git moved on.
        mailboxes = sorted(p for p in changes if messages.is_mailbox(p))
        if mailboxes:  # otherwise received messages could come back after someone archives them
            with messages._locked(repo.root, save=False):
                messages.finish_interrupted(repo.root)
                for path in mailboxes:
                    old, new, at_head = (messages.box_lines(repo.file(c, path)) if c else [] for c in (base, target, head))
                    came_in = [line for line in new if line not in old and line not in at_head]
                    messages.take_in_box(repo.root, path, messages.box_bytes(came_in), b"")
        note.unlink(missing_ok=True)
    finally:
        swap.clean()


def finish_merge(repo, store):
    """Finish what an interrupted sync left, before the person's files are listed or committed.
    Where they have changed a file since, take back the rest, so that the next sync can start again."""
    note, ref = store.local / "sync-merge.json", repo.branch()
    if ref and note.exists():
        try:
            _recover(repo, note, ref, lambda phase: None)
        except Stop as stop:
            if stop.status != "finish_notes":
                raise
            _recover(repo, note, ref, lambda phase: None, abandon=True)


def _above(path):
    """The keys of the folders that hold this path."""
    parts = path.split("/")[:-1]
    return {_key("/".join(parts[:i])) for i in range(1, len(parts) + 1)}


def _keep_both(repo, base, theirs, kept):
    """A merged tree in which a file changed on both sides stays as it is here, with the other version beside it."""
    made = repo.run("-c", "merge.renames=false", "-c", "merge.directoryRenames=false", "merge-tree", "--write-tree", "-z", "--name-only",
                    "--no-messages", base, theirs, timeout=300)
    tree, *files = [os.fsdecode(p) for p in made.stdout.split(b"\0") if p] or [""]
    if made.returncode not in (0, 1) or not tree:
        raise Stop("git_unavailable")
    files = sorted(p for p in set(files) if not _joined(p)) if made.returncode else []
    ours, other = (repo.entries("ls-tree", "-r", "-z", commit) for commit in (base, theirs))
    names, put = repo.entries("ls-tree", "-r", "-z", tree), {}
    taken, folders = {_key(p): e for p, e in names.items()}, set().union(*map(_above, names))
    for path in files:
        sides = [side.get(path) for side in (ours, other)]
        if not any(sides) or any(e and e[0] not in (b"100644", b"100755") for e in sides) or path == ATTRIBUTES or path.startswith((ledger.DIR + "/", ".aikb/")):
            raise Stop("cannot_keep_both", files=files)
        put[path] = sides[0] or sides[1]  # a file removed on one side and changed on the other stays
        if all(sides):
            folder, slash, name = path.rpartition("/")
            stem, dot, end = name.rpartition(".") if "." in name[1:] else (name, "", "")
            for length in (6, 40):  # the name follows from the content, so two computers that do this at once agree
                copy = f"{folder}{slash}{stem} (other version {sides[1][1].decode()[:length]}){dot}{end}"
                if _key(copy) not in folders and taken.get(_key(copy), sides[1])[1] == sides[1][1]:
                    break
            else:
                raise Stop("cannot_keep_both", files=files)
            put[copy] = taken[_key(copy)] = sides[1]
            kept[path] = copy
    index = repo.dir / "aikb-merge.index"
    env = {"GIT_INDEX_FILE": str(index)}
    try:
        index.unlink(missing_ok=True)
        repo.out("read-tree", tree, env=env)
        repo.out("update-index", "-z", "--index-info", data=_index_info(put), env=env)
        return repo.out("write-tree", env=env).decode().strip()
    finally:
        index.unlink(missing_ok=True)


def _joined(path):
    """Files that are joined line by line when both sides changed them."""
    return path == note_dates.FILE or _is_log(path)


def _join_lines(repo, tree, base, theirs):
    """The merged tree, with each mailbox that both sides changed joined message by message, and the note dates joined too."""
    ours, other = (repo.entries("ls-tree", "-r", "-z", commit, "--", messages.INBOX, meld.FOLDER, note_dates.FILE) for commit in (base, theirs))
    paths = [p for p in sorted(ours.keys() | other.keys()) if _joined(p) and ours.get(p) != other.get(p)]
    if not paths:
        return tree
    common, put = repo.text("merge-base", base, theirs).split()[0], {}
    for path in paths:
        sides = [repo.file(commit, path) for commit in (common, base, theirs)]
        if path == note_dates.FILE:
            raw = note_dates.join(repo.root, tree, *sides[1:])
        elif meld.is_log(path):
            raw = meld.merge_logs(*sides)
        else:
            raw = messages.merge_boxes(*sides)
        put[path] = b"100644", repo.out("hash-object", "-w", "--stdin", data=raw).strip()
    index = repo.dir / "aikb-merge.index"
    env = {"GIT_INDEX_FILE": str(index)}
    try:
        index.unlink(missing_ok=True)
        repo.out("read-tree", tree, env=env)
        repo.out("update-index", "-z", "--index-info", data=_index_info(put), env=env)
        return repo.out("write-tree", env=env).decode().strip()
    finally:
        index.unlink(missing_ok=True)


def _merge(repo, note, ref, theirs, step, *, look=False, kept=None):
    """With `kept`, a dict to fill, a file that was changed on both sides is kept twice. Otherwise that stops the merge."""
    repo.check_free()
    base = repo.head()
    if not base:
        raise Stop("unrelated")
    _check_log_names(repo, base)  # exactly what is merged
    if repo.run("merge-base", base, theirs).returncode:
        raise Stop("shallow" if repo.text("rev-parse", "--is-shallow-repository") == "true" else "unrelated")
    if repo.run("config", "--bool", "merge.verifySignatures").stdout.strip() == b"true" and repo.run("verify-commit", theirs).returncode:
        raise Stop("merge_refused")
    if repo.paths("ls-files", "-u", "-z"):
        raise Stop("git_busy")
    target = theirs
    if not repo.contains(theirs, base):
        made = repo.run("merge-tree", "--write-tree", "-z", "--name-only", "--no-messages", base, theirs, timeout=300)
        tree, *files = [os.fsdecode(p) for p in made.stdout.split(b"\0") if p] or [""]
        notes = sorted({p for p in files if not _joined(p)})
        if made.returncode == 1 and files:
            if notes and kept is None:
                raise Stop("notes_conflict", files=notes)
            if notes:
                tree = _keep_both(repo, base, theirs, kept)
        elif made.returncode:
            raise Stop("old_git" if made.returncode == 129 else "git_unavailable")
        tree = _join_lines(repo, tree, base, theirs)
        sign = ["-S"] if not look and repo.run("config", "--bool", "commit.gpgsign").stdout.strip() == b"true" else []
        done = repo.run("commit-tree", *sign, "-p", base, "-p", theirs, "-m", "AIKB: merge changes from another device", tree, timeout=120)
        if done.returncode:
            raise Stop("merge_refused")
        target = done.stdout.decode().strip()
    if look:
        return _apply(repo, note, ref, base, target, step, look=True)
    step("merging")
    _apply(repo, note, ref, base, target, step)
    step("merged")


# The remote

def _upstream(repo, remote, branch):
    """The remote's name for this branch, which need not be the same."""
    if repo.run("config", f"branch.{branch}.remote").stdout.decode().strip() == remote:
        merge = repo.run("config", f"branch.{branch}.merge").stdout.decode().strip()
        name = merge.removeprefix("refs/heads/")
        if name and not name.startswith("refs/"):
            return name
    return branch


def _fetch(repo, remote, branch, source=None):
    """The remote branch's commit, or None if the remote is empty."""
    tracking = f"refs/remotes/{remote}/{branch}"
    source = source or remote
    fetched = repo.run("fetch", "-q", "--no-tags", source, f"+refs/heads/{branch}:{tracking}", timeout=300)
    if fetched.returncode == 0:
        return repo.text("rev-parse", tracking + "^{commit}")
    if sign_in_needed(fetched):
        raise Stop("sign_in_needed")
    listed = repo.run("ls-remote", "--heads", source, timeout=120)
    if sign_in_needed(listed):
        raise Stop("sign_in_needed")
    if listed.returncode:
        raise Stop("offline")
    repo.check_free()
    if f"refs/heads/{branch}".encode() in listed.stdout.split():
        raise Stop("git_unavailable")
    if listed.stdout.strip():
        raise Stop("new_branch")
    return None


def _private_tip(repo, remote, branch, old, tip, safety):
    """Remember which destination was verified and which version it accepted."""
    from aikb_app import auto_sync, app_settings

    if len(safety.get("urls", ())) != 1:
        return
    with suppress(Stop, OSError, ValueError, subprocess.SubprocessError):
        connection, url = auto_sync._connection(repo, remote)
        if (safety.get("urls") != [url] or connection["address"] != connection["fetch_address"]
                or connection["destination_branch"] != branch):
            return
        state = auto_sync._state_file(repo.root)
        if not state:
            return
        if not safety.get("allowed"):
            with app_settings.edit_local_state(state) as saved:
                if saved.get("private_tip", {}).get("connection") == connection:
                    saved.pop("private_tip", None)
            return
        tracking = f"refs/remotes/{remote}/{branch}"
        if old != tip and repo.head(tracking) == old:
            repo.run("update-ref", tracking, tip, old or "0" * len(tip))
        with app_settings.edit_local_state(state) as saved:
            saved["private_tip"] = dict(connection=connection, tip=tip)


def safe_in_private_copy(repo, remote):
    from aikb_app import auto_sync

    try:
        receipt = auto_sync._settings(auto_sync._state_file(repo.root)).get("private_tip")
        if not receipt:
            return False
        connection, _ = auto_sync._connection(repo, remote)
        tip = receipt["tip"]
        branch = connection["destination_branch"]
        return (connection == receipt["connection"]
                and tip == repo.head() == repo.head(f"refs/remotes/{remote}/{branch}")
                and not memory_store._prepared(memory_store.local_dir(repo.root))
                and not any(row.startswith("S ") or row[:1].islower() for row in repo.paths("ls-files", "-v", "-z"))
                and not repo.paths("ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--", ledger.DIR, MARKER)
                and not repo.out("status", "--porcelain=v1", "-z", "--untracked-files=all")
                and tip == repo.head())
    except (Stop, OSError, ValueError, subprocess.SubprocessError, memory_store.Unavailable):
        return False


def _check_log_names(repo, commit):
    """Mac and Windows take names that only differ in case for one file, so such a file would mix with the log of an assistant."""
    odd = [p for p in repo.paths("ls-tree", "-r", "-z", "--name-only", commit) if p != _key(p) and meld.is_log(_key(p))]
    if odd:
        raise Stop("log_names", files=odd)


def _check_remote(repo, store, theirs):
    _check_log_names(repo, theirs)
    names = repo.out("ls-tree", "-r", "-z", "--name-only", theirs).split(b"\0")
    for path in map(os.fsdecode, names):  # Mac and Windows do not tell .AIKB from .aikb
        if device_grants.is_grants(path):
            raise Stop("device_grants_in_git")
        top = path.partition("/")[0]
        if top not in (".aikb", ledger.DIR) and _key(top) in (".aikb", ledger.DIR):
            raise Stop("remote_not_ready")
    if _format(repo.file(theirs, MARKER)) != 3:
        raise Stop("remote_not_ready")
    if ledger.workspace_in(repo.file(theirs, STORE_MARKER) or b"") != store.index.workspace:
        raise Stop("different_workspace")


def _recall(root, *, check_current=True):
    """Taking in what was fetched at once keeps a withdrawal in force even if the merge never happens."""
    scopes = memory_store.known_scopes(root, check_current=check_current)
    answer = memory_store.recall(root, scopes, check_current=check_current)
    return answer["complete"], sorted({r["code"] for r in answer["reasons"]})


def sync(root, remote="origin", *, push=True, safety=None, step=lambda phase: None, keep_both=False, automatic=None):
    """Commit AIKB's files, take in the remote's changes, and upload. `safety()` must allow an upload: {"allowed": bool}."""
    root = Path(root).resolve()
    result = dict(pushed=False, saved=0, received=0)
    checked = False
    try:
        if memory_store.upgrading(root):
            raise memory_store.Unavailable("upgrading")
        store = memory_store._store(root)
        with (store.local / "sync.lock").open("a+b") as lock:
            try:
                filelock.lock_nb(lock.fileno())
            except filelock.LockHeld:
                raise Stop("sync_running") from None
            try:
                platform_dirs.require_save(root)
                checked = True
                status = _sync(root, store, remote, push, safety or (lambda: {"allowed": False}),
                               step, result, {} if keep_both else None, automatic)
            finally:
                filelock.unlock(lock.fileno())
    except platform_dirs.WorkspaceChanged as exc:
        return dict(result, status="error", message=str(exc))
    except Stop as stop:
        status = stop.status
        result.update(stop.more)
    except memory_store.Unavailable as exc:
        status = str(exc)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        status = "git_unavailable"
    with suppress(OSError, ValueError):
        result["unfinished"] = len(memory_store.unfinished(root, check_current=not checked))
    complete, reasons = _recall(root, check_current=not checked)
    message = result.get("message") or WORDS.get(status) or memory_store.WORDS.get(status) or WORDS["git_unavailable"]
    if held := result.get("messages_held"):
        message += f" {held} message{'s' if held > 1 else ''} may contain a password or key, so AIKB did not upload {'them' if held > 1 else 'it'}."
    if held := result.get("progress_held"):
        message += f" AIKB held back {held} progress reports that look like passwords, keys or hidden instructions."
    if result.get("progress_ignored"):
        message += " Progress reports stay on this computer, because a .gitignore rule leaves them out."
    return dict(result, status=status, message=message, complete=complete, reasons=reasons)


def _sync(root, store, remote, push, safety, step, result, kept=None, automatic=None):
    _recall(root, check_current=False)  # a device that has not read its records yet does so now
    if not hasattr(store, "index"):
        raise memory_store.Unavailable("records_folder_unavailable")
    repo, note = _Repo(root), store.local / "sync-merge.json"
    ref = repo.branch()
    if not ref:
        raise Stop("no_branch")
    if repo.text("rev-parse", "--show-prefix"):
        raise Stop("nested")

    def same_branch():
        if repo.branch() != ref:
            raise Stop("branch_moved")

    with memory_store._app_lock(store.local, wait=automatic is None):
        if automatic:
            repo.check_free()
        _recover(repo, note, ref, step)
    branch = automatic.branch if automatic else _upstream(repo, remote, ref.removeprefix("refs/heads/"))
    if automatic:
        automatic.prepare(repo, store)
    destination = automatic.destination if automatic else remote
    for _ in range(ROUNDS):
        with memory_store._app_lock(store.local, wait=automatic is None):  # no save may land halfway through a commit or merge
            same_branch()
            memory_store._finish(store)
            result["saved"] += _commit(repo, store)
            _commit_mailboxes(repo, result)
            _commit_dates(repo)
        step("committed")
        _recall(root, check_current=False)
        theirs = _fetch(repo, remote, branch, destination if automatic else None)
        step("fetched")
        _recall(root, check_current=False)
        step("recalled")
        if theirs:
            _check_remote(repo, store, theirs)
            ours = repo.head(ref)
            if ours != theirs and not repo.contains(ours, theirs):
                with memory_store._app_lock(store.local, wait=automatic is None):
                    same_branch()
                    _merge(repo, note, ref, theirs, step, kept=kept)
                if kept:
                    result["kept"] = dict(kept)
                _recall(root, check_current=False)
                result["received"] += sum(not old and _is_record(p) for p, (old, _) in repo.changes(ours, repo.head(ref)).items())
        same_branch()
        sent = repo.head(ref)
        _check_log_names(repo, sent)  # exactly what goes up: the person may have committed something meanwhile
        if sent == theirs:
            if _ours(repo, store):
                continue  # saved while we were fetching
            found = safety()
            _private_tip(repo, remote, branch, theirs, sent, found)
            if automatic:
                automatic.check_destination(repo, found)
            return "synced"
        if automatic:
            automatic.review_upload(repo, sent, theirs)
        found = safety()
        if not found.get("allowed"):
            _private_tip(repo, remote, branch, theirs, sent, found)
        if automatic:
            automatic.check_destination(repo, found)
        if not found.get("allowed"):
            result.update({k: found[k] for k in ("message", "organization") if found.get(k)})
            return "upload_blocked"
        if found.get("warning"):
            result["warning"] = found["warning"]
        if not push:
            return "ready_to_push"
        step("pushing")
        target = f"refs/heads/{branch}"
        options = []
        if automatic:
            # A rewind could make old, unreviewed history part of the upload. Require the exact
            # remote version we reviewed, and still allow only a fast-forward.
            if theirs and not repo.contains(sent, theirs):
                raise Stop("push_race")
            options = [f"--force-with-lease={target}:{theirs or ''}", "--no-follow-tags", "--recurse-submodules=no"]
        done = repo.run("push", "-q", *options, destination, f"{sent}:{target}", timeout=300)
        if done.returncode == 0:
            result["pushed"] = True
            step("pushed")
            if _ours(repo, store):
                continue
            _private_tip(repo, remote, branch, theirs, sent, found)
            return "synced"
        if sign_in_needed(done):
            raise Stop("sign_in_needed")
        listed = repo.run("ls-remote", destination, f"refs/heads/{branch}", timeout=120)
        now = listed.stdout.decode().split()[:1]
        if listed.returncode or now == ([theirs] if theirs else []):
            if repo.text("rev-parse", "--is-shallow-repository") == "true":
                raise Stop("shallow")  # a remote may refuse such uploads
            raise Stop("push_failed")  # nobody else pushed, so trying again will not help
        if now == [sent]:
            result["pushed"] = True  # only the answer was lost
            if _ours(repo, store):
                continue
            _private_tip(repo, remote, branch, theirs, sent, found)
            return "synced"
    raise Stop("push_race")
