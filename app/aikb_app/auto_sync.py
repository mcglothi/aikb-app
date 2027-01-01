"""Automatic sync and its local, workspace-specific consent."""
from contextlib import contextmanager, suppress
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit
import os
import re
import sqlite3
import subprocess
import threading
import time
from time import monotonic

from aikb_app import app_settings, folder_change, memory_store, note_list, notes_sync, platform_dirs, record_sync, sync_frontend, updates, upgrade
from aikb_app.backup_window import _backup_action
from aikb_app.record_sync import Stop

EVERY = {"15min": 900, "hour": 3600, "day": 86400}
START_DELAY = 8
QUIET = {"busy", "git_locked", "git_busy", "offline", "running", "sync_running", "upgrading", "push_race"}
WORDS = {
    "ask": "Select the notes you want to sync.",
    "backlog": "This note was waiting when automatic sync was turned on. Select it to send it.",
    "changed": "Your workspace or private copy has changed. Confirm automatic sync again.",
    "cloud": "Move your AIKB out of the folder your cloud service copies.",
    "finish_notes": "Your changes here would be replaced. Select the files to save first.",
    "git_only": "This file needs your attention before AIKB can save it.",
    "keep_both": "This file changed on two computers. Choose which versions to keep.",
    "many_removed": "Many notes were removed at once. Select the removals to send them.",
    "not_private": "AIKB could not confirm that your copy is private.",
    "recent": "This note changed recently. AIKB will look again next time.",
    "secret": "This file may contain a password or key.",
    "shallow": "This computer has only part of your saved history. Open Sync to finish sending your changes.",
    "share_with_organization": "Choose whether to share your AIKB with this organization.",
    "sign_in_needed": "Sign in to your private copy, then try again.",
    "tool_files": "This file was made or downloaded by a program.",
    "too_large": "This file is too large to send.",
    "unchecked": "AIKB could not check this file for passwords.",
    "unknown_folder": "Choose whether to sync this file.",
    "unreadable": "AIKB could not read or save this file. It will try again.",
    "upgrade_required": "Finish upgrading this workspace before using automatic sync.",
    "unsupported_copy": "Connect a private copy that AIKB can check.",
    "unavailable": "AIKB could not finish syncing. Open Sync to see what needs attention.",
    "signing": "Your setup signs each save and may ask for a password. Select Sync now to sync.",
    "synced": "Your private copy is up to date with the changes ready to send.",
}


def _wait(reason, path=None):
    item = dict(reason=reason, message=WORDS[reason])
    if path is not None:
        item["path"] = path
    return item


def _summary(waits, *, limit=5):
    """One entry for each reason, however many files there are. Program files wait for nobody."""
    found = {}
    for path, item in {item.get("path"): item for item in waits}.items():
        if item["reason"] == "tool_files":
            continue
        entry = found.setdefault(item["reason"], dict(reason=item["reason"], message=item["message"], count=0, paths=[]))
        if path is not None:
            entry["count"] += 1
            if limit is None or len(entry["paths"]) < limit:
                entry["paths"].append(path)
    return list(found.values())


def _state_file(root):
    workspace = memory_store._workspace_id(root)
    if workspace:
        path = platform_dirs.state_dir() / "auto-sync" / (notes_sync._digest([workspace, os.path.normcase(str(root.resolve()))]) + ".json")
        if not path.resolve().is_relative_to(root.resolve()):
            return path
    return None


def _settings(path):
    return app_settings._window_preferences(path) if path else {}


def approved_notes(root):
    return set(_settings(_state_file(root)).get("approved", ()))


def _address(url):
    parts = urlsplit(url)
    if "://" in url:
        return urlunsplit((parts.scheme, parts.netloc.rsplit("@", 1)[-1], parts.path, "", ""))
    ssh = re.fullmatch(r"[^/@:]+@([^/:]+:.+)", url)
    return ssh[1] if ssh else url


