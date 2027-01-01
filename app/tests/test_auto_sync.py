"""Automatic sync against a local private copy with a controllable clock."""
import json
import os
from pathlib import Path
import re
import shutil
import time
import subprocess
import threading
import sys
from types import SimpleNamespace

import pytest

from aikb_app import app_settings, auto_sync, memory_store, notes_sync, platform_dirs, record_sync, sync_frontend, upgrade
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
import test_record_sync

git = test_record_sync.git


class Desktop:
    def __init__(self, repos, monkeypatch):
        self.repos = repos
        self.root, self.remote = repos.a, repos.remote
        self.clock = SimpleNamespace(time=lambda: self.now)
        self.now = 2_000_000_000
        self.owner = self.backend(self.root)
        self.bridge = Aikb2JsBridge(self.owner)
        self.privacy = ("private", None)
        self.privacy_checks = 0
        monkeypatch.setattr(auto_sync, "time", self.clock)
        monkeypatch.setattr(sync_frontend, "_privacy", self.visibility)

    def backend(self, root):
        return Aikb2PreviewBackend(root, platform_dirs.staging_dir(), platform_dirs.state_dir())

    def visibility(self, root, address):
        self.privacy_checks += 1
        return self.privacy

    def allow(self, schedule="15min", notes="send", backlog=False):
        answer = self.bridge.auto_sync_set(schedule, notes, backlog, True)
        assert answer["status"] == "ok", answer
        return answer

    def run(self, after=auto_sync.START_DELAY, *, startup=False):
        self.now += after
        auto_sync.run_due(self.owner, startup=startup)
        return self.bridge.auto_sync_state()

    def note(self, path, text="words\n", age=140):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
        os.utime(file, (self.now - age,) * 2)
        return file

    def uploaded(self, path):
        return bool(git(self.remote, "ls-tree", "--name-only", "main", "--", path))

    def remote_head(self):
        return git(self.remote, "rev-parse", "main")

    def save_group(self, path):
        overview = self.bridge.sync_overview()
        group = next(group for group in overview["groups"] if path in group["sample"])
        answer = self.bridge.sync_save_groups([group["id"]], overview["seen"])
        assert answer["status"] == "ok", answer
        return answer["saved"]

    def commit(self, *paths):
        git(self.root, "add", "--", *paths)
        git(self.root, "commit", "-qm", "Saved outside AIKB")


@pytest.fixture
def desktop(request, monkeypatch):
    repos = test_record_sync.RecordSync()
    request.addfinalizer(repos.doCleanups)
    repos.setUp()
    return Desktop(repos, monkeypatch)


def reasons(status):
    return {path: item["reason"] for item in status["waits"] for path in item["paths"] or [None]}


def test_no_consent_and_no_empty_commit(desktop):
    d = desktop
    head = d.remote_head()
    d.note("unsent.md")
    d.commit("unsent.md")
    initial = d.run(startup=True)
    assert (initial["schedule"], initial["notes"], initial["consent"], initial["next_run"]) == ("15min", "send", False, None)
    assert d.bridge.auto_sync_set("15min", "send", True, 1)["status"] == "confirm"
    assert d.remote_head() == head
    assert d.privacy_checks == 0
    d.allow()
    held = d.run()
    assert held["paused_reason"] == "waiting" and reasons(held) == {"unsent.md": "backlog"}
    assert d.remote_head() == head
    assert d.bridge.sync_committed("origin", True)["status"] == "synced"
    synced = d.run(900)
    assert synced["last_success"] == d.now and d.uploaded("unsent.md")
    head = d.remote_head()
    assert d.run(899)["last_run"] == synced["last_run"]
    assert d.run(1)["last_result"] == "synced"
    assert git(d.root, "rev-parse", "HEAD") == d.remote_head() == head


@pytest.mark.parametrize("field", ["branch", "address", "push address", "upstream"])
def test_change_pauses_before_upload(desktop, field):
    d = desktop
    d.allow()
    head = d.remote_head()
    if field == "branch":
        git(d.root, "checkout", "-qb", "other")
    elif field == "address":
        git(d.root, "remote", "set-url", "origin", str(d.remote) + ".other")
    elif field == "push address":
        git(d.root, "remote", "set-url", "--push", "origin", str(d.remote) + ".other")
    else:
        git(d.root, "config", "branch.main.remote", "origin")
        git(d.root, "config", "branch.main.merge", "refs/heads/other")
    d.note("unsent.md")
    assert d.run()["paused_reason"] == "changed"
    assert d.remote_head() == head
    assert d.privacy_checks == 0


