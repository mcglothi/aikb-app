"""The Mac update path with local responses, fake verification tools and no GUI."""
from hashlib import sha256
from http.client import IncompleteRead
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
from urllib import request
import zipfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app import BUNDLE_ID, cli, filelock, folder_change, update_install as install, updates
from aikb_app.app import Aikb2JsBridge
from aikb_app.m1.mcp_adapter import StdioMcpServer

ON_MAC = pytest.mark.skipif(sys.platform != "darwin", reason="runs the real helper, which uses Mac tools")
VERSION = "2.0.0-rc.7"
TAG = "v" + VERSION
NAME = f"AIKB-{VERSION}-macos-arm64.zip"
DATA = b"an archive in transit"
SUM = f"{sha256(DATA).hexdigest()}  {NAME}\n".encode()
ACTIONS = {"updates_install", "updates_install_state", "updates_install_cancel", "updates_install_restart"}


def executable(bundle, version=VERSION, *, fail=False):
    exe = bundle / install.EXE
    exe.parent.mkdir(parents=True, exist_ok=True)
    answer = json.dumps({"app": "AIKB", "version": version})
    exe.write_text("#!/bin/sh\n" + ("exit 1\n" if fail else f"printf '%s\\n' '{answer}'\n"))
    exe.chmod(0o700)
    return exe


@pytest.fixture
def app(tmp_path, monkeypatch):
    if os.name == "nt":
        pytest.skip("the Mac updater; Windows has its own tests")
    parent = tmp_path.resolve() / "a folder with 'quotes'"
    old = parent / "My AIKB's copy.app"
    exe = executable(old, "2.0.0-rc.6")
    parent.chmod(0o755)  # AIKB refuses a folder that is open to everyone, whatever the computer's default is
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(install.platform_dirs, "state_dir", lambda: tmp_path / "state")
    return old


class Answer(io.BytesIO):
    def __init__(self, data, *, size=None, url="https://github.com/"):
        super().__init__(data)
        self.headers = {"Content-Length": str(size)} if size is not None else {}
        self.url = url

    def geturl(self):
        return self.url


def download(sums=SUM, answer=None, *, cancelled=lambda: False, progress=lambda *_: None):
    def fetch(url):
        assert url in {f"https://github.com/{updates.PROJECT}/releases/download/{TAG}/{name}"
                       for name in ("SHA256SUMS", NAME)}
        if url.endswith("SHA256SUMS"):
            return Answer(sums)
        return answer if answer is not None else Answer(DATA, size=len(DATA))
    return install.download(TAG, fetch=fetch, progress=progress, cancelled=cancelled)


@pytest.mark.parametrize("sums, match", [
    (SUM.replace(sha256(DATA).hexdigest().encode(), b"0" * 64), "does not match"),
    (SUM.replace(NAME.encode(), b"other-" + NAME.encode()), "one checksum"),
    (SUM * 2, "one checksum"),
    (b"x" * (install.SUM_LIMIT + 1), "too large"),
])
def test_checksum(app, sums, match):
    with pytest.raises(install.Refused, match=match):
        download(sums)
    assert list(app.parent.iterdir()) == [app]


@pytest.mark.parametrize("answer, match", [
    (Answer(DATA, size=len(DATA) + 1), "cut short"),
    (Answer(DATA, size=install.LIMIT + 1), "too large"),
    (Answer(DATA, url="http://github.com/"), "insecure"),
])
def test_failed_response(app, answer, match):
    with pytest.raises(install.Refused, match=match):
        download(answer=answer)
    assert list(app.parent.iterdir()) == [app]


def test_cut_connection(app):
    class Cut(Answer):
        def read(self, size):
            raise IncompleteRead(b"some bytes")

    with pytest.raises(IncompleteRead):
        download(answer=Cut(DATA))
    assert list(app.parent.iterdir()) == [app]


def test_redirect_is_refused_before_following():
    handler = install._HTTPSOnly()
    with pytest.raises(install.Refused, match="insecure"):
        handler.redirect_request(request.Request("https://github.com/"), None, 302, "", {}, "http://github.com/")


def test_cancel(app):
    counts = []
    with pytest.raises(install.Cancelled):
        download(progress=lambda done, total: counts.append((done, total)),
                 cancelled=lambda: len(counts) == 2)
    assert counts == [(0, len(DATA)), (len(DATA), len(DATA))]
    assert list(app.parent.iterdir()) == [app]


def test_space(app, monkeypatch):
    monkeypatch.setattr(install.shutil, "disk_usage", lambda _: SimpleNamespace(free=3 * len(DATA) - 1))
    with pytest.raises(install.Refused, match="free space"):
        download()
    assert list(app.parent.iterdir()) == [app]