def _connection(repo, remote="origin"):
    push = repo.run("remote", "get-url", "--push", "--all", remote)
    fetch = repo.run("remote", "get-url", remote)
    urls = os.fsdecode(push.stdout).splitlines()
    ref = repo.branch()
    workspace = memory_store._workspace_id(repo.root)
    if push.returncode or fetch.returncode or len(urls) != 1 or not ref or not workspace:
        raise Stop("changed")
    url = urls[0]
    if url.startswith("-") or sync_frontend._embedded_credentials(url):
        raise Stop("changed")
    if "://" in url and urlsplit(url).scheme not in ("https", "ssh", "file"):
        raise Stop("unsupported_copy")
    if "::" in url and "://" not in url:
        raise Stop("unsupported_copy")  # a remote helper can run another program
    if repo.text("ls-remote", "--get-url", url) != url:
        raise Stop("unsupported_copy")
    return (dict(workspace=workspace, checkout=os.path.normcase(str(repo.root.resolve())), address=_address(url), branch=ref,
                 fetch_address=_address(os.fsdecode(fetch.stdout).strip()),
                 destination_branch=record_sync._upstream(repo, remote, ref.removeprefix("refs/heads/"))), url)


def _matches(backend, saved):
    if not saved.get("consent"):
        return None
    try:
        repo = record_sync._Repo(backend.workspace_dir)
        if _connection(repo)[0] == saved["consent"]:
            return None
    except (Stop, OSError, ValueError, subprocess.SubprocessError):
        pass
    return "changed"


def _behind(saved, now):
    success = saved.get("last_success")
    return (saved.get("schedule") in EVERY and bool(saved.get("consent"))
            and now - (success if success is not None else saved.get("enabled_at", now)) >= EVERY["day"])


def state(backend, now=None):
    now = time.time() if now is None else now
    saved = _settings(_state_file(backend.workspace_dir))
    schedule = saved.get("schedule", "15min")
    active = schedule in EVERY and bool(saved.get("consent"))
    paused = (_matches(backend, saved) or saved.get("paused_reason")) if active else None
    success = saved.get("last_success")
    behind = _behind(saved, now)
    next_run = saved.get("next_run") if active and paused != "changed" else None
    startup = getattr(backend, "_auto_sync_startup", None)
    if next_run is not None and startup is not None:
        next_run = min(next_run, startup)
    waits = saved.get("waits", []) if active else []
    if paused == "changed":
        waits = _summary([_wait(paused)])
    return dict(status="paused" if paused else "behind" if behind else "ok", schedule=schedule, behind=behind,
                notes=saved.get("notes", "send"), consent=bool(saved.get("consent")), paused_reason=paused,
                last_run=saved.get("last_run"), last_result=saved.get("last_result"), last_success=success,
                next_run=next_run, waits=waits)


def _backlog(repo):
    groups = notes_sync._groups(repo, checking=False)
    head = repo.head()
    tracked = repo.entries("ls-tree", "-r", "-z", head) if head else {}
    pending = {}
    for (_, kind, _), rows in groups.values():
        if kind != "note":
            continue
        for path, change, info in rows:
            pending[path] = None
            if change == "removed" and path in tracked:
                pending[path] = tracked[path][1].decode()
            elif info is not None:
                with suppress(Stop, OSError, subprocess.SubprocessError):
                    if not notes_sync.ledger.is_link(repo.root / path) and (repo.root / path).is_file():
                        pending[path] = notes_sync._blobs(repo, [path])[path].decode()
    return pending


def configure(backend, schedule, notes, send_backlog, sure, now=None):
    now = time.time() if now is None else now
    root = backend.workspace_dir
    if schedule not in (*EVERY, "off") or notes not in ("send", "ask"):
        return dict(status="error", message="Choose a schedule and how to sync notes.")
    file = _state_file(root)
    if file is None:
        return dict(status="error", message=WORDS["upgrade_required"])
    old = _settings(file)
    consent, backlog = old.get("consent"), None
    held_commits = []
    if schedule != "off":
        try:
            repo = record_sync._Repo(root)
            connection, destination = _connection(repo)
            needs_consent = old.get("schedule") not in EVERY or connection != consent
            if needs_consent and sure is not True:
                return dict(status="confirm", message="Confirm automatic sync for this workspace and private copy.")
            if needs_consent:
                consent = connection
                backlog = {} if send_backlog is True else _backlog(repo)
                if send_backlog is not True and (head := repo.head()):
                    branch = consent["destination_branch"]
                    known = repo.head(f"refs/remotes/origin/{branch}") if consent["fetch_address"] == consent["address"] else None
                    held_commits = _outgoing(repo, head, known)
                if _connection(repo) != (consent, destination):
                    raise Stop("changed")
        except (Stop, OSError, ValueError, subprocess.SubprocessError):
            return dict(status="error", message="AIKB could not check your workspace and private copy. Try again.")
    with app_settings.edit_local_state(file) as saved:
        if (saved.get("schedule"), saved.get("notes"), saved.get("consent")) != (old.get("schedule"), old.get("notes"), old.get("consent")):
            return dict(status="error", message="Your sync settings changed. Try again.")
        if backlog is not None:
            # Keep the earlier decision for names that were edited after consent.
            if send_backlog is not True:
                backlog.update(saved.get("backlog", {}))
            saved.update(consent=consent, backlog=backlog, held_commits=held_commits, enabled_at=now, last_success=None,
                         paused_reason=None, waits=[])
        saved.update(schedule=schedule, notes=notes, next_run=now + START_DELAY if schedule in EVERY else None)
    return state(backend, now)


