"""Download, verify and install packaged desktop updates."""
import base64
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import unicodedata
import uuid
from urllib import parse, request
import zipfile
from contextlib import suppress

from aikb_app import BUNDLE_ID, VERSION, platform_dirs, update_sign, updates

LIMIT = 500 * 1024 * 1024
SUM_LIMIT = 64 * 1024
SIG_LIMIT = 1024
PREFIX = ".aikb-update-"
EXE = "Contents/MacOS/AIKB"
HELPER_SECONDS = 600  # grace period for an update helper to report its result
UNINSTALL_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{3A101C95-8378-4F78-8478-50488378CAEE}_is1"


class Refused(ValueError):
    pass


class Cancelled(Exception):
    pass


def _bundle():
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        return None
    if platform_dirs.mac_translocated():
        return None
    try:
        exe = Path(sys.executable).resolve()
        for parent in exe.parents:
            if parent.name.endswith(".app"):
                # The app is only renamed, never written into: macOS refuses that for an app that was opened once.
                info, around = parent.stat(), parent.parent.stat()
                if ("/AppTranslocation/" not in str(exe) and exe.is_file()
                        and info.st_dev == around.st_dev and info.st_uid == os.getuid()
                        and not around.st_mode & stat.S_IWOTH  # another account could step in between
                        and os.access(parent.parent, os.W_OK | os.X_OK)):
                    return parent
                break
    except (OSError, RuntimeError):
        pass
    return None


def _windows_exe():
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    try:
        import winreg

        exe = Path(sys.executable).resolve(strict=True)
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, UNINSTALL_KEY) as key:
            location, value_type = winreg.QueryValueEx(key, "InstallLocation")
        if (value_type == winreg.REG_SZ and location and exe.name.lower() == "aikb.exe"
                and exe.is_file() and Path(location).is_absolute() and exe.parent.samefile(location)):
            return exe
    except (ImportError, OSError, ValueError, RuntimeError):
        pass
    return None


def kind():
    if sys.platform == "win32":
        return "windows" if _windows_exe() else None
    if sys.platform == "linux":
        return "linux" if _linux_install() else None
    return "mac" if _bundle() else None


def _file_hash(path):
    with path.open("rb") as file:
        return _sha256_stream(file)


def _sha256_stream(file):
    digest = sha256()
    while block := file.read(1024 * 1024):
        digest.update(block)
    return digest.hexdigest()


def _running_linux_exe():
    exe = Path(sys.executable).resolve(strict=True)
    if not exe.samefile("/proc/self/exe"):
        raise Refused("The running AIKB executable has been replaced.")
    return exe


def _linux_install():
    if sys.platform != "linux" or not getattr(sys, "frozen", False):
        return None
    if platform.machine() not in ("x86_64", "aarch64"):
        return None
    try:
        exe = _running_linux_exe()
        current, prefix = exe.parent, exe.parent.parent
        if exe.name != "AIKB" or current.name != "current":
            return None
        state_file = prefix / "install-state.json"
        index = current / "aikb-manifest.json"
        state = json.loads(state_file.read_bytes())
        manifest = json.loads(index.read_bytes())
        if (state["owner"] != "AIKB-v1" or state["prefix"] != str(prefix)
                or state["app_version"] != manifest["app_version"] or manifest["app_name"] != "AIKB"
                or manifest["arch"] != platform.machine() or manifest["app_version"] != VERSION):
            return None
        launcher, desktop, data = (Path(state[key]) for key in ("launcher", "desktop_file", "data_dir"))
        if (launcher.name != "aikb" or desktop.name != "aikb.desktop"
                or any(not p.is_absolute() or p.resolve() != p for p in (launcher, desktop, data))):
            return None
        for path in (prefix, current, launcher.parent, desktop.parent):
            info = path.stat()
            if (info.st_uid != os.getuid() or not path.is_dir() or not info.st_mode & stat.S_IWUSR
                    or not os.access(path, os.W_OK | os.X_OK)):
                return None
        for path in (exe, state_file, index, launcher, desktop):
            info = path.lstat()
            if (info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode)
                    or not info.st_mode & stat.S_IWUSR or not os.access(path, os.W_OK)):
                return None
        if (any(_file_hash(path) != state["checksums"][str(path)] for path in (index, launcher, desktop))
                or _file_hash(exe) != manifest["files"]["AIKB"]
                or not os.access(launcher, os.X_OK)):
            return None
        return exe, prefix, launcher, desktop, data
    except (OSError, ValueError, RuntimeError, KeyError, TypeError):
        return None


