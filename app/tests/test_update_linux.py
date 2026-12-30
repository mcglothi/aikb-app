"""Linux update handoff with a local archive, fake desktop and real shell helper."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
from types import SimpleNamespace

import pytest

APP = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP))

from aikb_app import update_install as install

pytestmark = pytest.mark.skipif(sys.platform not in ("darwin", "linux"), reason="runs a POSIX shell")
PYTHON = sys.executable
VERSION = "2.0.0-rc.7"


def script(path, body):
    path.write_text("#!/bin/sh\nset -eu\n" + body, encoding="utf-8")
    path.chmod(0o755)


@pytest.fixture
def linux(tmp_path, monkeypatch):
    root = tmp_path.resolve() / """AIKB's "test" $1"""
    prefix, bin_dir, apps, data = (root / name for name in ("app", "user's bin", "apps $", "data"))
    current = prefix / "current"
    for path in (current, bin_dir, apps, data):
        path.mkdir(parents=True)
    exe, launcher, desktop = current / "AIKB", bin_dir / "aikb", apps / "aikb.desktop"
    reopened, invoked = root / "reopened", root / "invoked"
    entry = (f"import sys; sys.path.insert(0, {str(APP)!r}); "
             "from aikb_app.update_install import prepare_linux_update; "
             "assert sys.argv[1] == '--prepare-linux-update'; "
             "raise SystemExit(prepare_linux_update(*sys.argv[2:]))")
    script(exe, f'exec {shlex.quote(PYTHON)} -B -c {shlex.quote(entry)} "$@"\n')
    script(launcher, 'printf "%s\\n" "$LD_LIBRARY_PATH" "$PYINSTALLER_RESET_ENVIRONMENT" '
           '"$DISPLAY" "$WAYLAND_DISPLAY" "$XDG_RUNTIME_DIR" "$DBUS_SESSION_BUS_ADDRESS" '
           '> ' + shlex.quote(str(reopened)) + '\n')
    desktop.write_text("AIKB desktop entry")
    index = current / "aikb-manifest.json"
    index.write_text(json.dumps(dict(app_name="AIKB", app_version=install.VERSION, arch="x86_64",
                                    files={"AIKB": sha256(exe.read_bytes()).hexdigest()})))
    state = prefix / "install-state.json"
    state.write_text(json.dumps(dict(owner="AIKB-v1", prefix=str(prefix), launcher=str(launcher),
                                    desktop_file=str(desktop), data_dir=str(data), app_version=install.VERSION,
                                    checksums={str(p): sha256(p.read_bytes()).hexdigest()
                                               for p in (index, launcher, desktop)})))
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.setattr(install, "_running_linux_exe", lambda: Path(sys.executable).resolve(strict=True))
    monkeypatch.setattr(install.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(install.platform_dirs, "state_dir", lambda: root / "private state")
    monkeypatch.setattr(install, "_linux_helper_command", lambda path, env: ["/bin/sh", str(path)])
    monkeypatch.setattr(install.update_sign, "verify", lambda key, sums, signature: signature == b"test")
    return SimpleNamespace(prefix=prefix, exe=exe, launcher=launcher, desktop=desktop, data=data,
                           state=state, reopened=reopened, invoked=invoked)


def download(linux, *, fail=False, seen=None, signature=b"dGVzdA==", extra=None):
    ctl = ('#!/bin/sh\nset -eu\n'
           'printf "%s\\n" "$@" > ' + shlex.quote(str(linux.invoked)) + '\n'
           'exit ' + ("7" if fail else "0")).encode()
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        for name, contents in [(install._CTL, ctl), *(extra or [])]:
            member = tarfile.TarInfo(name)
            member.mode, member.size = 0o755, len(contents)
            tar.addfile(member, io.BytesIO(contents))
    name = install._linux_name(VERSION)
    payload = archive.getvalue()
    sums = f"{sha256(payload).hexdigest()}  {name}\n".encode()
    assets = {name: payload, "SHA256SUMS": sums, "SHA256SUMS.sig": signature}

    def fetch(url):
        asset = url.rsplit("/", 1)[-1]
        if seen is not None:
            seen.append(asset)
        reply = io.BytesIO(assets[asset])
        reply.headers = {"Content-Length": str(len(assets[asset]))}
        reply.geturl = lambda: url
        return reply

    return install.download("v" + VERSION, progress=lambda *_: None, cancelled=lambda: False, fetch=fetch)


def test_kind_requires_the_current_owned_writable_install(linux, tmp_path, monkeypatch):
    assert install.kind() == "linux"
    with monkeypatch.context() as patch:
        patch.setattr(sys, "frozen", False)
        assert install.kind() is None
    with monkeypatch.context() as patch:
        other = tmp_path / "unpacked" / "AIKB"
        other.parent.mkdir()
        shutil.copy2(linux.exe, other)
        patch.setattr(sys, "executable", str(other))
        assert install.kind() is None
    with monkeypatch.context() as patch:
        patch.setattr(os, "getuid", lambda: linux.exe.stat().st_uid + 1)
        assert install.kind() is None
    linux.prefix.chmod(0o500)
    try:
        assert install.kind() is None
    finally:
        linux.prefix.chmod(0o700)
    linux.state.unlink()
    assert install.kind() is None


def test_signature_before_archive_and_private_stage(linux):
    seen = []
    with pytest.raises(install.Refused, match="signature"):
        download(linux, signature=b"YmFk", seen=seen)
    assert seen == ["SHA256SUMS", "SHA256SUMS.sig"]
    assert not install._state_file().parent.exists()
    folder = download(linux, seen=seen)
    assert folder.stat().st_mode & 0o777 == 0o700
    assert seen[-1] == f"AIKB-{VERSION}-linux-x86_64.tar.gz"


def test_aarch64_release_name(monkeypatch):
    monkeypatch.setattr(install.platform, "machine", lambda: "aarch64")
    assert install._linux_name(VERSION) == f"AIKB-{VERSION}-linux-aarch64.tar.gz"


@pytest.mark.parametrize("works", [True, False])
def test_the_helper_gets_its_own_scope_where_there_is_one(tmp_path, works):
    script(tmp_path / "systemd-run", f"exit {0 if works else 1}\n")
    helper = tmp_path / "user's helper.sh"
    env = {"PATH": f"{tmp_path}:/usr/bin:/bin"}
    scope = [str(tmp_path / "systemd-run"), "--user", "--scope", "--quiet", "--"]
    assert install._linux_helper_command(helper, env) == [*(scope if works else []), "/bin/sh", str(helper)]
    assert install._linux_helper_command(helper, {"PATH": "/nowhere"}) == ["/bin/sh", str(helper)]


def test_archive_and_unpacked_space(linux, monkeypatch):
    calls = []
    monkeypatch.setattr(install, "_space", lambda path, size: calls.append((path, size)))
    payload = b"a" * 100_000
    folder = download(linux, extra=[("AIKB/_internal/sample", payload)])
    assert calls[0] == (folder, (folder / install._linux_name(VERSION)).stat().st_size)
    assert calls[-1][0] == linux.prefix
    assert calls[-1][1] >= len(payload)


@pytest.mark.parametrize("case", ["success", "failed", "changed", "timeout", "traversal"])
def test_real_helper(linux, monkeypatch, case):
    values = {"LD_LIBRARY_PATH": "/bundled", "LD_LIBRARY_PATH_ORIG": "/original lib",
              "DISPLAY": ":42", "WAYLAND_DISPLAY": "wayland-42", "XDG_RUNTIME_DIR": "/run/user/42",
              "DBUS_SESSION_BUS_ADDRESS": "unix:path=/test bus"}
    for name, value in values.items():
        monkeypatch.setenv(name, value)
    extra = [("AIKB/installer/../../../escaped", b"bad")] if case == "traversal" else None
    folder = download(linux, fail=case == "failed", extra=extra)
    with subprocess.Popen(["sleep", "30"]) as app:
        helper = install.start(folder, VERSION, pid=app.pid, waits=1 if case == "timeout" else 5)
        result = install._result(install._state_file(), folder)
        try:
            assert result.with_name(result.name + ".started").exists()
            assert not linux.invoked.exists() and not linux.reopened.exists()
            if case == "changed":
                (folder / install._linux_name(VERSION)).write_bytes(b"changed after the helper started")
            if case != "timeout":
                app.terminate()
                app.wait(timeout=5)
            assert helper.wait(timeout=10) == (1 if case == "timeout" else 0)
        finally:
            if helper.poll() is None:
                helper.kill()
                helper.wait()
            if app.poll() is None:
                app.terminate()
    assert result.read_text().strip() == ("updated" if case == "success" else "failed")
    if case in ("success", "failed"):
        assert linux.invoked.read_text().splitlines() == [
            "update", "--bundle", str(folder / install._linux_name(VERSION)),
            "--prefix", str(linux.prefix), "--bin-dir", str(linux.launcher.parent),
            "--apps-dir", str(linux.desktop.parent), "--data-dir", str(linux.data),
        ]
    else:
        assert not linux.invoked.exists()
    assert not (folder / "escaped").exists()
    if case == "timeout":
        assert not linux.reopened.exists()
    else:
        assert linux.reopened.read_text().splitlines() == [
            "/original lib", "1", ":42", "wayland-42", "/run/user/42", "unix:path=/test bus",
        ]


@pytest.mark.parametrize("command", ["exit 1", "exec sleep 30"])
def test_blocked_helper_keeps_aikb_open(linux, monkeypatch, command):
    folder = download(linux)
    monkeypatch.setattr(install, "_linux_helper_command", lambda *_: ["/bin/sh", "-c", command])
    with pytest.raises(install.Refused, match="download page"):
        install.start(folder, VERSION, waits=0.2)
    assert not linux.reopened.exists() and not linux.invoked.exists()
    assert not install._state_file().exists()


def test_finish_consumes_result_and_sweeps(linux):
    folder, stale = download(linux), download(linux)
    old = time.time() - 25 * 3600
    os.utime(stale, (old, old))
    state = install._state_file()
    result = install._result(state, folder)
    install._reserve(state, dict(exe=str(linux.exe), folder=str(folder), version=install.VERSION,
                                 folder_id=install._identity(folder)))
    result.write_text("updated\n")
    result.with_name(result.name + ".started").touch()
    assert install.finish() == "updated"
    assert not list(state.parent.iterdir())