def _read_blob(repo, blob, checking):
    size = int(repo.text("cat-file", "-s", blob))
    if size > notes_sync.LARGE_FILE:
        return "too_large"
    if size > notes_sync.LARGE:
        return "unchecked"
    return notes_sync._content_risk(repo.out("cat-file", "blob", blob), checking)


def _outgoing(repo, sent, theirs):
    return repo.text("rev-list", sent, *([f"^{theirs}"] if theirs else [])).splitlines()


def remember_selected(repo, wanted, warned):
    file = _state_file(repo.root)
    if not file:
        return
    known = _settings(file).get("backlog", {})
    approved = {wanted[p].decode() for p in warned if wanted.get(p)
                and not (int(repo.text("cat-file", "-s", wanted[p].decode())) <= notes_sync.LARGE
                         and repo.out("cat-file", "blob", wanted[p].decode()).startswith(notes_sync.LFS_POINTER))}
    if not approved and not known.keys() & wanted.keys():
        return
    with app_settings.edit_local_state(file) as saved:
        if approved:
            saved["approved"] = sorted(set(saved.get("approved", [])) | approved)
        if "backlog" in saved:
            for path in wanted:
                saved["backlog"].pop(path, None)


def _commit_changes(repo, commit):
    parents = repo.text("rev-list", "--parents", "-n", "1", commit).split()[1:]
    if not parents:
        return {path: (None, entry) for path, entry in repo.entries("ls-tree", "-r", "-z", commit).items()}
    changes = repo.changes(parents[0], commit)
    for parent in parents[1:]:
        changes = {path: changes[path] for path in changes.keys() & repo.changes(parent, commit).keys()}
    return changes


def _review_commit(repo, commit, checking):
    risks, notes = [], []
    for path, (_, entry) in _commit_changes(repo, commit).items():
        note = notes_sync._is_note(path)
        if note:
            notes.append(path)
        if not entry or entry[0] not in (b"100644", b"100755"):
            continue
        blob = entry[1].decode()
        reason = _read_blob(repo, blob, checking)
        if reason:
            risks.append([path, reason, blob])
    return dict(risks=risks, notes=notes, screened=checking)


def _many_removed(removed, total):
    return removed > 10 or removed * 5 > total


def _needs_review(reason, blob, approved, mode):
    if reason == "secret":
        return mode == "refuse" or mode == "ask" and blob not in approved
    return reason == "too_large" or reason == "unchecked" and blob not in approved