def test_public_and_organization_are_checked_again(desktop, monkeypatch):
    d = desktop
    d.allow()
    assert d.run()["last_result"] == "synced"
    head = d.remote_head()
    d.note("a note.md")
    d.privacy = ("public", None)
    assert d.run(900)["paused_reason"] == "not_private"
    d.privacy = ("private", "Example")
    monkeypatch.setattr(sync_frontend.remote_privacy, "key", lambda url: "copy")
    assert d.run(900)["paused_reason"] == "share_with_organization"
    assert d.remote_head() == head
    assert sync_frontend.agree_to_share(d.root, "Example")["status"] == "ok"
    assert d.run(900)["last_result"] == "synced"
    assert d.uploaded("a note.md")
    d.privacy = ("private", "Another organization")
    assert d.run(900)["paused_reason"] == "share_with_organization"


def test_cloud_copy_blocks_upload(desktop, monkeypatch):
    d = desktop
    d.allow()
    d.note("ready.md")
    monkeypatch.setattr(sync_frontend.transport, "_detect_cloud_sync_for_repo", lambda *args, **kwargs: ("OneDrive", False))
    assert d.run()["paused_reason"] == "cloud"
    assert not d.uploaded("ready.md")


def test_reviews_each_commit_and_remembers_its_result(desktop, monkeypatch):
    d = desktop
    d.allow()
    head = d.remote_head()
    secret = "| Account | Password |\n| --- | --- |\n| example | HedgehogXYZ |\n"
    assert notes_sync.hidden_values.hide(secret)[1]
    assert not any(pattern.search(secret) for _, pattern in notes_sync.SECRET_PATTERNS)
    d.note("config.ini", secret)
    d.commit("config.ini")
    (d.root / "config.ini").unlink()
    d.commit("config.ini")
    assert reasons(d.run())["config.ini"] == "secret"
    assert d.remote_head() == head
    with monkeypatch.context() as patch:
        patch.setattr(auto_sync, "_review_commit", lambda *args: pytest.fail("A checked save was read again"))
        assert reasons(d.run(900))["config.ini"] == "secret"
    assert sync_frontend.sync(d.root, push=True)["status"] == "synced"
    assert d.remote_head() != head


def test_remote_rewind_cannot_send_unreviewed_history(desktop, monkeypatch):
    d = desktop
    initial = d.remote_head().strip()
    d.note("private.txt", "password: 7Testing!Example\n")
    d.commit("private.txt")
    assert sync_frontend.sync(d.root, push=True)["status"] == "synced"
    d.allow()
    d.note("new.md")
    original = record_sync._Repo.run

    def run(repo, *args, **kwargs):
        if args[0] == "push":
            git(d.remote, "update-ref", "refs/heads/main", initial)
        return original(repo, *args, **kwargs)

    monkeypatch.setattr(record_sync._Repo, "run", run)
    assert reasons(d.run())["private.txt"] == "secret"
    assert d.remote_head().strip() == initial


def test_backlog_and_ask(desktop):
    d = desktop
    d.note("old.md", "old words")
    d.allow(notes="ask")
    saved = auto_sync._settings(auto_sync._state_file(d.root))
    assert saved["backlog"]["old.md"] == git(d.root, "hash-object", "old.md").strip()
    d.note("old.md", "now different")
    d.note("new.md")
    assert reasons(d.run()) == {"old.md": "backlog", "new.md": "ask"}
    assert d.save_group("old.md") == 2
    assert d.run(900)["last_result"] == "synced"
    assert d.uploaded("old.md")
    assert not auto_sync._settings(auto_sync._state_file(d.root))["backlog"]


def test_send_backlog_and_recent_edit(desktop):
    d = desktop
    d.note("older.md")
    d.note("recent.md", age=0)
    d.allow(backlog=True)
    assert reasons(d.run()) == {"recent.md": "recent"}
    assert d.uploaded("older.md") and not d.uploaded("recent.md")
    assert d.run(900)["waits"] == []
    assert d.uploaded("recent.md")