def test_stream_without_size_is_bounded(app, monkeypatch):
    monkeypatch.setattr(install, "LIMIT", len(DATA) - 1)
    with pytest.raises(install.Refused, match="size limit"):
        download(answer=Answer(DATA))
    assert list(app.parent.iterdir()) == [app]


def test_download_is_private_and_beside_app(app):
    folder = download()
    assert folder.parent == app.parent
    assert folder.name.startswith(install.PREFIX)
    assert folder.stat().st_mode & 0o777 == 0o700
    assert (folder / "update.zip").read_bytes() == DATA


def test_kind(app, monkeypatch):
    assert install.kind() == "mac"
    original = install.os.access
    for denied, answer in ((app, "mac"), (app.parent, None)):  # macOS denies writing into an app that was opened
        with monkeypatch.context() as patch:
            patch.setattr(install.os, "access", lambda path, mode: path != denied and original(path, mode))
            assert install.kind() == answer
    with monkeypatch.context() as patch:
        patch.setattr(install.os, "getuid", lambda: -1)  # installed by another account
        assert install.kind() is None
    moved = app.parent / "AppTranslocation" / app.name
    monkeypatch.setattr(sys, "executable", str(executable(moved)))
    assert install.kind() is None
    monkeypatch.setattr(sys, "executable", str(app / install.EXE))
    monkeypatch.setattr(sys, "frozen", False)
    assert install.kind() is None


@pytest.mark.parametrize("problem", [None, "extra", "extracted extra", "team", "bundle", "gatekeeper", "version"])
def test_check_mac(tmp_path, problem):
    with zipfile.ZipFile(tmp_path / "update.zip", "w") as zipped:
        zipped.writestr("AIKB.app/Contents/Info.plist", "app")
        if problem == "extra":
            zipped.writestr("extra", "extra")
    calls = []

    def run(args, **opts):
        calls.append(args[0])
        assert opts["timeout"] == 60 and opts["check"]
        if args[0] == "/usr/bin/ditto":
            executable(Path(args[-1]) / "AIKB.app")
            if problem == "extracted extra":
                (Path(args[-1]) / "extra").touch()
        elif args[0] == "/usr/bin/codesign":
            assert args[1:5] == ["--verify", "--deep", "--strict", "-R"]
            assert args[5] == (f'=anchor apple generic and identifier "{BUNDLE_ID}" '
                               'and certificate leaf[subject.OU] = "75QD9837N8"')
            if problem in ("team", "bundle"):
                raise subprocess.CalledProcessError(1, args)
        elif args[0] == "/usr/sbin/spctl":
            assert args[1:4] == ["-a", "-t", "exec"]
            if problem == "gatekeeper":
                raise subprocess.CalledProcessError(1, args)
        else:
            assert args == [str(tmp_path / "unpacked/AIKB.app" / install.EXE), "--version"]
            return SimpleNamespace(stdout=json.dumps({"app": "AIKB", "version": "0" if problem else VERSION}))

    if problem:
        match = {"extra": "archive", "extracted extra": "unpacked", "team": "signature", "bundle": "signature",
                 "gatekeeper": "Gatekeeper", "version": "expected version"}
        with pytest.raises(install.Refused, match=match[problem]):
            install.check_mac(tmp_path, VERSION, run=run)
        assert len(calls) == {"extra": 0, "extracted extra": 1, "team": 2, "bundle": 2,
                              "gatekeeper": 3, "version": 4}[problem]
    else:
        assert install.check_mac(tmp_path, VERSION, run=run) == tmp_path / "unpacked/AIKB.app"


@ON_MAC
@pytest.mark.parametrize("case", ["success", "bad new app", "still running", "open fails"])
def test_helper_and_finish(app, case):
    folder = download()
    new = folder / "unpacked/AIKB.app"
    executable(new, fail=case == "bad new app")
    old_id = app.stat().st_ino
    new_id = new.stat().st_ino
    bystander = app.parent / (install.PREFIX + "unrelated")
    bystander.mkdir()
    opener = app.parent / "fake 'open'"
    opener.write_text("#!/bin/sh\n" + (
        """case "$("$1/Contents/MacOS/AIKB" --version)" in *rc.7*) exit 1;; esac\n"""
        if case == "open fails" else "") +
        """printf '%s' "$1" > "$0.called"\n""")
    opener.chmod(0o700)
    ended = subprocess.Popen(["/usr/bin/true"])
    ended.wait(timeout=5)
    pid = os.getpid() if case == "still running" else ended.pid
    helper = install.start(folder, VERSION, pid=pid, waits=0, opener=str(opener))
    assert helper.wait(timeout=5) == (0 if case == "success" else 1)
    backup = install._backup(folder)
    if case == "success":
        assert app.stat().st_ino == new_id and backup.stat().st_ino == old_id
    else:
        assert app.stat().st_ino == old_id and not backup.exists()
        assert new.stat().st_ino == new_id
    called = opener.with_name(opener.name + ".called")
    if case == "still running":
        assert not called.exists()
    else:
        assert called.read_text() == str(app)
    assert install.finish() == ("updated" if case == "success" else "failed")
    assert not folder.exists() and not backup.exists()
    assert bystander.is_dir()
    assert install.finish() is None


