"""Folder changes use native choices, existing locks, and temporary workspaces."""
import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from aikb_app import first_steps, folder_change, inbox, main, memory_store, note_dates, old_guides, platform_dirs, semantic, upgrade
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.folder_change import BUSY, OPEN_FOLDER, OTHER_DISK
from aikb_app.m1.mcp_adapter import AikbM1McpAdapter, StdioMcpServer
from aikb_app.m1.service import AikbM1Service


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.setenv("AIKB_APP_HOME", str(tmp_path / "app-home"))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setattr(semantic, "warm", lambda: None)
    source = tmp_path / "my AIKB"
    memory_store.create_workspace(source)
    git(source, "init", "-q")
    backend = Aikb2PreviewBackend(source, tmp_path / "staging", tmp_path / "state")
    bridge = Aikb2JsBridge(backend)
    platform_dirs.remember_workspace(source)
    parent = tmp_path / "new place"
    parent.mkdir()
    backend.set_backup_dialogs(lambda *_args, **_kwargs: [str(parent)])
    return SimpleNamespace(source=source, parent=parent, target=parent / source.name, bridge=bridge, backend=backend)


def rename_folder(source, target):
    """What a person does in the file manager: Windows refuses while a program still has something open there, so try again."""
    end = time.monotonic() + 10
    while True:
        try:
            return os.rename(source, target)
        except PermissionError:
            if time.monotonic() >= end:
                raise
            time.sleep(0.1)


def move(ws):
    preview = ws.bridge.folder_prepare("move")
    assert preview["status"] == "ready", preview
    return ws.bridge.folder_run(preview["change_id"])


def test_move_keeps_workspace_and_local_data(workspace):
    ws = workspace
    ws.backend.set_assistant_access("codex", "read-write", ["personal"])
    note = ws.source / "notes.md"
    note.write_text("My notes", encoding="utf-8")
    grants = ws.backend.m1.get_grants()
    memory_store.add(ws.source, "personal", "I prefer black tea.")
    assert inbox.propose(ws.backend.m1, "codex", "personal", "I like short walks.") == ("Sent for review", False)
    first_steps.begin(ws.source)
    local = memory_store._store(ws.source).local
    waiting = list((local / "inbox").glob("*.json"))
    assert len(waiting) == 1
    git(ws.source, "add", "notes.md")
    git(ws.source, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "Keep notes")
    head = git(ws.source, "rev-parse", "HEAD")
    config = platform_dirs.load_config()
    config["wsl_setup"] = {"mode": "single", "workspace": str(ws.source)}
    platform_dirs.save_config(config)

    result = move(ws)
    assert result["status"] == "ok", result
    assert not ws.source.exists()
    assert platform_dirs.configured_workspace() == ws.target
    assert platform_dirs.load_config()["wsl_setup"]["workspace"] == str(ws.target)
    assert (ws.target / note.name).read_text() == "My notes"
    assert git(ws.target, "rev-parse", "HEAD") == head
    assert memory_store._store(ws.target).local == local
    assert first_steps.look(ws.target) == {"local": False}
    assert [m["value"] for m in memory_store.recall(ws.target, {"personal"})["memories"]] == ["I prefer black tea."]
    reopened = AikbM1Service(ws.target, ws.backend.staging_dir, create=False)
    assert reopened.get_grants() == grants
    assert json.loads(waiting[0].read_text())["text"] == "I like short walks."
    assert "open it again" in ws.bridge.record_add("personal", "Late save")["message"]
    assert not ws.source.exists()


def test_different_device_refused_before_rename(workspace, monkeypatch):
    ws = workspace
    stat = Path.stat

    def other_device(path, *args, **kwargs):
        info = stat(path, *args, **kwargs)
        return SimpleNamespace(st_dev=info.st_dev + 1, st_mode=info.st_mode) if path == ws.parent else info

    monkeypatch.setattr(Path, "stat", other_device)
    with patch("aikb_app.folder_change.os.rename") as rename:
        assert ws.bridge.folder_prepare("move")["message"] == OTHER_DISK
    rename.assert_not_called()