def test_password_approval_follows_the_content(desktop):
    d = desktop
    d.allow()
    text = "password: 7Testing!Example\n"
    file = d.note("first.md", text)
    assert reasons(d.run())["first.md"] == "secret"
    assert d.save_group(file.name) == 1
    d.note("same.md", text)
    d.note("first.md", "password: 8Changed!Example\n")
    assert reasons(d.run(900)) == {"first.md": "secret"}
    assert d.uploaded("same.md")
    assert git(d.remote, "show", "main:first.md") == text


def test_off_leaves_unchecked_and_large_and_other_paths(desktop):
    d = desktop
    d.note("custom-env/pyvenv.cfg", "home = example\n")
    d.commit("custom-env/pyvenv.cfg")
    assert sync_frontend.sync(d.root, push=True)["status"] == "synced"
    d.allow()
    assert d.owner.set_app_setting("secret_check", "off", True)["status"] == "ok"
    d.note("secret.md", "password: 7Testing!Example\n")
    for path, size in [("unchecked.md", notes_sync.LARGE + 1), ("oversized.md", notes_sync.LARGE_FILE + 1)]:
        file = d.note(path)
        with file.open("r+b") as stream:
            stream.truncate(size)
        os.utime(file, (d.now - 140,) * 2)
    d.note("data.bin")
    d.note("node_modules/lib/README.md")
    d.note("custom-env/README.md")
    if os.name != "nt":
        (d.root / "link.md").symlink_to("notes.md")
    waits = reasons(d.run())
    assert {k: waits[k] for k in ("unchecked.md", "oversized.md", "data.bin")} == {
        "unchecked.md": "unchecked", "oversized.md": "too_large", "data.bin": "unknown_folder"}
    if os.name != "nt":
        assert waits["link.md"] == "git_only"
    assert not {"custom-env/README.md", "node_modules/lib/README.md"} & waits.keys()  # nobody has to decide about program files
    assert d.uploaded("secret.md") and not d.uploaded("unchecked.md")


def test_unchecked_needs_an_explicit_yes_for_that_content(desktop):
    d = desktop
    d.allow("day")
    text = "z" * (notes_sync.LARGE + 1)
    d.note("unchecked.md", text)
    first = d.run()
    assert reasons(first) == {"unchecked.md": "unchecked"}
    assert first["next_run"] == d.now + 86400
    assert d.save_group("unchecked.md") == 1
    d.note("same.md", text)
    d.note("unchecked.md", "z" + text)
    assert reasons(d.run(86400)) == {"unchecked.md": "unchecked"}
    assert d.uploaded("same.md")


def test_one_bad_file_and_slow_reads_outside_app_lock(desktop, monkeypatch):
    d = desktop
    d.allow()
    d.note("bad.md")
    d.note("good.md")
    real = notes_sync._blobs
    local = memory_store.local_dir(d.root)

    def blobs(repo, paths, *more):
        with memory_store._app_lock(local, wait=False):
            if paths == ["bad.md"]:
                raise record_sync.Stop("git_unavailable")
            return real(repo, paths, *more)

    monkeypatch.setattr(notes_sync, "_blobs", blobs)
    assert reasons(d.run()) == {"bad.md": "unreadable"}
    assert d.uploaded("good.md") and not d.uploaded("bad.md")


def test_many_removals_and_a_small_removal(desktop):
    d = desktop
    for n in range(25):
        d.note(f"Note {n}.md")
    d.allow(backlog=True)
    d.run()
    (d.root / "Note 0.md").unlink()
    assert d.run(900)["waits"] == []
    assert not d.uploaded("Note 0.md")
    for n in range(1, 7):
        (d.root / f"Note {n}.md").unlink()
    d.note("safe.md")
    assert set(reasons(d.run(900)).values()) == {"many_removed"}
    assert d.uploaded("Note 1.md") and d.uploaded("safe.md")
    for n in range(7, 12):
        (d.root / f"Note {n}.md").unlink()
    d.commit(*(f"Note {n}.md" for n in range(1, 12)))
    assert set(reasons(d.run(900)).values()) == {"many_removed"}
    assert d.uploaded("Note 1.md")