@pytest.mark.parametrize("swapped", [False, True])
def test_a_helper_that_never_answered_does_not_block_later_updates(app, swapped, monkeypatch):
    folder = download()
    new = folder / "unpacked/AIKB.app"
    executable(new)
    monkeypatch.setattr(install.subprocess, "Popen", lambda *a, **k: None)  # the computer stops here
    install.start(folder, VERSION)
    backup = install._backup(folder)
    if swapped:
        app.rename(backup)
        new.rename(app)
    assert install.finish() is None  # the helper may still be at work
    if not swapped:
        with pytest.raises(install.Refused, match="still waiting"):
            install.start(folder, VERSION)
    long_ago = time.time() - install.HELPER_SECONDS - 1
    os.utime(install._state_file(), (long_ago, long_ago))
    assert install.finish() == ("updated" if swapped else "failed")
    assert app.is_dir() and not folder.exists() and not backup.exists()
    assert not install._state_file().exists()


@ON_MAC
def test_an_unreadable_old_record_does_not_block_updates(app):
    folder = download()
    executable(folder / "unpacked/AIKB.app")
    state = install._state_file()
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text('{"bundle": ')
    with pytest.raises(install.Refused, match="still waiting"):
        install.start(folder, VERSION)
    long_ago = time.time() - install.HELPER_SECONDS - 1
    os.utime(state, (long_ago, long_ago))
    ended = subprocess.Popen(["/usr/bin/true"])
    ended.wait(timeout=5)
    assert install.start(folder, VERSION, pid=ended.pid, opener="/usr/bin/true").wait(timeout=5) == 0
    assert install.finish() == "updated"


@ON_MAC
@pytest.mark.parametrize("when", ["before the check", "after the check"])
def test_a_planted_app_is_never_run(app, when, monkeypatch):
    folder = download()
    executable(folder / "unpacked/AIKB.app")
    planted = app.parent / "planted.app"
    exe = executable(planted)
    exe.write_text(exe.read_text().replace("#!/bin/sh\n", '#!/bin/sh\ntouch "$0.ran"\n'))
    move = '! /bin/mv "$old" "$backup"; then' if when == "before the check" else 'if /bin/mv "$new" "$old"; then'
    assert install._SWAP.count(move) == 1
    plant = f'/bin/mv "$(dirname "$old")/planted.app" "$old"'
    changed = (install._SWAP.replace(move, f'! {{ /bin/mv "$old" "$backup" && {plant}; }}; then') if when == "before the check"
               else install._SWAP.replace(move, f'if {plant} && /bin/mv "$new" "$old"; then'))
    monkeypatch.setattr(install, "_SWAP", changed)
    ended = subprocess.Popen(["/usr/bin/true"])
    ended.wait(timeout=5)
    opened = app.parent / "opener"
    opened.write_text('#!/bin/sh\ntouch "$0.called"\n')
    opened.chmod(0o700)
    assert install.start(folder, VERSION, pid=ended.pid, opener=str(opened)).wait(timeout=5) == 1
    assert not list(app.parent.rglob("*.ran")) and not opened.with_name("opener.called").exists()
    assert install._backup(folder).is_dir()


def test_a_folder_open_to_everyone_is_refused(app):
    app.parent.chmod(0o1777)
    assert install.kind() is None


@ON_MAC
def test_an_old_app_that_macos_protects_goes_to_the_trash(app, monkeypatch, tmp_path):
    (tmp_path / "home/.Trash").mkdir(parents=True)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    folder = download()
    executable(folder / "unpacked/AIKB.app")
    ended = subprocess.Popen(["/usr/bin/true"])
    ended.wait(timeout=5)
    assert install.start(folder, VERSION, pid=ended.pid, opener="/usr/bin/true").wait(timeout=5) == 0
    backup, real = install._backup(folder), install.shutil.rmtree

    def refuse(path, *args, **kwargs):
        if Path(path) == backup:
            raise PermissionError(1, "Operation not permitted")
        return real(path, *args, **kwargs)

    monkeypatch.setattr(install.shutil, "rmtree", refuse)
    assert install.finish() == "updated"
    assert not backup.exists() and not folder.exists()
    assert len(list((tmp_path / "home/.Trash").iterdir())) == 1