def _https(url):
    if parse.urlsplit(url).scheme != "https":
        raise Refused("GitHub sent the update to an insecure address.")


class _HTTPSOnly(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _https(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _fetch(url):
    _https(url)
    return request.build_opener(_HTTPSOnly()).open(
        request.Request(url, headers={"User-Agent": "aikb"}), timeout=15)


def _cancel(cancelled):
    if cancelled():
        raise Cancelled


def _space(folder, needed):
    if shutil.disk_usage(folder).free < needed:
        raise Refused("There is not enough free space to install the update.")


def _windows_name(version):
    return f"AIKB-Setup-{version}.exe"


def _linux_name(version):
    return f"AIKB-{version}-linux-{platform.machine()}.tar.gz"


_CTL = "AIKB/installer/aikb-linux-ctl.sh"


def _linux_members(tar):
    # The controller checks and extracts the full archive itself. The helper
    # only needs its installer subtree, including the frozen controller.
    members = [member for member in tar if member.name.startswith("AIKB/installer/")]
    scripts = [member for member in members if member.name == _CTL]
    if len(scripts) != 1 or not scripts[0].isfile():
        raise Refused("The Linux update is missing its installer.")
    return members


def _check_linux(archive, prefix):
    try:
        with tarfile.open(archive, "r:gz") as tar:
            installer = _linux_members(tar)
            unpacked = sum(member.size for member in tar.getmembers())
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise Refused("AIKB could not read the Linux update archive.") from exc
    scratch = sum(member.size for member in installer)
    _space(archive.parent, scratch)
    backup = sum(p.stat().st_size for p in (prefix / "current").rglob("*") if p.is_file())
    _space(prefix, unpacked + backup + (scratch if prefix.stat().st_dev == archive.stat().st_dev else 0))


def _checksum(sums, name):
    if len(sums) > SUM_LIMIT:
        raise Refused("The update checksum file is too large.")
    pattern = rb"([0-9a-fA-F]{64}) [ *]" + re.escape(name.encode())
    matches = [m[1].lower() for line in sums.splitlines() if (m := re.fullmatch(pattern, line))]
    if len(matches) != 1:
        raise Refused("The release must have one checksum for the AIKB download.")
    return matches[0]


def _signed_checksum(sums, signature, name):
    message = "The update did not pass the AIKB signature check."
    if len(signature) > SIG_LIMIT:
        raise Refused(message)
    try:
        decoded = base64.b64decode(signature.strip(), validate=True)
    except ValueError:
        raise Refused(message) from None
    if not update_sign.verify(update_sign.PUBLIC_KEY, sums, decoded):
        raise Refused(message)
    return _checksum(sums, name)


def download(tag, *, progress, cancelled, fetch=_fetch):
    if not isinstance(tag, str) or not updates.FORM.fullmatch(tag):
        raise Refused("The update has an invalid version.")
    bundle, windows, linux = _bundle(), _windows_exe(), _linux_install()
    if bundle is None and windows is None and linux is None:
        raise Refused("This copy of AIKB cannot update itself.")
    base = f"https://github.com/{updates.PROJECT}/releases/download/{tag}/"
    version = tag.removeprefix("v")
    if linux:
        name = _linux_name(version)
    else:
        name = _windows_name(version) if windows else f"AIKB-{version}-macos-arm64.zip"
    signed = windows or linux
    _cancel(cancelled)
    with fetch(base + "SHA256SUMS") as answer:
        _https(answer.geturl())
        sums = answer.read(SUM_LIMIT + 1)
    if len(sums) > SUM_LIMIT:
        raise Refused("The update checksum file is too large.")
    if signed:
        _cancel(cancelled)
        try:
            with fetch(base + "SHA256SUMS.sig") as answer:
                _https(answer.geturl())
                signature = answer.read(SIG_LIMIT + 1)
        except OSError:
            raise Refused("AIKB could not download the update signature.") from None
        checksum = _signed_checksum(sums, signature, name)
        parent = _state_file().parent
        parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    else:
        checksum = _checksum(sums, name)
        parent = bundle.parent
    _cancel(cancelled)
    folder = Path(tempfile.mkdtemp(prefix=PREFIX, dir=parent))
    try:
        archive = folder / (name if signed else "update.zip")
        with fetch(base + name) as answer, archive.open("xb") as out:
            _https(answer.geturl())
            length = answer.headers.get("Content-Length")
            if length is not None and not re.fullmatch(r"[0-9]+", length):
                raise Refused("The download has an invalid size.")
            total = int(length) if length is not None else None
            if total is not None:
                if total > LIMIT:
                    raise Refused("The update download is too large.")
                _space(folder, total if linux else total * 3)
            digest, done = sha256(), 0
            progress(done, total or 0)
            while True:
                _cancel(cancelled)
                chunk = answer.read(256 * 1024)
                if not chunk:
                    break
                done += len(chunk)
                if done > LIMIT or (total is not None and done > total):
                    raise Refused("The update download exceeded its size limit.")
                if total is None:
                    _space(folder, len(chunk) if linux else 3 * done - out.tell())
                digest.update(chunk)
                out.write(chunk)
                progress(done, total or 0)
        _cancel(cancelled)
        if total is not None and done != total:
            raise Refused("The update download was cut short.")
        if digest.hexdigest().encode() != checksum:
            raise Refused("The update download does not match its checksum.")
        if linux:
            _check_linux(archive, linux[1])
        if signed:
            (folder / "SHA256SUMS").write_bytes(sums)
            (folder / "SHA256SUMS.sig").write_bytes(signature)
        return folder
    except BaseException:
        shutil.rmtree(folder)
        raise


def _check_zip(archive, folder):
    # ditto restores framework symlinks. Reject any archive member that would
    # write through one, as well as paths that leave the extraction directory.
    seen, links = set(), set()
    with zipfile.ZipFile(archive) as zipped:
        entries = zipped.infolist()
        _space(folder, sum(entry.file_size for entry in entries))
        for entry in entries:
            parts = tuple(entry.orig_filename.rstrip("/").split("/"))
            key = tuple(unicodedata.normalize("NFD", part.casefold()) for part in parts)
            mode = stat.S_IFMT(entry.external_attr >> 16)
            if (parts[0] != "AIKB.app" or any(p in ("", ".", "..") for p in parts)
                    or "\x00" in entry.orig_filename or "\\" in entry.orig_filename or key in seen
                    or mode not in (0, stat.S_IFDIR, stat.S_IFREG, stat.S_IFLNK)):
                raise Refused("The update archive must contain just the AIKB app.")
            with zipped.open(entry):  # Check that the local ZIP header agrees with the directory.
                pass
            seen.add(key)
            if mode == stat.S_IFLNK:
                if len(parts) == 1:
                    raise Refused("The update app is a symbolic link.")
                links.add(key)
        if any(path[:i] in links for path in seen for i in range(1, len(path))):
            raise Refused("The update archive writes through a symbolic link.")


def check_mac(folder, version, *, run=subprocess.run):
    archive = folder / "update.zip"
    unpack = folder / "unpacked"
    unpack.mkdir(mode=0o700)
    bundle = unpack / "AIKB.app"
    requirement = f'=anchor apple generic and identifier "{BUNDLE_ID}" and certificate leaf[subject.OU] = "75QD9837N8"'

    def tool(args, message, **options):
        try:
            return run(args, check=True, capture_output=True, text=True, timeout=60, **options)
        except (OSError, subprocess.SubprocessError):
            raise Refused(message) from None

    try:
        _check_zip(archive, folder)
    except zipfile.BadZipFile:
        raise Refused("The update archive could not be read.") from None
    tool(["/usr/bin/ditto", "-xk", str(archive), str(unpack)], "The update archive could not be unpacked.")
    if list(unpack.iterdir()) != [bundle] or bundle.is_symlink() or not bundle.is_dir():
        raise Refused("The unpacked update must contain just the AIKB app.")
    tool(["/usr/bin/codesign", "--verify", "--deep", "--strict", "-R", requirement, str(bundle)],
         "The update did not pass the AIKB signature check.")
    tool(["/usr/sbin/spctl", "-a", "-t", "exec", str(bundle)], "Gatekeeper did not accept the update.")
    exe = bundle / EXE
    if not exe.is_file() or not exe.resolve().is_relative_to(bundle.resolve()):
        raise Refused("The update does not contain the AIKB executable.")
    message = "The downloaded AIKB did not report the expected version."
    result = tool([str(exe), "--version"], message,
                  env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"})
    try:
        reported = json.loads(result.stdout)
    except ValueError:
        raise Refused(message) from None
    if reported != {"app": "AIKB", "version": version}:
        raise Refused(message)
    return bundle


_SWAP = """\
umask 077
pid=$1 old=$2 new=$3 backup=$4 result=$5 expected=$6 remaining=$7 opener=$8 id=$9

report() {
    printf '%s\\n' "$1" > "$result.tmp" && /bin/mv -f "$result.tmp" "$result"
}

while kill -0 "$pid" 2>/dev/null; do
    if [ "$remaining" -le 0 ]; then
        report failed
        exit 1
    fi
    /bin/sleep 1
    remaining=$((remaining - 1))
done

if [ -e "$backup" ] || [ -L "$backup" ] || ! /bin/mv "$old" "$backup"; then
    report failed
    "$opener" "$old"
    exit 1
fi

if [ -e "$old" ] || [ -L "$old" ]; then
    report failed  # something else took the place of the app: leave it and the old app alone
    exit 1
fi

if /bin/mv "$new" "$old"; then
    if [ "$(/usr/bin/stat -f %d:%i "$old")" != "$id" ]; then
        report failed
        exit 1
    fi
    output="$new.version"
    "$old/Contents/MacOS/AIKB" --version > "$output" &
    probe=$!
    (
        /bin/sleep 60
        kill -KILL "$probe" 2>/dev/null
    ) &
    timer=$!
    verified=false
    if wait "$probe" && [ "$(/bin/cat "$output")" = "$expected" ]; then
        verified=true
    fi
    kill "$timer" 2>/dev/null || :
    if "$verified" && report updated && "$opener" "$old"; then
        exit 0
    fi
    /bin/mv "$old" "$new" || { report failed; exit 1; }
fi

/bin/mv "$backup" "$old" || { report failed; exit 1; }
report failed
"$opener" "$old"
exit 1
"""


def _identity(path):
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode):
        raise Refused("An update folder was replaced unexpectedly.")
    return [info.st_dev, info.st_ino]


def _state_file():
    return platform_dirs.state_dir().resolve() / "update-install.json"


def _backup(folder):
    return folder.with_name(folder.name + ".backup")


def _result(state, folder):
    return state.with_name(folder.name + ".result")


def _recent(state):
    return 0 <= time.time() - state.stat().st_mtime < HELPER_SECONDS


def _reserve(state, record):
    state.parent.mkdir(parents=True, exist_ok=True)
    with suppress(FileNotFoundError):
        if not _recent(state):
            state.unlink()
    try:
        saved = state.open("x", encoding="utf-8")
    except FileExistsError:
        raise Refused("An earlier update is still waiting to finish.") from None
    try:
        with saved:
            json.dump(record, saved)
    except BaseException:
        state.unlink(missing_ok=True)
        raise


def _spawn_setup(args, cwd):
    """Start the setup without AIKB's library folder, so that it holds no file it has to replace."""
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    quiet = dict(cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    folder = getattr(sys, "_MEIPASS", None)
    if not folder:
        return subprocess.Popen(args, **quiet)
    import ctypes

    kernel = ctypes.windll.kernel32
    kernel.SetDllDirectoryW(None)
    try:
        return subprocess.Popen(args, **quiet)
    finally:
        kernel.SetDllDirectoryW(str(folder))


def _start_windows(exe, folder, version, pid, waits, spawn=_spawn_setup):
    """The new setup is the helper: it waits for AIKB to end, installs, says how it went and opens AIKB."""
    state = _state_file()
    if (folder.resolve().parent != state.parent.resolve() or not folder.name.startswith(PREFIX)
            or not isinstance(version, str) or not updates.FORM.fullmatch(version)):
        raise Refused("AIKB cannot use this update folder.")
    record = dict(exe=str(exe), folder=str(folder), version=version, folder_id=_identity(folder))
    setup = folder / _windows_name(version)
    sums = (folder / "SHA256SUMS").read_bytes()
    checksum = _signed_checksum(sums, (folder / "SHA256SUMS.sig").read_bytes(), setup.name)
    result = _result(state, folder)
    started = result.with_name(f"{result.name}.started-{uuid.uuid4().hex[:8]}")  # one for each try
    _reserve(state, record)
    helper = None
    try:
        if _file_hash(setup).encode() != checksum:
            raise Refused("The update download changed. Download it again.")
        helper = spawn(
            [str(setup), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/FORCECLOSEAPPLICATIONS",
             f"/LOG={state.with_name(folder.name + '.log')}", f"/AIKBRESULT={result}", f"/AIKBSTARTED={started}", f"/AIKBAPP={exe}",
             f"/AIKBPID={int(pid)}"], state.parent)
        # Security software can stop the setup. AIKB closes only once the setup says that it runs.
        end = time.monotonic() + waits
        while not started.exists():
            if helper.poll() is not None or time.monotonic() > end:
                raise Refused("Windows did not start the update. Use the download page instead.")
            time.sleep(0.1)
        return helper
    except BaseException:
        if helper is not None:
            with suppress(OSError):  # a setup that comes late sees that nobody waits for it any more
                started.with_name(started.name + ".cancelled").touch()
            helper.kill()
        started.unlink(missing_ok=True)
        state.unlink(missing_ok=True)
        raise


_LINUX_HELPER = """\
set -u
trap '' HUP
pid=$1 waits=$2 started=$3 result=$4 exe=$5 archive=$6 checksum=$7
shift 7
ctl=$1 launcher=$2
shift 2
report() {
    printf '%s\\n' "$1" > "$result.tmp" && mv -f "$result.tmp" "$result"
}
: > "$started" || exit 1
while kill -0 "$pid" 2>/dev/null; do
    if [ "$waits" -le 0 ]; then
        report failed
        exit 1
    fi
    sleep 1
    waits=$((waits - 1))
done
if "$exe" --prepare-linux-update "$archive" "$checksum" && "$ctl" update --bundle "$archive" "$@"; then
    report updated
else
    report failed
fi
exec "$launcher"
"""


def _linux_child_env():
    env = {**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"}
    for key in ("LD_LIBRARY_PATH", "LIBPATH"):
        if key + "_ORIG" in env:
            env[key] = env[key + "_ORIG"]
        else:
            env.pop(key, None)
    if bundled := getattr(sys, "_MEIPASS", None):
        for key in ("GI_TYPELIB_PATH", "GDK_PIXBUF_MODULE_FILE", "GTK_DATA_PREFIX", "GTK_EXE_PREFIX",
                    "GTK_PATH", "GTK_THEME", "GIO_MODULE_DIR", "GIO_EXTRA_MODULES", "GSETTINGS_SCHEMA_DIR",
                    "QT_PLUGIN_PATH", "QML2_IMPORT_PATH", "TCL_LIBRARY", "TK_LIBRARY"):
            if key in env:
                kept = [value for value in env[key].split(os.pathsep)
                        if value != bundled and not value.startswith(bundled + os.sep)]
                if kept:
                    env[key] = os.pathsep.join(kept)
                else:
                    env.pop(key)
    return env


def prepare_linux_update(archive, checksum):
    """Run from the old executable after the GUI exits, before replacing its tree."""
    archive = Path(archive)
    try:
        with archive.open("rb") as file:
            if _sha256_stream(file) != checksum:
                return 1
            file.seek(0)
            with tarfile.open(fileobj=file, mode="r:gz") as tar:
                members = _linux_members(tar)
                scratch = archive.parent / "installer"
                scratch.mkdir(mode=0o700)
                tar.extractall(scratch, members=members, filter="data")
        return 0
    except (OSError, ValueError, tarfile.TarError, EOFError):
        return 1


def _linux_helper_command(script, env):
    """Run the helper in a scope of its own: a desktop may end everything it started together with AIKB."""
    args = ["/bin/sh", str(script)]
    if runner := shutil.which("systemd-run", path=env.get("PATH")):
        scope = [runner, "--user", "--scope", "--quiet", "--"]
        with suppress(OSError, subprocess.SubprocessError):
            subprocess.run([*scope, "/bin/sh", "-c", ":"], env=env, check=True, timeout=5, stdin=subprocess.DEVNULL,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return [*scope, *args]
    return args  # no service manager for this person: a session of its own has to do


def _start_linux(installation, folder, version, pid, waits):
    exe, prefix, launcher, desktop, data = installation
    state = _state_file()
    if (folder.resolve().parent != state.parent or not folder.name.startswith(PREFIX)
            or not isinstance(version, str) or not updates.FORM.fullmatch(version)):
        raise Refused("AIKB cannot use this update folder.")
    archive = folder / _linux_name(version)
    checksum = _signed_checksum((folder / "SHA256SUMS").read_bytes(),
                                (folder / "SHA256SUMS.sig").read_bytes(), archive.name).decode()
    record = dict(exe=str(exe), folder=str(folder), version=version, folder_id=_identity(folder))
    result = _result(state, folder)
    started = result.with_name(result.name + ".started")
    script = folder / "update.sh"
    env = _linux_child_env()
    args = _linux_helper_command(script, env)
    _reserve(state, record)
    helper = None
    try:
        if _file_hash(archive) != checksum:
            raise Refused("The update download changed. Download it again.")
        script.write_text(_LINUX_HELPER, encoding="utf-8")
        helper = subprocess.Popen(
            [*args, str(pid), str(max(0, min(60, int(waits)))), str(started), str(result), str(exe),
             str(archive), checksum, str(folder / "installer" / _CTL), str(launcher),
             "--prefix", str(prefix), "--bin-dir", str(launcher.parent),
             "--apps-dir", str(desktop.parent), "--data-dir", str(data)],
            cwd=state.parent, start_new_session=True, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        end = time.monotonic() + min(waits, 5)
        while not started.exists():
            if helper.poll() is not None or time.monotonic() > end:
                raise Refused("Linux did not start the update. Use the download page instead.")
            time.sleep(0.05)
        return helper
    except BaseException:
        if helper is not None:
            helper.kill()
            helper.wait()
        started.unlink(missing_ok=True)
        state.unlink(missing_ok=True)
        raise


def start(folder, version, *, pid=None, waits=60, opener="/usr/bin/open"):
    """Hand a checked update to a helper that can run after this process exits."""
    if sys.platform == "win32":
        exe = _windows_exe()
        if exe is None:
            raise Refused("AIKB cannot replace this copy of the app.")
        return _start_windows(exe, folder, version, os.getpid() if pid is None else pid, min(waits, 30))
    if sys.platform == "linux":
        installation = _linux_install()
        if installation is None:
            raise Refused("AIKB cannot replace this copy of the app.")
        return _start_linux(installation, folder, version, os.getpid() if pid is None else pid, waits)
    old = _bundle()
    if old is None or folder.parent != old.parent or not folder.name.startswith(PREFIX):
        raise Refused("AIKB cannot replace this copy of the app.")
    new = folder / "unpacked/AIKB.app"
    state = _state_file()
    backup, result = _backup(folder), _result(state, folder)
    record = dict(bundle=str(old), folder=str(folder), backup=str(backup),
                  old_id=_identity(old), new_id=_identity(new), folder_id=_identity(folder))
    script = folder / "swap.sh"
    script.write_text(_SWAP, encoding="utf-8")
    expected = json.dumps({"app": "AIKB", "version": version})
    _reserve(state, record)
    try:
        return subprocess.Popen(
            ["/bin/sh", str(script), str(os.getpid() if pid is None else pid), str(old), str(new),
             str(backup), str(result), expected, str(waits), opener,
             "{}:{}".format(*record["new_id"])],
            cwd=folder, start_new_session=True, stdin=subprocess.DEVNULL,
            env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except BaseException:
        state.unlink(missing_ok=True)
        raise


def _discard(folder):
    """Remove the old app. Where macOS refuses that, it goes to the Trash."""
    try:
        shutil.rmtree(folder)
    except OSError:
        trash = Path.home() / ".Trash"
        with suppress(OSError):
            folder.rename(trash / f"AIKB before the update {time.strftime('%Y-%m-%d %H.%M.%S')}.app")


def _finish_installer(exe):
    state = _state_file()
    _sweep(state.parent)
    try:
        record = json.loads(state.read_text(encoding="utf-8"))
        folder = Path(record["folder"])
        if (record["exe"] != str(exe) or not folder.name.startswith(PREFIX)
                or folder.resolve().parent != state.parent.resolve()):
            return None
        result = _result(state, folder)
        try:
            status = result.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            if _recent(state):
                return None
            status = "updated"  # nobody could say how it went: the version that runs now does
        if status not in ("updated", "failed"):
            return None
        state.unlink()
        result.unlink(missing_ok=True)
        for left in result.parent.glob(result.name + ".started*"):
            left.unlink(missing_ok=True)
        if folder.exists() and _identity(folder) == record["folder_id"]:
            shutil.rmtree(folder, ignore_errors=True)  # the setup may still be ending; _sweep gets the rest
        return "updated" if status == "updated" and VERSION == record["version"] else "failed"
    except (OSError, ValueError, TypeError, KeyError, RuntimeError):
        return None


def _sweep(parent):
    """Remove what an interrupted update left more than a day ago."""
    with suppress(OSError):
        for path in parent.glob(PREFIX + "*"):
            with suppress(OSError):
                if time.time() - path.lstat().st_mtime < 24 * 3600:
                    continue
                if path.is_dir() and not path.is_symlink():
                    shutil.rmtree(path, ignore_errors=True)
                else:
                    path.unlink()


def finish():
    """Consume the helper's result after the desktop starts, keeping any needed recovery copy."""
    if sys.platform == "win32":
        exe = _windows_exe()
        return _finish_installer(exe) if exe else None
    if sys.platform == "linux":
        installation = _linux_install()
        return _finish_installer(installation[0]) if installation else None
    old = _bundle()
    if old is None:
        return None
    state = _state_file()
    try:
        record = json.loads(state.read_text(encoding="utf-8"))
        folder, backup = Path(record["folder"]), Path(record["backup"])
        if (record["bundle"] != str(old) or folder.parent != old.parent
                or not folder.name.startswith(PREFIX) or backup != _backup(folder)):
            return None
        result = _result(state, folder)
        try:
            status = result.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            # The computer stopped before the helper could say how it went. What is installed now says it.
            if _recent(state):
                return None
            status = "updated" if _identity(old) == record["new_id"] else "failed"
        if status not in ("updated", "failed"):
            return None
        if status == "updated" and _identity(old) == record["new_id"]:
            if backup.exists() and _identity(backup) == record["old_id"]:
                _discard(backup)
        elif status != "failed" or _identity(old) != record["old_id"]:
            return None
        if folder.exists() and _identity(folder) == record["folder_id"]:
            shutil.rmtree(folder, ignore_errors=True)
        result.unlink(missing_ok=True)
        state.unlink()
        return status
    except (OSError, ValueError, TypeError, KeyError):
        return None