def test_two_computers_and_conflict(desktop, monkeypatch):
    d = desktop
    d.allow()
    d.note("notes.md", "first computer\n")
    assert d.run()["last_result"] == "synced"
    with monkeypatch.context() as patch:
        patch.setenv("AIKB_APP_HOME", str(d.repos.base / "other-app"))
        other = d.backend(d.repos.b)
        assert not auto_sync.state(other)["consent"]
        assert auto_sync.run_due(other, d.now, startup=True) is None
        assert (d.repos.b / "notes.md").read_text() == "mine\n"
        assert auto_sync.configure(other, "hour", "send", False, True, d.now)["consent"]
        auto_sync.run_due(other, d.now + 8)
        assert (d.repos.b / "notes.md").read_text() == "first computer\n"
        conflict = d.repos.b / "notes.md"
        conflict.write_text("edited on the other computer\n")
        os.utime(conflict, (d.now - 140,) * 2)
    d.note("notes.md", "edited on the first computer\n")
    assert d.run(900)["last_result"] == "synced"
    with monkeypatch.context() as patch:
        patch.setenv("AIKB_APP_HOME", str(d.repos.base / "other-app"))
        auto_sync.run_due(other, d.now + 3600)
        other_status = auto_sync.state(other, d.now + 3600)
        assert other_status["paused_reason"] == "keep_both"
        assert reasons(other_status) == {"notes.md": "keep_both"}
        assert conflict.read_text() == "edited on the other computer\n"


def test_offline_retry_behind_and_off(desktop):
    d = desktop
    d.allow("hour")
    assert d.run()["last_success"] == d.now
    away = d.remote.with_name("away.git")
    d.remote.rename(away)
    d.note("offline.md")
    deferred = d.run(3600)
    assert (deferred["status"], deferred["last_result"], deferred["waits"]) == ("ok", "deferred", [])
    assert d.run(86400)["status"] == "behind"
    away.rename(d.remote)
    assert d.run(3600)["status"] == "ok"
    assert d.uploaded("offline.md")
    d.allow("off")
    assert d.bridge.auto_sync_set("15min", "send", False, False)["status"] == "confirm"
    assert d.run(86400)["next_run"] is None


@pytest.mark.parametrize("blocked", ["update", "restore", "move", "upgrade", "migration", "sync", "app", "index"])
def test_does_not_run_alongside_another_operation(desktop, blocked):
    d = desktop
    d.allow()
    d.note("ready.md")
    head = d.remote_head()
    repo = record_sync._Repo(d.root)
    local = memory_store.local_dir(d.root)
    migration = d.owner.state_dir / "m2" / "migration.lock"
    migration.parent.mkdir(parents=True, exist_ok=True)
    locks = {
        "move": auto_sync.folder_change._selection_lock,
        "upgrade": lambda: upgrade.operation_lock(upgrade.lock_path(d.root, repo.dir)),
        "migration": lambda: upgrade.operation_lock(migration),
        "sync": lambda: upgrade.operation_lock(local / "sync.lock"),
        "app": lambda: memory_store._app_lock(local, wait=False),
    }
    if blocked in locks:
        with locks[blocked]():
            answer = d.run()
    elif blocked == "index":
        lock = repo.dir / "index.lock"
        lock.touch()
        try:
            answer = d.run()
        finally:
            lock.unlink()
    else:
        d.owner._update_job = {"step": "download"} if blocked == "update" else {}
        d.owner._backup_state()["busy"] = blocked == "restore"
        try:
            answer = d.run()
        finally:
            d.owner._update_job = {}
            d.owner._backup_state()["busy"] = False
    assert answer["last_result"] == "deferred", answer
    assert d.remote_head() == head
    assert not d.uploaded("ready.md")
    assert d.run(900)["last_result"] == "synced"