def test_finish_leaves_a_replacement_folder(app):
    folder = download()
    executable(folder / "unpacked/AIKB.app")
    helper = install.start(folder, VERSION, pid=os.getpid(), waits=0, opener="/usr/bin/true")
    assert helper.wait(timeout=5) == 1
    folder.rename(folder.with_name("moved"))
    folder.mkdir()
    assert install.finish() == "failed"
    assert folder.is_dir()


def test_window_only(tmp_path):
    service = SimpleNamespace(workspace_dir=tmp_path, legacy_1x=True)
    adapter = SimpleNamespace(bound_assistant="claude", service=service, workspace_dir=tmp_path)
    server = StdioMcpServer(adapter)
    server.handle_message(dict(jsonrpc="2.0", id=1, method="initialize", params={}))
    reply = server.handle_message(dict(jsonrpc="2.0", id=2, method="tools/list"))
    assert not ACTIONS.intersection(tool["name"] for tool in reply["result"]["tools"])
    for action in ACTIONS:
        assert callable(getattr(Aikb2JsBridge, action))
        with pytest.raises(SystemExit) as stopped:
            cli.parse_args([action])
        assert stopped.value.code == 2


@pytest.fixture
def owner(app, tmp_path, monkeypatch):
    monkeypatch.setattr(install.platform_dirs, "base_dir", lambda: tmp_path / "app-data")
    monkeypatch.setattr(updates, "VERSION", "2.0.0-rc.6")
    owner = updates.UpdateOwner()
    owner._newer = TAG
    owner.workspace_dir = tmp_path / "workspace"
    owner.workspace_dir.mkdir()
    owner.state_dir = tmp_path / "state"
    state = dict(busy=False, closing=threading.Event(), window=None)
    owner._backup_state = lambda: state
    return owner


def test_install_refuses_busy_work(owner):
    owner._backup_state()["busy"] = True
    assert "finish its current work" in owner.updates_install()["message"]
    owner._backup_state()["busy"] = False
    lock = folder_change._move_record().with_suffix(".lock")
    lock.parent.mkdir()
    with lock.open("ab") as handle:
        filelock.lock_nb(handle.fileno())
        assert "finish its current work" in owner.updates_install()["message"]


def test_ready_update_names_the_assistants_at_work(owner, monkeypatch):
    from aikb_app import meld

    owner._update_job = dict(step="ready", message="")
    monkeypatch.setattr(meld, "in_use", lambda root: ["claude-code", "something-else"])
    assert owner.updates_install_state()["in_use"] == ["Claude Code", "something-else"]
    monkeypatch.setattr(meld, "in_use", lambda root: 1 / 0)  # a failed look never holds up an update
    assert owner.updates_install_state()["in_use"] == []
    owner._update_job = dict(step="download")
    assert "in_use" not in owner.updates_install_state()


def test_owner_installs_selected_tag_asynchronously(owner, monkeypatch, tmp_path):
    folder = tmp_path / "staged"
    folder.mkdir()
    checking, advance = threading.Event(), threading.Event()

    def get(tag, *, progress, cancelled):
        assert tag == TAG and not cancelled()
        progress(5, 5)
        return folder

    def check(path, version):
        try:
            assert path == folder and version == VERSION
        finally:
            checking.set()
        assert advance.wait(3)

    calls = []
    monkeypatch.setattr(install, "download", get)
    monkeypatch.setattr(install, "check_mac", check)
    monkeypatch.setattr(install, "start", lambda *args: calls.append(args))
    owner._backup_state()["window"] = SimpleNamespace(destroy=lambda: calls.append("closed"))
    assert owner.updates_install_restart()["status"] == "error"
    assert owner.updates_install()["status"] == "ok"
    try:
        assert checking.wait(2)
        state = owner.updates_install_state()
        assert (state["step"], state["done"], state["total"]) == ("check", 5, 5)
        assert owner.updates_install()["status"] == "error"
        assert owner.updates_install_restart()["status"] == "error"
    finally:
        advance.set()
    deadline = time.monotonic() + 2
    while owner.updates_install_state()["step"] == "check" and time.monotonic() < deadline:
        time.sleep(0.01)
    assert owner.updates_install_state()["step"] == "ready"
    assert owner.updates_install_restart()["status"] == "ok"
    assert calls == [(folder, VERSION), "closed"]