class _Run:
    def __init__(self, file, saved, now, destination):
        self.file, self.saved, self.now, self.destination = file, saved, now, destination
        self.branch = saved["consent"]["destination_branch"]
        self.checking = app_settings.read()["secret_check"]
        self.waits = []

    def _current(self, repo):
        saved = _settings(self.file)
        if (saved.get("schedule") not in EVERY or saved.get("consent") != self.saved["consent"]
                or saved.get("notes") != self.saved["notes"] or app_settings.read()["secret_check"] != self.checking):
            raise Stop("busy")
        if _connection(repo) != (saved["consent"], self.destination):
            raise Stop("changed")
        return saved

    def prepare(self, repo, store):
        saved = self._current(repo)
        if any(repo.run("config", "--bool", name).stdout.strip() == b"true" for name in ("commit.gpgSign", "push.gpgSign")):
            raise Stop("signing")
        groups = notes_sync._groups(repo, self.checking != "off")
        head = repo.head()
        approved = set(saved.get("approved", ()))
        removed = sum(len(rows) for (_, kind, reason), rows in groups.values() if kind == "note" and reason == "removed")
        many = removed and _many_removed(removed, len(note_list._all(repo.root)) + removed)
        wanted, stats = {}, {}
        for (_, kind, reason), rows in groups.values():
            for path, change, info in rows:
                if path in saved.get("backlog", {}):
                    problem = "backlog"
                elif kind == "note" and saved.get("notes") == "ask":
                    problem = "ask"
                elif reason == "removed" and kind == "note":
                    problem = "many_removed" if many else None
                elif reason == "ready" and self.now - max(info.st_mtime, info.st_ctime) < 120:
                    problem = "recent"
                elif reason != "ready":
                    problem = "unknown_folder" if reason == "removed" else reason
                else:
                    problem = None
                if problem:
                    self.waits.append(_wait(problem, path))
                    continue
                if change == "removed":
                    wanted[path] = None
                    continue
                try:
                    blob = notes_sync._blobs(repo, [path], "-w")[path]
                    risk = _read_blob(repo, blob.decode(), self.checking != "off")
                    if _needs_review(risk, blob.decode(), approved, self.checking):
                        self.waits.append(_wait(risk, path))
                    else:
                        wanted[path], stats[path] = blob, info
                except (OSError, Stop, subprocess.SubprocessError):
                    self.waits.append(_wait("unreadable", path))
        if wanted:
            with memory_store._app_lock(store.local, wait=False):
                self._current(repo)
                repo.check_free()
                if repo.head() != head:
                    raise Stop("busy")
                for path in list(wanted):
                    current = notes_sync._signature(notes_sync._stat(repo.root / path))
                    if current != notes_sync._signature(stats.get(path)):
                        self.waits.append(_wait("recent", path))
                        del wanted[path]
                notes_sync._commit(repo, store, wanted, stats)

    def check_destination(self, repo, safety):
        self._current(repo)
        if safety.get("organization"):
            raise Stop("share_with_organization")
        if not safety.get("allowed") or safety.get("urls") != [self.destination]:
            why = safety.get("reasons", [])
            visibility = safety.get("visibilities", {}).get(self.destination)
            if any("cloud_sync" in reason for reason in why):
                raise Stop("cloud")
            if visibility in ("unknown", "sso"):
                raise Stop("sign_in_needed")
            raise Stop("not_private")

    def review_upload(self, repo, sent, theirs):
        self._current(repo)
        if repo.text("rev-parse", "--is-shallow-repository") == "true":
            raise Stop("shallow")
        cache = self.saved.get("checked", {})
        checked, waits = {}, []
        commits = _outgoing(repo, sent, theirs)
        for commit in commits:
            prior = cache.get(commit)
            if prior is None or (self.checking != "off" and not prior.get("screened")):
                prior = _review_commit(repo, commit, self.checking != "off")
            checked[commit] = prior
        with app_settings.edit_local_state(self.file) as saved:
            saved.setdefault("checked", {}).update(checked)
            approved = set(saved.get("approved", ()))
            backlog = saved.get("backlog", {})
            held = set(saved.get("held_commits", ()))
        for commit, review in checked.items():
            waits.extend(_wait("backlog", path) for path in review["notes"] if commit in held or path in backlog)
            waits.extend(_wait(reason, path) for path, reason, blob in review["risks"]
                         if _needs_review(reason, blob, approved, self.checking))
        if theirs:
            changed = repo.changes(theirs, sent)
            removed = [path for path, (before, after) in changed.items() if before and not after and notes_sync._is_note(path)]
            total = sum(map(notes_sync._is_note, repo.paths("ls-tree", "-r", "-z", "--name-only", theirs)))
            if _many_removed(len(removed), total):
                waits.extend(_wait("many_removed", path) for path in removed)
        if waits:
            blocked = {wait.get("path") for wait in waits}
            self.waits = waits + [wait for wait in self.waits if wait.get("path") not in blocked]
            raise Stop("waiting")
        self._current(repo)


@contextmanager
def _available(backend, root):
    backup = backend._backup_state()
    with updates._INSTALL, backup["lock"]:
        if (backup["busy"] or backup["closing"].is_set() or getattr(backend, "_folder_changed", False)
                or getattr(backend, "_update_restarting", False)
                or getattr(backend, "_update_job", {}).get("step") in ("download", "check", "ready")):
            raise Stop("busy")
        backup["busy"] = True
    try:
        with folder_change._selection_lock():
            if memory_store.upgrading(root):
                raise Stop("upgrading")
            migration = backend.state_dir / "m2" / "migration.lock"
            migration.parent.mkdir(parents=True, exist_ok=True)
            repo = record_sync._Repo(root)
            with upgrade.operation_lock(upgrade.lock_path(root, repo.dir)), upgrade.operation_lock(migration):
                yield repo
    finally:
        with backup["lock"]:
            backup["busy"] = False