def test_background_git_never_asks_for_credentials(desktop, monkeypatch):
    d = desktop
    d.allow()
    d.note("ready.md")
    original = record_sync._Repo.run
    git(d.root, "config", "credential.helper", "!unexpected-credential-window")

    def run(repo, *args, **kwargs):
        if args[0] == "fetch":
            assert repo.env["GIT_TERMINAL_PROMPT"] == "0"
            assert repo.env["GCM_INTERACTIVE"] == "never"
            assert repo.env["GIT_ASKPASS"] == ""
            assert repo.env["GIT_SSH_COMMAND"] == "ssh -o BatchMode=yes"
            assert repo._credential_options() == ["-c", "credential.helper="]
            return subprocess.CompletedProcess(args, 128, b"", b"fatal: terminal prompts disabled")
        return original(repo, *args, **kwargs)

    monkeypatch.setattr(record_sync._Repo, "run", run)
    assert d.run()["paused_reason"] == "sign_in_needed"
    assert not d.uploaded("ready.md")
    assert record_sync._Repo(d.root).env["GCM_INTERACTIVE"] == "Never"


def test_respects_the_persons_hooks_and_signing(desktop):
    d = desktop
    d.allow()
    assert d.run()["last_result"] == "synced"
    head = d.remote_head()
    hook = d.root / ".git/hooks/pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\nexit 1\n")
    hook.chmod(0o755)
    d.note("held.md")
    d.run(900)
    assert d.remote_head() == head
    hook.unlink()
    git(d.root, "config", "commit.gpgSign", "true")
    d.note("signed.md")
    assert d.run(900)["paused_reason"] == "signing"
    assert d.remote_head() == head


def test_many_files_make_a_short_waiting_list(desktop):
    d = desktop
    d.allow()
    for number in range(40):
        d.note(f"other/part {number}.bin")
    waits = {item["reason"]: item for item in d.run()["waits"]}
    assert (waits["unknown_folder"]["count"], len(waits["unknown_folder"]["paths"])) == (40, 5)


@pytest.mark.skipif(os.name == "nt", reason="uses a shell script as a slow network")
def test_closing_does_not_wait_for_a_slow_network(desktop, tmp_path):
    slow = tmp_path / "ssh"
    slow.write_text("#!/bin/sh\nexec sleep 60\n")
    slow.chmod(0o755)
    git(desktop.root, "config", "core.sshCommand", str(slow))
    stop = threading.Event()
    token = record_sync.background_git.set(stop)
    try:
        repo = record_sync._Repo(desktop.root)
        repo.env["GIT_SSH_COMMAND"] = str(slow)
        threading.Timer(1, stop.set).start()
        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            repo.run("fetch", "ssh://git@example.invalid/x.git", timeout=60)
        assert time.monotonic() - started < 2
    finally:
        record_sync.background_git.reset(token)


def test_worker_is_owned_by_window_and_joins(desktop, monkeypatch):
    d = desktop
    events = []

    class Thread:
        def __init__(self, *, target, name, daemon):
            assert name == "aikb-auto-sync" and daemon

        def start(self):
            events.append("start")

        def join(self, timeout):
            assert 0 < timeout <= 5
            assert d.owner._auto_sync_stop.is_set()
            events.append("join")

    monkeypatch.setattr(auto_sync, "threading", SimpleNamespace(Event=auto_sync.threading.Event, Lock=auto_sync.threading.Lock, Thread=Thread))
    assert not hasattr(d.owner, "_auto_sync_thread")
    window = SimpleNamespace(events=None)
    monkeypatch.setattr("aikb_app.backup_window.window_end.let_go", lambda window: None)
    d.owner.attach_backup_window(window, auto_sync=False)
    assert events == []
    d.owner.attach_backup_window(window)
    assert events == ["start"]
    d.owner.cancel_backup_work()
    d.owner.close_backup_work()
    assert events == ["start", "join"]


def test_mcp_does_not_start_a_worker_or_expose_actions(desktop):
    d = desktop
    d.allow()
    request = [
        dict(jsonrpc="2.0", id=1, method="initialize", params=dict(
            protocolVersion="2024-11-05", capabilities={}, clientInfo=dict(name="test", version="1"))),
        dict(jsonrpc="2.0", method="notifications/initialized"),
        dict(jsonrpc="2.0", id=2, method="tools/list"),
    ]
    observe = """
import sys
import threading
original = threading.Thread.start
def start(thread):
    if thread.name == "aikb-auto-sync":
        raise AssertionError("MCP started automatic sync")
    return original(thread)
threading.Thread.start = start
from aikb_app.main import mcp
raise SystemExit(mcp(sys.argv[1:]))
"""
    done = subprocess.run([sys.executable, "-B", "-c", observe, "--assistant", "claude-code", "--workspace", str(d.root)],
                          input="".join(json.dumps(msg) + "\n" for msg in request), text=True, capture_output=True, timeout=20)
    assert done.returncode == 0, done.stderr
    answers = [json.loads(line) for line in done.stdout.splitlines()]
    listed = next(reply["result"]["tools"] for reply in answers if reply.get("id") == 2)
    assert listed and not any(tool["name"].startswith("auto_sync") for tool in listed)


