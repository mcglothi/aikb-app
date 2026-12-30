"""The Windows update path with local signed fixtures and fake registry/process access."""
from hashlib import sha256
import io
import os
from pathlib import Path
import sys
import threading
import time
from types import SimpleNamespace
from unittest.mock import MagicMock
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app import update_install as install, updates
from test_update_sign import KEY

ON_WINDOWS = sys.platform == "win32"
VERSION = "2.0.0-rc.7"
NAME = f"AIKB-Setup-{VERSION}.exe"
DATA = b"an installer in transit"
SUM = f"{sha256(DATA).hexdigest()}  {NAME}\r\n".encode()
# Signed with RFC 8032 test vector 1's key.
SIG = b"ND/B49inuTsQu6NuIhzSXc3nH2JgxmXyEA8YdnEf/F/4cUm+nfMtGMNFXoH3Tfz7SBcn+xP57kClMiDxB4iFAg==\n"


class Answer(io.BytesIO):
    headers = {"Content-Length": str(len(DATA))}

    def geturl(self):
        return "https://github.com/"


@pytest.fixture
def windows(tmp_path, monkeypatch):
    exe = tmp_path / "Équipe & Tim's AIKB" / "AIKB.exe"
    exe.parent.mkdir()
    exe.touch()
    registry = SimpleNamespace(HKEY_CURRENT_USER=object(), REG_SZ=1, OpenKey=MagicMock(),
                               QueryValueEx=MagicMock(return_value=(str(exe.parent), 1)))
    monkeypatch.setitem(sys.modules, "winreg", registry)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(install.platform_dirs, "state_dir", lambda: tmp_path / "Privé & user's state")
    monkeypatch.setattr(install.update_sign, "PUBLIC_KEY", KEY)
    return exe, registry


def download(*, version=VERSION, sums=SUM, signature=SIG, data=DATA, seen=None):
    def fetch(url):
        name = url.rsplit("/", 1)[-1]
        if seen is not None:
            seen.append(name)
        if name == "SHA256SUMS":
            return Answer(sums)
        if name == "SHA256SUMS.sig":
            if signature is None:
                raise HTTPError(url, 404, "missing", {}, None)
            return Answer(signature)
        assert name == NAME
        return Answer(data)
    return install.download("v" + version, fetch=fetch, progress=lambda *_: None, cancelled=lambda: False)


def test_kind(windows, monkeypatch):
    exe, registry = windows
    assert install.kind() == "windows"
    registry.OpenKey.assert_called_once_with(
        registry.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{3A101C95-8378-4F78-8478-50488378CAEE}_is1",
    )
    registry.QueryValueEx.assert_called_once_with(registry.OpenKey.return_value.__enter__.return_value,
                                                  "InstallLocation")
    registry.QueryValueEx.return_value = (str(exe.parent.parent), 1)
    assert install.kind() is None
    registry.OpenKey.side_effect = FileNotFoundError
    assert install.kind() is None
    registry.OpenKey.side_effect = None
    registry.QueryValueEx.return_value = (str(exe.parent), 1)
    monkeypatch.setattr(sys, "frozen", False)
    assert install.kind() is None
    monkeypatch.setattr(sys, "frozen", True)
    monkeypatch.setattr(sys, "platform", "linux")
    assert install.kind() is None


@pytest.mark.parametrize("options", [
    {"signature": None},
    {"signature": b"!"},
    {"signature": b"A" + SIG[1:]},
    {"signature": SIG.ljust(1025)},
    {"sums": SUM.replace(b"\r\n", b"\n")},
    {"version": "2.0.0-rc.8"},
])
def test_refused_before_fetching_installer(windows, options):
    seen = []
    with pytest.raises(install.Refused):
        download(seen=seen, **options)
    assert seen == ["SHA256SUMS", "SHA256SUMS.sig"]
    assert not install._state_file().parent.exists()


def test_bad_installer_hash_cleans_download(windows):
    with pytest.raises(install.Refused, match="does not match"):
        download(data=DATA[::-1])
    assert not list(install._state_file().parent.iterdir())