@pytest.mark.parametrize(("case", "message"), [
    ("exists", "already there"), ("inside", "outside your AIKB"), ("repo", "other Git repository"),
    ("app-data", "own app-data folder"),
])
def test_bad_destination(workspace, case, message):
    ws = workspace
    if case == "exists":
        ws.target.mkdir()
    elif case == "inside":
        ws.backend.set_backup_dialogs(lambda *_a, **_kw: [str(ws.source)])
    elif case == "repo":
        git(ws.parent, "init", "-q")
    else:
        ws.backend.set_backup_dialogs(lambda *_a, **_kw: [str(platform_dirs.base_dir())])
    assert message in ws.bridge.folder_prepare("move")["message"]
    assert ws.source.is_dir()


@pytest.mark.parametrize("lock", ["save", "sync", "upgrade"])
def test_move_refuses_held_lock(workspace, lock):
    ws = workspace
    store = memory_store._store(ws.source)
    locks = {
        "save": memory_store._app_lock(store.local, wait=False),
        "sync": upgrade.operation_lock(store.local / "sync.lock"),
        "upgrade": upgrade.operation_lock(upgrade.lock_path(ws.source, ws.source / ".git")),
    }
    with locks[lock]:
        assert "finish" in move(ws)["message"]
    assert ws.source.is_dir() and not ws.target.exists()


def test_remember_error_rolls_back(workspace):
    ws = workspace
    with patch.object(platform_dirs, "remember_workspace", side_effect=OSError("can't save")):
        assert "moved back" in move(ws)["message"]
    assert ws.source.is_dir() and not ws.target.exists()
    assert platform_dirs.configured_workspace() == ws.source


@pytest.mark.parametrize(("error", "message"), [
    (OSError(errno.EXDEV, "other disk"), OTHER_DISK),
    (PermissionError(errno.EACCES, "open folder"), OPEN_FOLDER),
])
def test_rename_errors_leave_source(workspace, error, message):
    ws = workspace
    with patch("aikb_app.folder_change.os.rename", side_effect=error) as rename:
        assert move(ws)["message"] == message
    rename.assert_called_with(ws.source, ws.target)
    assert ws.source.is_dir() and not ws.target.exists()


def test_windows_waits_for_a_file_held_for_a_moment(workspace):
    ws, real, tries = workspace, os.rename, []

    def rename(source, target):
        tries.append(1)
        if len(tries) < 3:
            raise PermissionError(errno.EACCES, "scanner")
        real(source, target)

    with patch("aikb_app.folder_change.os.rename", side_effect=rename), \
            patch("aikb_app.folder_change.RENAME_WAIT", 2):
        assert move(ws)["status"] == "ok"
    assert len(tries) == 3 and ws.target.is_dir()


def test_switch_requires_existing_2_0_and_blocks_window(workspace):
    ws = workspace
    assert "AIKB 2.0" in ws.bridge.folder_prepare("use")["message"]
    AikbM1Service(ws.parent, ws.backend.staging_dir)
    assert "AIKB 2.0" in ws.bridge.folder_prepare("use")["message"]
    other = ws.parent / "2.0"
    memory_store.create_workspace(other)
    ws.backend.set_backup_dialogs(lambda *_a, **_kw: [str(other)])
    preview = ws.bridge.folder_prepare("use")
    assert preview["status"] == "ready"
    assert "waiting suggestions" in preview["text"]
    assert ws.bridge.folder_run(preview["change_id"])["status"] == "ok"
    assert platform_dirs.configured_workspace() == other
    assert ws.source.is_dir()
    assert ws.bridge.set_capture_paused(True)["status"] == "error"


def test_old_service_and_mcp_cannot_save_at_old_path(workspace, capsys):
    ws = workspace
    mcp = AikbM1McpAdapter(ws.source, ws.backend.staging_dir, "codex")
    ws.backend.set_assistant_access("codex", "read-write", ["personal"])
    assert move(ws)["status"] == "ok"
    message = platform_dirs.missing_workspace(ws.source)
    assert mcp.aikb_remember("I prefer tea.", domain="notes") == (message, True)
    assert mcp.service.assistant_save_preference("codex", "I prefer tea.", domain="personal")["reason"] == message
    with pytest.raises(platform_dirs.MissingWorkspace):
        mcp.service.set_capture_paused(True)
    with pytest.raises(platform_dirs.MissingWorkspace):
        memory_store.add(ws.source, "personal", "A late save")
    assert main.mcp(["--assistant", "codex", "--workspace", str(ws.source)]) == 2
    assert message in capsys.readouterr().err
    assert not ws.source.exists()