def test_consent_belongs_to_this_checkout(desktop):
    d = desktop
    d.allow()
    other = d.backend(d.repos.b)
    assert memory_store._workspace_id(d.root) == memory_store._workspace_id(other.workspace_dir)
    assert not auto_sync.state(other)["consent"]
    assert auto_sync.run_due(other, d.now, startup=True) is None


def test_lfs_raw_warning_and_unpublished_pointer_are_held(desktop, monkeypatch):
    d = desktop
    d.allow()
    file = d.note("lfs.md", "password: 7Testing!Example\n")
    pointer = b"version https://git-lfs.github.com/spec/v1\noid sha256:" + b"3" * 64 + b"\nsize 28\n"
    repo = record_sync._Repo(d.root)
    blob = repo.out("hash-object", "-w", "--stdin", data=pointer).strip()
    monkeypatch.setattr(notes_sync, "_blobs", lambda repo, paths, *args: {path: blob for path in paths})
    assert reasons(d.run()) == {"lfs.md": "secret"}
    assert d.save_group("lfs.md") == 1
    assert blob.decode() not in auto_sync.approved_notes(d.root)
    file.write_bytes(pointer)
    held = d.run(900)
    assert held["paused_reason"] == "waiting"
    assert reasons(held) == {"lfs.md": "unchecked"}
    assert not d.uploaded("lfs.md")


@pytest.mark.parametrize("path, raw, reason", [
    ("large.ini", b"x" * (notes_sync.LARGE + 1), "unchecked"),
    ("picture.png", b"\x89PNG\r\n\x1a\n\x00\x00\xff", "unchecked"),
    ("unknown.ini", b"\xffinvalid", "unchecked"),
    ("utf16.md", "password: 7Testing!Example".encode("utf-16"), "secret"),
    ("utf16.ini", "password: 7Testing!Example".encode("utf-16-be"), "secret"),
])
def test_history_holds_unchecked_and_utf16_even_after_deletion(desktop, path, raw, reason):
    d = desktop
    d.allow()
    d.note(path).write_bytes(raw)
    d.commit(path)
    (d.root / path).unlink()
    d.commit(path)
    head = d.remote_head()
    held = d.run()
    assert held["paused_reason"] == "waiting"
    assert reasons(held) == {path: reason}
    assert d.remote_head() == head
    assert d.bridge.sync_committed("origin", True)["status"] == "synced"
    assert d.remote_head() != head
    assert d.run(900)["waits"] == []


def test_ask_holds_a_secret_note_even_if_hash_would_be_clean(desktop, monkeypatch):
    d = desktop
    d.allow(notes="ask")
    d.note("ask.md", "password: 7Testing!Example")
    monkeypatch.setattr(notes_sync, "_blobs", lambda *args: pytest.fail("A note awaiting selection was hashed"))
    assert reasons(d.run()) == {"ask.md": "ask"}
    assert not d.uploaded("ask.md")


def test_windows_gh_helper_keeps_its_path():
    helper = r'!"C:\Program Files\GitHub CLI\gh.exe" auth git-credential'
    assert record_sync._quiet_helper(helper, windows=True) == "!'C:/Program Files/GitHub CLI/gh.exe' auth git-credential"
    assert record_sync._quiet_helper(r'!C:\bin\gh.exe auth git-credential', windows=True) == "!C:/bin/gh.exe auth git-credential"