def run_due(backend, now=None, *, startup=False):
    now = time.time() if now is None else now
    root = backend.workspace_dir
    file = _state_file(root)
    saved = _settings(file)
    schedule = saved.get("schedule")
    if schedule not in EVERY or not saved.get("consent") or (not startup and now < (saved.get("next_run") or 0)):
        return
    with app_settings.edit_local_state(file) as current:
        if (current.get("next_run"), current.get("consent"), current.get("schedule"), current.get("notes")) != (
                saved.get("next_run"), saved["consent"], schedule, saved.get("notes")):
            return
        current["next_run"] = now + EVERY[schedule]
    git_token = record_sync.background_git.set(getattr(backend, "_auto_sync_stop", None) or True)
    client = None if getattr(backend, "_explicit_workspace", True) else "desktop"
    client_token = platform_dirs.workspace_client.set(client)
    run, files, kept_message = None, [], None
    try:
        with _available(backend, root) as repo:
            platform_dirs.require_save(root)
            consent, destination = _connection(repo)
            if consent != saved["consent"]:
                raise Stop("changed")
            run = _Run(file, saved, now, destination)
            outcome = sync_frontend.sync(root, push=True, automatic=run)
            result, files = outcome["status"], outcome.get("files", [])
            if outcome.get("kept_local"):
                kept_message = outcome["message"]
    except Stop as stop:
        result = stop.status
    except subprocess.TimeoutExpired:
        result = "offline"
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
        result = "unavailable"
    finally:
        platform_dirs.workspace_client.reset(client_token)
        record_sync.background_git.reset(git_token)
    if result == "notes_conflict":
        result = "keep_both"
    elif result == "branch_moved":
        result = "changed"
    elif result in ("no_remote", "unsafe_remote_credentials", "no_branch"):
        result = "changed"
    elif result not in WORDS and result not in QUIET and result != "waiting":
        result = "unavailable"
    with app_settings.edit_local_state(file) as current:
        if current.get("consent") != saved["consent"] or current.get("enabled_at") != saved.get("enabled_at"):
            return
        current.update(last_run=now, last_result="deferred" if result in QUIET else result)
        if result in QUIET:
            return
        waits = run.waits if run else []
        if result not in ("synced", "waiting"):
            for path in files or [None]:
                item = _wait(result, path)
                if kept_message:
                    item["message"] = kept_message
                waits.append(item)
        current.update(waits=_summary(waits, limit=None if result == "waiting" else 5),
                       paused_reason=None if result == "synced" else result)
        if result == "synced":
            current["last_success"] = now


class _StopEvent:
    def __init__(self):
        self.event = threading.Event()
        self.launch = threading.Lock()
        self.is_set = self.event.is_set
        self.wait = self.event.wait

    def set(self):
        with self.launch:
            self.event.set()


class AutoSyncOwner:
    @_backup_action
    def auto_sync_state(self):
        return state(self)

    @_backup_action
    def auto_sync_set(self, schedule, notes, send_backlog=False, sure=False):
        return configure(self, schedule, notes, send_backlog, sure)

    def attach_backup_window(self, window, *, auto_sync=True):
        super().attach_backup_window(window)
        if auto_sync and getattr(self, "_auto_sync_thread", None) is None:
            self._auto_sync_stop = _StopEvent()
            self._auto_sync_startup = time.time() + START_DELAY
            self._auto_sync_thread = threading.Thread(target=self._auto_sync_work, name="aikb-auto-sync", daemon=True)
            self._auto_sync_thread.start()

    def _auto_sync_work(self):
        stop = self._auto_sync_stop
        startup = True
        if stop.wait(START_DELAY):
            return
        self._auto_sync_startup = None
        while not stop.is_set():
            with suppress(OSError):
                run_due(self, startup=startup)
            startup = False
            stop.wait(5)

    def cancel_backup_work(self):
        if stop := getattr(self, "_auto_sync_stop", None):
            stop.set()
        super().cancel_backup_work()

    def close_backup_work(self, timeout=5.0):
        until = monotonic() + timeout
        if stop := getattr(self, "_auto_sync_stop", None):
            stop.set()
            self._auto_sync_thread.join(timeout=max(0, until - monotonic()))
        super().close_backup_work(max(0, until - monotonic()))