def test_missing_at_start_shows_recovery_without_creating_folder(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("AIKB_APP_HOME", str(tmp_path / "app-home"))
    missing = tmp_path / "missing"
    platform_dirs.remember_workspace(missing)
    monkeypatch.setattr(main.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(main, "candidate_workspaces", lambda: [])
    picker = MagicMock()
    webview = SimpleNamespace(create_window=picker, start=MagicMock())
    monkeypatch.setitem(sys.modules, "webview", webview)
    assert main.gui([]) == 0
    welcome = picker.call_args.kwargs["js_api"]
    message = platform_dirs.missing_workspace(missing)
    assert welcome.info()["missing"] == message
    assert welcome.use_workspace(str(missing), create=True)["message"] == message
    assert main.mcp(["--assistant", "codex"]) == 2
    assert message in capsys.readouterr().err
    assert not missing.exists()


def test_change_id_must_be_real_and_can_only_be_used_once(workspace):
    ws = workspace
    assert ws.bridge.folder_run("invented")["status"] == "error"
    preview = ws.bridge.folder_prepare("move")
    token = preview["change_id"]
    ws.target.mkdir()  # a conflict after the preview must be checked again
    assert "already there" in ws.bridge.folder_run(token)["message"]
    ws.target.rmdir()
    assert ws.bridge.folder_run(token)["message"] == "Choose the folder again."
    assert ws.source.is_dir()


@pytest.mark.parametrize("cut", ["before", "after", "both", "neither"])
def test_startup_recovers_interrupted_move(workspace, monkeypatch, capsys, cut):
    ws = workspace
    class Interrupted(BaseException):
        pass

    rename = os.rename
    def interrupted(source, target):
        if cut == "after":
            rename(source, target)
        raise Interrupted

    with patch.object(folder_change.os, "rename", interrupted), pytest.raises(Interrupted):
        move(ws)
    if cut == "both":
        import shutil
        shutil.copytree(ws.source, ws.target)
    elif cut == "neither":
        rename(ws.source, ws.parent / "somewhere else")
    assert platform_dirs.configured_workspace() == ws.source

    monkeypatch.setattr(main.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(main, "candidate_workspaces", lambda: [])
    picker = MagicMock()
    monkeypatch.setitem(sys.modules, "webview", SimpleNamespace(create_window=picker, start=MagicMock()))
    with patch("aikb_app.app.launch_desktop", return_value=0) as launch, \
            patch("aikb_app.m1.mcp_adapter.main", return_value=0) as serve:
        if cut in ("both", "neither"):
            assert main.mcp(["--assistant", "codex"]) == 2
            assert "can't find your folder" in capsys.readouterr().err
            serve.assert_not_called()
            assert main.gui(["--measure-ready"]) == 1
            launch.assert_not_called()
            assert picker.call_args.kwargs["js_api"].info()["missing"]
            assert folder_change._move_record().exists()
        else:
            expected = ws.target if cut == "after" else ws.source
            if cut == "after":
                assert main.mcp(["--assistant", "codex"]) == 0
                assert serve.call_args.args[0][:2] == ["--workspace", str(expected)]
            assert main.gui(["--measure-ready"]) == 0
            assert launch.call_args.args[0].workspace_dir == expected
            assert platform_dirs.configured_workspace() == expected
            assert not folder_change._move_record().exists()


def test_reader_cannot_publish_location_after_rename(workspace, monkeypatch):
    ws = workspace
    local = memory_store._store(ws.source).local
    marker = local / "location.json"
    original = marker.read_bytes()
    locate = memory_store._location

    def relocate(path, workspace_id=None):
        if path == ws.source and workspace_id:
            # The other process has acquired the save lock after this reader chose its local state.
            with memory_store._app_lock(local, wait=False):
                rename_folder(ws.source, ws.target)
        return locate(path, workspace_id)

    monkeypatch.setattr(memory_store, "_location", relocate)
    memory_store._store(ws.source)
    assert marker.read_bytes() == original
    assert memory_store._store(ws.target).local == local


def test_location_write_uses_move_lock(workspace):
    ws = workspace
    local = memory_store._store(ws.source).local
    marker = local / "location.json"
    marker.unlink()
    with memory_store._app_lock(local, wait=False):
        memory_store._store(ws.source)
        assert not marker.exists()
    memory_store._store(ws.source)
    assert json.loads(marker.read_bytes())["directory"] == list(memory_store._directory_id(ws.source))


@pytest.mark.parametrize("explicit", [False, True])
def test_switch_blocks_only_default_windows_and_assistants(workspace, monkeypatch, explicit):
    ws = workspace
    other_window = Aikb2PreviewBackend(ws.source, ws.backend.staging_dir, ws.backend.state_dir, create=False)
    other_window._explicit_workspace = explicit
    bridge = Aikb2JsBridge(other_window)
    ws.backend.set_assistant_access("codex", "read-write", ["personal"])
    other = ws.parent / "other"
    memory_store.create_workspace(other)
    ws.backend.set_backup_dialogs(lambda *_a, **_kw: [str(other)])
    adapter = AikbM1McpAdapter(ws.source, ws.backend.staging_dir, "codex")

    def serve(_argv, **_kwargs):
        preview = ws.bridge.folder_prepare("use")
        assert ws.bridge.folder_run(preview["change_id"])["status"] == "ok"
        saved = bridge.record_add("Late window save", "personal")
        message, error = adapter.aikb_remember("I prefer tea.", domain="personal")
        if explicit:
            assert saved["status"] == "ok", saved
            assert not error, message
        else:
            assert saved["message"] == "Your AIKB folder changed. Close this and open it again."
            assert (message, error) == ("Your AIKB folder changed. Restart this assistant.", True)
            assert adapter.aikb_search("tea")[1] is False
        return 0

    monkeypatch.setattr("aikb_app.m1.mcp_adapter.main", serve)
    args = ["--workspace", str(ws.source)] if explicit else []
    assert main.mcp(["--assistant", "codex", *args]) == 0


def test_find_my_folder_rejects_empty_and_retry_opens_reconnected_drive(workspace):
    ws = workspace
    opened = []
    rename_folder(ws.source, ws.target)
    recovery = main.WelcomeBridge(opened.append, missing=ws.source)
    empty = ws.parent / "empty mount"
    empty.mkdir()
    assert recovery.use_workspace(str(empty))["status"] == "error"
    assert not list(empty.iterdir())
    (empty / ".aikb").mkdir()
    (empty / ".aikb" / "workspace.json").write_text("{}")
    assert recovery.use_workspace(str(empty))["status"] == "error"
    assert recovery.retry_workspace()["status"] == "error"
    assert platform_dirs.configured_workspace() == ws.source
    rename_folder(ws.target, ws.source)
    assert recovery.retry_workspace()["status"] == "ok"
    assert opened == [ws.source]


def test_find_my_folder_can_open_a_legacy_workspace(workspace):
    ws = workspace
    legacy = ws.parent / "legacy"
    legacy.mkdir()
    (legacy / "_index.md").write_text("# AIKB")
    opened = []
    recovery = main.WelcomeBridge(opened.append, missing=ws.source)
    assert recovery.use_workspace(str(legacy))["status"] == "ok"
    assert opened == [legacy]
    assert not (legacy / ".aikb").exists()


def test_cloud_move_warns_but_can_proceed(workspace):
    ws = workspace
    cloud = ws.parent / "OneDrive"
    cloud.mkdir()
    ws.backend.set_backup_dialogs(lambda *_a, **_kw: [str(cloud)])
    preview = ws.bridge.folder_prepare("move")
    assert preview["status"] == "ready"
    assert "a cloud service copies, such as OneDrive or iCloud" in preview["text"]
    assert ws.bridge.folder_run(preview["change_id"])["status"] == "ok"
    assert (cloud / ws.source.name).is_dir()


def test_guide_save_holds_move_lock(workspace, monkeypatch):
    ws = workspace
    folder = old_guides.Folder(ws.source)
    guide = SimpleNamespace(file="docs/a-guide.md")
    path = folder.file(guide)
    path.parent.mkdir()
    path.write_bytes(b"before")
    save = old_guides._save

    def racing_save(*args, **kwargs):
        assert move(ws)["message"] == BUSY
        return save(*args, **kwargs)

    monkeypatch.setattr(old_guides, "_save", racing_save)
    folder.save(guide, b"before", b"after")
    assert path.read_bytes() == b"after"
    assert move(ws)["status"] == "ok"
    assert not ws.source.exists()


def test_real_mcp_session_saves_progress_and_reads_meld(workspace):
    ws = workspace
    ws.backend.set_assistant_access("codex", "read-write", ["personal"])
    adapter = AikbM1McpAdapter(ws.source, ws.backend.staging_dir, "codex")
    session = StdioMcpServer(adapter).meld_session
    text, error = session.call("aikb_progress", dict(scope="personal", state="working", summary="Built it"))
    assert not error, text
    text, error = session.call("aikb_mind_meld", {})
    assert not error and "Built it" in text


def test_busy_git_reader_refuses_move_and_readers_resume(workspace, monkeypatch):
    ws = workspace
    entered, release = threading.Event(), threading.Event()

    def reading(*args, **kwargs):
        entered.set()
        assert release.wait(5)
        return {}

    monkeypatch.setattr(note_dates, "_history", reading)
    monkeypatch.setattr(note_dates, "_rests_on", lambda root: ("git",))
    monkeypatch.setattr(folder_change, "FINISH_WAIT", 0.3)
    warmup = ws.backend.m1.note_warmup
    done = note_dates._folder(ws.source).refresh(force=True)
    try:
        assert entered.wait(5)
        assert move(ws)["message"] == BUSY
        assert ws.source.is_dir()
        assert warmup.stop.is_set()
        assert ws.backend.m1.note_warmup is not warmup
    finally:
        release.set()
        assert done.wait(5)
    monkeypatch.setattr(folder_change, "FINISH_WAIT", 10)  # a busy computer needs longer than the short wait above
    assert move(ws)["status"] == "ok"


def test_move_waits_for_a_slow_git_reader(workspace, monkeypatch):
    ws = workspace
    entered, ended, release = threading.Event(), [], threading.Event()

    def reading(*args, stopped, **kwargs):
        entered.set()
        while not stopped() and not release.wait(0.01):
            pass
        release.wait(1.5)  # the Git command that was running when the move began
        ended.append(ws.source.is_dir())
        return {}

    monkeypatch.setattr(note_dates, "_history", reading)
    monkeypatch.setattr(note_dates, "_rests_on", lambda root: ("git",))
    done = note_dates._folder(ws.source).refresh(force=True)
    try:
        assert entered.wait(5)
        assert move(ws)["status"] == "ok"
        assert ended == [True]  # it ended first, while the folder was still in its old place
    finally:
        release.set()
        assert done.wait(5)


def test_dates_come_back_after_a_refused_move(workspace, monkeypatch):
    ws = workspace
    entered, release = threading.Event(), threading.Event()
    known = {("a.md", "text"): (1, False)}

    def reading(*args, stopped, **kwargs):
        if entered.is_set():
            return known
        entered.set()
        while not stopped() and not release.wait(0.01):
            pass
        release.wait(10)
        return {}

    monkeypatch.setattr(folder_change, "FINISH_WAIT", 3)  # long enough that the reader is told to stop on a slow computer
    monkeypatch.setattr(note_dates, "_history", reading)
    monkeypatch.setattr(note_dates, "_rests_on", lambda root: ("git",))
    folder = note_dates._folder(ws.source)
    done = folder.refresh(force=True)
    try:
        assert entered.wait(5)
        assert move(ws)["message"] == BUSY
    finally:
        release.set()  # the cancelled read ends after reading was allowed again
        assert done.wait(5)
    if again := folder.refresh():
        assert again.wait(5)
    assert folder.dates == known


def test_guide_removal_can_be_undone_after_move(workspace):
    ws = workspace
    guide = SimpleNamespace(file="AGENTS.md", name="Agent instructions")
    folder = old_guides.Folder(ws.source)
    path = folder.file(guide)
    path.write_bytes(b"before")
    backup = old_guides._kept(folder.real(guide), folder)
    old_guides._keep(backup, [(b"before", b"after")])
    folder.save(guide, b"before", b"after")
    assert move(ws)["status"] == "ok"
    relocated = old_guides.Folder(ws.target)
    assert ws.backend._put_back(guide, relocated)["status"] == "ok"
    assert relocated.file(guide).read_bytes() == b"before"


def test_completion_includes_new_path(workspace):
    assert move(workspace)["path"] == str(workspace.target)


def test_window_opened_with_workspace_setting_changes_nothing(workspace):
    ws = workspace
    ws.backend._explicit_workspace = True
    for choice in ("move", "use"):
        assert "--workspace" in ws.bridge.folder_prepare(choice)["message"]
    assert ws.source.is_dir() and not folder_change._move_record().exists()


def test_parent_that_cannot_be_flushed_blocks_nothing(workspace):
    ws = workspace
    with patch.object(folder_change, "sync_dir", side_effect=PermissionError("no reading")):
        assert move(ws)["status"] == "ok"
        assert platform_dirs.configured_workspace() == ws.target
        write_record(ws)
        folder_change.recover_move()
    assert not folder_change._move_record().exists()


def test_link_from_the_old_place_is_the_same_folder(workspace):
    ws = workspace
    assert move(ws)["status"] == "ok"
    try:
        ws.source.symlink_to(ws.target, target_is_directory=True)
    except OSError:
        pytest.skip("no links here")
    write_record(ws)
    folder_change.recover_move()
    assert platform_dirs.configured_workspace() == ws.target and not folder_change._move_record().exists()


def test_a_move_left_by_another_aikb_does_not_change_the_choice(workspace, tmp_path):
    ws = workspace
    assert move(ws)["status"] == "ok"
    write_record(ws)
    other = tmp_path / "other"
    other.mkdir()
    platform_dirs.remember_workspace(other)
    folder_change.recover_move()
    assert platform_dirs.configured_workspace() == other


def test_opening_a_restored_folder_sets_an_unfinished_move_aside(workspace, tmp_path):
    ws = workspace
    moving = memory_store._workspace_id(ws.source)
    folder_change._move_record().write_text(json.dumps({"from": str(ws.source), "to": str(ws.target), "workspace": moving}))
    other = tmp_path / "restored"
    other.mkdir()
    ws.backend._backup_state()["finished"] = str(other)
    assert ws.backend.open_finished_folder()["status"] == "ok"
    assert platform_dirs.configured_workspace() == other and not folder_change._move_record().exists()


def test_a_folder_that_just_moved_is_not_chosen_by_its_old_place(workspace):
    ws = workspace
    rename_folder(ws.source, ws.target)
    write_record(ws)
    with pytest.raises(platform_dirs.MissingWorkspace):
        folder_change.choose_workspace(ws.source)
    folder_change.recover_move()
    assert platform_dirs.configured_workspace() == ws.target


def write_record(ws):
    folder_change._move_record().write_text(json.dumps({
        "from": str(ws.source), "to": str(ws.target), "workspace": memory_store._workspace_id(ws.target)}), encoding="utf-8")


def test_writer_that_passed_first_check_cannot_save_after_move(workspace, monkeypatch):
    from contextlib import contextmanager
    ws = workspace
    entered, release = threading.Event(), threading.Event()
    app_lock = memory_store._app_lock
    errors = []

    @contextmanager
    def pause_writer(local, *, wait):
        if threading.current_thread() is writer and wait:
            entered.set()
            assert release.wait(5)
        with app_lock(local, wait=wait):
            yield

    def save():
        try:
            memory_store.add(ws.source, "personal", "Late save")
        except Exception as exc:
            errors.append(exc)

    monkeypatch.setattr(memory_store, "_app_lock", pause_writer)
    writer = threading.Thread(target=save)
    writer.start()
    try:
        assert entered.wait(5)
        assert move(ws)["status"] == "ok"
    finally:
        release.set()
        writer.join(5)
    assert not writer.is_alive()
    assert len(errors) == 1 and isinstance(errors[0], platform_dirs.MissingWorkspace)
    assert not ws.source.exists()
    assert memory_store.recall(ws.target, {"personal"})["memories"] == []


def test_current_workspace_accepts_aliases_and_unusable_config(workspace):
    ws = workspace
    alias = ws.parent / "alias"
    try:
        alias.symlink_to(ws.source, target_is_directory=True)
    except OSError:  # Windows may require permission to create symlinks.
        alias = ws.source / ".." / ws.source.name
    other = ws.parent / "other"
    other.mkdir()
    token = platform_dirs.workspace_client.set("desktop")
    try:
        for config in ({}, {"workspace": str(ws.target)}, {"workspace": str(alias)}):
            platform_dirs.save_config(config)
            platform_dirs.require_current(ws.source)
        with patch.object(os.path, "samefile", side_effect=OSError):
            platform_dirs.require_current(ws.source)
        platform_dirs.config_path().write_text("{", encoding="utf-8")
        platform_dirs.require_current(ws.source)
        with pytest.raises(platform_dirs.MissingWorkspace):
            platform_dirs.require_current(ws.target)
        platform_dirs.remember_workspace(other)
        with pytest.raises(platform_dirs.WorkspaceChanged):
            platform_dirs.require_current(ws.source)
    finally:
        platform_dirs.workspace_client.reset(token)


def test_explicit_launches_ignore_unrelated_move(workspace, monkeypatch):
    ws = workspace
    record = folder_change._move_record()
    record.write_text(json.dumps({
        "from": str(ws.source), "to": str(ws.target),
        "workspace": memory_store._workspace_id(ws.source),
    }), encoding="utf-8")
    rename_folder(ws.source, ws.parent / "offline")
    other = ws.parent / "other"
    memory_store.create_workspace(other)
    args = ["--workspace", str(other)]
    monkeypatch.setattr(main.platform, "system", lambda: "Darwin")
    with patch("aikb_app.app.launch_desktop", return_value=0) as launch, \
            patch("aikb_app.m1.mcp_adapter.main", return_value=0) as serve:
        assert main.mcp(["--assistant", "codex", *args]) == 0
        assert serve.call_args.args[0][:2] == args
        assert main.gui(["--measure-ready", *args]) == 0
        assert launch.call_args.args[0].workspace_dir == other
        assert main.mcp(["--assistant", "codex", "--workspace", str(ws.source)]) == 2
    assert record.exists()


def test_undeletable_completed_move_allows_recovery_picker_and_next_move(workspace):
    ws = workspace
    record = folder_change._move_record()
    record.write_text(json.dumps({
        "from": str(ws.source), "to": str(ws.target),
        "workspace": memory_store._workspace_id(ws.source),
    }), encoding="utf-8")
    rename_folder(ws.source, ws.target)
    unlink = Path.unlink

    def deny_record(path, *args, **kwargs):
        if path == record:
            raise PermissionError("record in use")
        return unlink(path, *args, **kwargs)

    with patch.object(Path, "unlink", deny_record):
        folder_change.recover_move()
        assert platform_dirs.configured_workspace() == ws.target
        folder_change.recover_move()
        next_path = ws.parent / "next"
        folder_change._change(ws.target, next_path, True)
        assert platform_dirs.configured_workspace() == next_path
        assert next_path.is_dir()
        assert record.exists()
        other = ws.parent / "other"
        memory_store.create_workspace(other)
        folder_change.choose_workspace(other)
        folder_change.recover_move()
        assert platform_dirs.configured_workspace() == other
    folder_change.recover_move()
    assert not record.exists()


def test_move_flushes_both_parents_before_saving_config(workspace):
    ws = workspace
    record = folder_change._move_record()
    remember = platform_dirs.remember_workspace
    synced = []

    def flush(path):
        assert not ws.source.exists() and ws.target.is_dir()
        assert record.exists()
        synced.append(path)

    def save(path, **kwargs):
        assert set(synced) == {ws.source.parent, ws.target.parent}
        assert record.exists()
        return remember(path, **kwargs)

    with patch.object(folder_change, "sync_dir", side_effect=flush, create=True), \
            patch.object(platform_dirs, "remember_workspace", side_effect=save):
        assert move(ws)["status"] == "ok"
    assert not record.exists()