@pytest.mark.skipif(os.name == "nt", reason="uses a POSIX commit hook")
def test_stop_kills_commit_hook_and_prevents_new_push(desktop, monkeypatch):
    d = desktop
    hook = d.root / ".git/hooks/pre-commit"
    hook.write_text("#!/bin/sh\ntouch hook-started\nexec sleep 60\n")
    hook.chmod(0o755)
    stop = auto_sync._StopEvent()

    def cancel():
        deadline = time.monotonic() + 4
        while not (d.root / "hook-started").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        stop.set()

    worker = threading.Thread(target=cancel)
    token = record_sync.background_git.set(stop)
    try:
        repo = record_sync._Repo(d.root)
        worker.start()
        with pytest.raises(subprocess.TimeoutExpired):
            repo.run("commit", "--allow-empty", "-m", "test hook")
        assert (d.root / "hook-started").exists()
        worker.join(1)
        monkeypatch.setattr(subprocess, "Popen", lambda *a, **kw: pytest.fail("Git started after stop"))
        with pytest.raises(record_sync.Stop, match="busy"):
            repo.run("push", "origin", "HEAD")
    finally:
        record_sync.background_git.reset(token)


def test_sync_now_success_and_safe_check_reads_local_changes(desktop):
    d = desktop
    synced = d.bridge.sync_committed("origin", True)
    assert synced["status"] == "synced" and not synced["pushed"]
    assert d.bridge.sync_overview()["safe"]
    memory_store.add(d.root, "personal", "Saved locally")
    assert not d.bridge.sync_overview()["safe"]
    assert d.bridge.sync_committed("origin", True)["status"] == "synced"
    assert d.bridge.sync_overview()["safe"]
    d.note("new.md")
    assert not d.bridge.sync_overview()["safe"]


def test_open_window_news_reports_overdue_without_file_changes(desktop):
    d = desktop
    d.allow()
    before = d.bridge.whats_new()
    assert before["sync_behind"] is False
    d.now += 86400
    after = d.bridge.whats_new()
    assert after["mark"] == before["mark"]
    assert after["sync_behind"] is True