def test_window_uses_windows_update_path(windows, monkeypatch):
    folder = download()
    owner = updates.UpdateOwner()
    owner._update_job = {}
    owner._update_cancel = threading.Event()
    monkeypatch.setattr(install, "download", lambda *a, **kw: folder)
    mac_check = MagicMock()
    monkeypatch.setattr(install, "check_mac", mac_check)
    start = MagicMock()
    monkeypatch.setattr(install, "start", start)
    window = MagicMock()
    monkeypatch.setattr(owner, "_backup_state", lambda: dict(window=window, closing=threading.Event()),
                        raising=False)
    monkeypatch.setattr(owner, "_update_busy", lambda: False)
    owner._download_update("v" + VERSION)
    assert owner.updates_install_state()["step"] == "ready"
    mac_check.assert_not_called()
    assert owner.updates_install_restart()["status"] == "ok"
    start.assert_called_once_with(folder, VERSION)
    window.destroy.assert_called_once()


def setup(args, cwd):
    """A setup that runs, and says so."""
    values = dict(arg[1:].split("=", 1) for arg in args[1:] if "=" in arg)
    Path(values["AIKBSTARTED"]).touch()
    return MagicMock(args=args, cwd=cwd, values=values, poll=lambda: None)


@pytest.fixture
def started(windows):
    folder = download()
    assert folder.parent == install._state_file().parent
    assert (folder / NAME).read_bytes() == DATA
    return folder, install._start_windows(windows[0], folder, VERSION, 4321, 5, spawn=setup)


def test_start_windows(windows, started):
    folder, helper = started
    assert helper.args[0] == str(folder / NAME) and helper.cwd == folder.parent
    assert {"/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/FORCECLOSEAPPLICATIONS"} < set(helper.args)
    assert helper.values["AIKBAPP"] == str(windows[0]) and helper.values["AIKBPID"] == "4321"
    assert helper.values["AIKBRESULT"] == str(install._result(install._state_file(), folder))
    with pytest.raises(install.Refused, match="earlier update"):
        install.start(folder, VERSION)


@pytest.mark.parametrize("ended", [1, None])
def test_a_blocked_setup_leaves_aikb_open_and_can_be_tried_again(windows, ended):
    folder = download()
    helper = MagicMock(poll=lambda: ended)
    with pytest.raises(install.Refused, match="download page"):
        install._start_windows(windows[0], folder, VERSION, 1, 0.3, spawn=lambda *a: helper)
    helper.kill.assert_called_once()
    left = [p.name for p in install._state_file().parent.iterdir() if p != folder]
    assert len(left) == 1 and left[0].endswith(".cancelled")
    again = install._start_windows(windows[0], folder, VERSION, 1, 5, spawn=setup)
    assert not Path(again.values["AIKBSTARTED"] + ".cancelled").exists()


def test_a_changed_setup_is_never_started(windows):
    folder = download()
    (folder / NAME).write_bytes(b"changed")
    spawn = MagicMock()
    with pytest.raises(install.Refused, match="changed"):
        install._start_windows(windows[0], folder, VERSION, 1, 5, spawn=spawn)
    spawn.assert_not_called()
    assert not install._state_file().exists()


def test_leftovers_go_after_a_day(windows):
    folder, fresh = download(), download()
    old = time.time() - 25 * 3600
    os.utime(folder, (old, old))
    assert install.finish() is None
    assert fresh.exists() and not folder.exists()


def test_start_rechecks_signed_manifest(windows):
    folder = download()
    (folder / "SHA256SUMS").write_bytes(SUM + b"\n")
    with pytest.raises(install.Refused, match="signature"):
        install.start(folder, VERSION)
    assert not install._state_file().exists()


@pytest.mark.parametrize("reported,running,expected", [
    ("updated", VERSION, "updated"),
    ("updated", "2.0.0-rc.6", "failed"),
    ("failed", VERSION, "failed"),
    (None, VERSION, "updated"),
    (None, "2.0.0-rc.6", "failed"),
])
def test_finish(started, monkeypatch, reported, running, expected):
    folder, _ = started
    state = install._state_file()
    result = install._result(state, folder)
    monkeypatch.setattr(install, "VERSION", running)
    if reported:
        result.write_text(reported, encoding="utf-8")
    else:
        assert install.finish() is None
        assert folder.exists()
        stale = time.time() - install.HELPER_SECONDS - 1
        os.utime(state, (stale, stale))
    assert install.finish() == expected
    assert not folder.exists()
    assert not state.exists()
    assert not result.exists()


@pytest.mark.skipif(not ON_WINDOWS, reason="starts a real Windows program")
def test_a_real_program_that_is_no_setup(windows):
    program = Path(os.environ["SystemRoot"]) / "System32/whoami.exe"
    helper = install._spawn_setup([str(program)], program.parent)
    assert helper.wait(timeout=20) == 0