def _window_functions(names, script):
    """Run the window callbacks with a small stand-in for their API and DOM."""
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is needed to exercise the window callbacks without a browser")
    window = Path(auto_sync.__file__).with_name("ui").joinpath("window.js").read_text(encoding="utf-8")
    functions = []
    for name in names:
        found = re.search(rf"^  (?:async )?function {name}\(.*?^  }}", window, re.M | re.S)
        assert found, name
        functions.append(found[0])
    result = subprocess.run([node, "-"], input="\n".join([*functions, script]), text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr


def test_window_manual_synced_is_success():
    _window_functions(["syncNow"], """
      const assert = require("node:assert/strict");
      let syncRemote = "origin", syncUpload = true, syncOutput, lastSyncSummary, lastSyncAt;
      const syncSkipped = [];
      const $ = () => null;
      const recordApi = () => ({sync_committed: async () => ({status: "synced", pushed: false})});
      const recordSyncText = () => "Everything is up to date.";
      const refreshOverview = async () => {};
      let toast;
      const showToast = (...args) => { toast = args; };
      syncNow().then(() => {
        assert.equal(lastSyncSummary, "Finished.");
        assert.deepEqual(toast, ["Sync finished.", "ok"]);
      });
    """)


def test_window_undo_is_offered_after_refresh_and_runs_immediately():
    _window_functions(["runSyncAction", "syncAgain", "neverSyncGroups"], """
      const assert = require("node:assert/strict");
      let syncing = false, readingSync = false, syncSkipped, toast, refreshes = 0, undone = false;
      const view = "mem", document = {activeElement: {}}, mainEl = {querySelectorAll: () => []};
      const readSyncOverview = async () => { assert(syncing); refreshes++; };
      const showToast = (...values) => { toast = values; assert(!values[3] || !syncing); };
      const recordApi = () => ({
        sync_never: async (paths, ids, seen) => {
          assert.deepEqual(seen, {group: "visible"});
          return {status: "ok", skipped: [], patterns: ["/local.md"]};
        },
        sync_again: async patterns => { assert.deepEqual(patterns, ["/local.md"]); undone = true; return {status: "ok"}; }
      });
      neverSyncGroups([{id: "group", seen: "visible"}]).then(async () => {
        assert.equal(refreshes, 1);
        assert.equal(toast[3].label, "Undo");
        await toast[3].onClick();
        assert(undone);
        assert.equal(refreshes, 2);
      });
    """)


def test_window_partial_note_review_preserves_filter():
    _window_functions(["decideNoteReviewAll"], """
      const assert = require("node:assert/strict");
      const remaining = {id: "note", rows: [{position: 2}]};
      let noteReview = {show: "warning", groups: [{id: "note", rows: [
        {position: 1, checked: true, text: "first"}, {position: 2, checked: false}
      ]}]};
      const noteEdits = new Map(), navigationVersion = 0, view = "notes", openNote = false;
      const showToast = () => {}, loadNotes = async () => {}, withNoteEdits = group => group;
      const recordApi = () => ({
        note_memory_decide_many: async selections => {
          assert.equal(selections[0].selection.length, 1);
          return {problems: [], count: 1, notes: 1};
        },
        note_memory_groups: async () => ({groups: [remaining]})
      });
      const noteAction = async (action, finish) => finish(await action());
      decideNoteReviewAll(noteReview, false).then(() => {
        assert.equal(noteReview.show, "warning");
        assert.deepEqual(noteReview.groups[0].rows, remaining.rows);
      });
    """)


def test_window_poll_updates_status_without_replacing_auto_sync_form():
    _window_functions(["showSyncOverview", "watchNews"], """
      const assert = require("node:assert/strict");
      const focusedSelect = {};
      const document = {activeElement: focusedSelect, querySelector: () => null};
      const autoSync = {schedule: "15min", consent: true, paused_reason: "waiting"};
      const syncOverview = {status: "ok"};
      let shownSyncGroups = JSON.stringify(syncOverview), updates = 0, reads = 0;
      const view = "sync", syncing = false, records = {git_remote: {has_remote: true}};
      const card = {dataset: {schedule: "15min", consent: "true"}, replaceWith() { assert.fail("Replaced the form"); }};
      const status = {dataset: {state: "{}"}, contains: () => false, replaceWith(next) { assert.equal(next, "waiting"); updates++; }};
      const groups = {
        dataset: {reading: "yes"}, contains: () => false,
        replaceWith(next) { assert.equal(next, "groups"); delete this.dataset.reading; }
      };
      const nodes = {"auto-sync": card, "auto-sync-status": status, "sync-state-line": {}, "sync-groups": groups, "btn-sync": {}};
      const $ = id => nodes[id], mainEl = {querySelector: () => null};
      const syncStateLine = () => "", drawAutoSyncStatus = () => autoSync.paused_reason, drawSyncGroups = () => "groups";
      const catchUp = async () => {}, loadFeedback = async () => {}, setTimeout = () => {};
      const readSyncOverview = async () => { reads++; showSyncOverview(); };
      watchNews().then(() => {
        assert.equal(reads, 1);
        assert.equal(updates, 1);
        assert.equal(groups.dataset.reading, undefined);
      });
    """)


def test_window_unconfirmed_schedule_and_note_choice_survive_redraw():
    _window_functions(["drawAutoSync"], """
      const assert = require("node:assert/strict");
      const autoSync = {consent: false, schedule: "15min", notes: "send"};
      const autoSchedules = [["15min", "15 minutes"], ["hour", "Hourly"], ["day", "Daily"]];
      let autoDraft = {}, fields = {};
      const el = (tag, attrs) => {
        const element = {dataset: {}, addEventListener(type, action) { this[type] = action; }};
        if (tag === "select") fields[attrs.id] = element;
        return element;
      };
      const put = () => {}, drawAutoSyncStatus = () => {}, actionBtn = () => {}, Option = function () {};
      drawAutoSync();
      fields["auto-sync-when"].value = "day";
      fields["auto-sync-notes"].value = "ask";
      fields["auto-sync-notes"].change();
      drawAutoSync();
      assert.equal(fields["auto-sync-when"].value, "day");
      assert.equal(fields["auto-sync-notes"].value, "ask");
    """)


def test_oversized_commit_pauses_with_path_even_with_a_clean_worktree(desktop, monkeypatch):
    d = desktop
    d.allow()
    monkeypatch.setattr(notes_sync, "LARGE_FILE", 4096)
    d.note("oversized.md", "x" * 4097)
    d.commit("oversized.md")
    assert d.bridge.sync_overview()["groups"] == []
    held = d.run()
    assert held["status"] == "paused" and held["paused_reason"] == "waiting"
    assert reasons(held) == {"oversized.md": "too_large"}
    assert not d.uploaded("oversized.md")
