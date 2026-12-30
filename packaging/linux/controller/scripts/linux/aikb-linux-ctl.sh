#!/usr/bin/env bash
# Per-user Linux lifecycle manager for AIKB 2.0 Milestone 0.
# Supports: preflight | install | update | repair | uninstall | status
#
# Never requires root for app install/update/repair/uninstall.
# Never deletes or overwrites user knowledge in --data-dir on update or uninstall.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/../.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-python3}"

CMD="${1:-}"
if [[ -z "$CMD" || "$CMD" == "-h" || "$CMD" == "--help" ]]; then
  cat <<'EOF'
Usage: aikb-linux-ctl.sh <command> [options]

Commands:
  preflight [--gui gtk|qt]
  install   --bundle <dir|tar.gz> [--prefix <dir>] [--bin-dir <dir>] [--apps-dir <dir>] [--data-dir <dir>]
  update    --bundle <dir|tar.gz> [--prefix <dir>] [--bin-dir <dir>] [--apps-dir <dir>] [--data-dir <dir>] [--simulate-failure]
  repair    [--bundle <dir|tar.gz>] [--prefix <dir>] [--bin-dir <dir>] [--apps-dir <dir>] [--data-dir <dir>]
  uninstall [--prefix <dir>] [--bin-dir <dir>] [--apps-dir <dir>] [--data-dir <dir>]
  status    [--prefix <dir>] [--data-dir <dir>]
EOF
  exit 0
fi
shift

BUNDLE=""
PREFIX="${XDG_DATA_HOME:-${HOME}/.local/share}/aikb-app"
BIN_DIR="${HOME}/.local/bin"
APPS_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/applications"
DATA_DIR="${XDG_DATA_HOME:-${HOME}/.local/share}/aikb-data"
GUI_BACKEND="gtk"
SIMULATE_FAILURE=0

while [[ $# -gt 0 ]]; do
  case "$1" in
    --bundle) BUNDLE="$2"; shift 2 ;;
    --prefix) PREFIX="$2"; shift 2 ;;
    --bin-dir) BIN_DIR="$2"; shift 2 ;;
    --apps-dir) APPS_DIR="$2"; shift 2 ;;
    --data-dir) DATA_DIR="$2"; shift 2 ;;
    --gui) GUI_BACKEND="$2"; shift 2 ;;
    --simulate-failure) SIMULATE_FAILURE=1; shift ;;
    *) echo "Unknown option: $1" >&2; exit 2 ;;
  esac
done

exec "$PYTHON_BIN" - "$CMD" "$ROOT_DIR" "$BUNDLE" "$PREFIX" "$BIN_DIR" "$APPS_DIR" "$DATA_DIR" "$GUI_BACKEND" "$SIMULATE_FAILURE" <<'PY'
import sys
sys.path[:] = [p for p in sys.path if p]  # no modules from the current folder
import fcntl
import hashlib
import json
import os
import errno
import shlex
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import uuid
import zlib
from pathlib import Path

cmd, root_dir, bundle_arg, prefix_arg, bin_dir_arg, apps_dir_arg, data_dir_arg, gui_backend, sim_fail_arg = sys.argv[1:10]
sim_fail = sim_fail_arg == "1"

sys.path.insert(0, root_dir)
from src.linux_runtime import check_linux_runtime

prefix = Path(prefix_arg).expanduser().resolve()
bin_dir = Path(bin_dir_arg).expanduser().resolve()
apps_dir = Path(apps_dir_arg).expanduser().resolve()
data_dir = Path(data_dir_arg).expanduser().resolve()

current_dir = prefix / "current"
previous_dir = prefix / "previous"
state_file = prefix / "install-state.json"
launcher_path = bin_dir / "aikb"
desktop_path = apps_dir / "aikb.desktop"
# Present only while an update is in flight; survives SIGKILL.
journal_file = prefix / "update-journal.json"
recover_dir = prefix / "staging-recover"
recovered = None
identity = {"owner": "AIKB-v1", "prefix": str(prefix), "data_dir": str(data_dir),
            "launcher": str(launcher_path), "desktop_file": str(desktop_path)}


def emit(payload: dict) -> None:
    if recovered:
        payload["recovered"] = recovered
    print(json.dumps(payload, indent=2))


def owned(record) -> bool:
    return isinstance(record, dict) and all(record.get(k) == v for k, v in identity.items())


def _fsync_dir(dir_path: Path) -> None:
    """Fsync a directory so renames/unlinks within it survive power loss."""
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    try:
        fd = os.open(dir_path, flags)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError as exc:
        if exc.errno not in (errno.EINVAL, errno.EBADF, errno.EPERM, errno.EACCES, errno.EROFS):
            raise
    finally:
        os.close(fd)


def write_file_durable(path: Path, text: str, mode: int | None = None) -> None:
    with path.open("w", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    if mode is not None:
        path.chmod(mode)
    _fsync_dir(path.parent)


def write_json_atomic(path: Path, payload: dict) -> None:
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("x", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    _fsync_dir(path.parent)


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_dir_against_manifest(target_dir: Path) -> tuple[bool, list[str], dict]:
    manifest_path = target_dir / "aikb-manifest.json"
    if not manifest_path.exists():
        return False, ["Missing aikb-manifest.json"], {}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    errors: list[str] = []
    for rel, expected in manifest.get("files", {}).items():
        fp = target_dir / rel
        if not fp.exists():
            errors.append(f"Missing file: {rel}")
        elif sha256_file(fp) != expected:
            errors.append(f"Checksum mismatch: {rel}")
    return (len(errors) == 0), errors, manifest


class BundleError(Exception):
    pass


def describe(exc: BaseException) -> str:
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return "Insufficient disk space"
    if isinstance(exc, FileNotFoundError):
        return f"Bundle not found: {exc.filename}"
    if isinstance(exc, (tarfile.TarError, EOFError, zlib.error)):
        return f"Bundle archive is corrupt or incomplete: {exc}"
    return f"{type(exc).__name__}: {exc}"


def extract_or_copy_bundle(bundle_src: Path, dest_dir: Path, work: Path) -> None:
    """Unpack into journaled scratch on the prefix filesystem, then rename the app
    tree to dest_dir, so dest_dir only ever appears complete. Scratch is removed."""
    if dest_dir.exists():
        raise BundleError(f"{dest_dir.name} already exists")
    try:
        work.mkdir()
        if bundle_src.is_dir():
            top = work / "tree"
            shutil.copytree(bundle_src, top)
        elif bundle_src.name.endswith((".tar.gz", ".tgz")):
            with tarfile.open(bundle_src, "r:gz") as tf:
                tf.extractall(work / "x", filter="data")
            entries = list((work / "x").iterdir())
            single = len(entries) == 1 and entries[0].is_dir() and (entries[0] / "aikb-manifest.json").exists()
            top = entries[0] if single else work / "x"
        else:
            raise BundleError(f"Unsupported bundle path: {bundle_src}")
        materialize_symlinks(top)
        top.rename(dest_dir)
        _fsync_dir(dest_dir.parent)
    except (tarfile.TarError, EOFError, zlib.error, OSError, ValueError) as exc:
        raise BundleError(describe(exc)) from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)


def materialize_symlinks(top: Path) -> None:
    """Replace in-tree symlinks with copies, as the original copytree did.

    Installed trees never contain symlinks (pristine() and the ownership checks
    refuse them); links that leave the bundle are rejected."""
    root = top.resolve()
    for link in sorted((p for p in top.rglob("*") if p.is_symlink()), key=lambda p: len(p.parts), reverse=True):
        target = link.resolve()
        if target != root and root not in target.parents or not target.exists():
            raise BundleError(f"Bundle symlink leaves the bundle or is dangling: {link.relative_to(top)}")
        tmp = link.with_name(f".{link.name}.{uuid.uuid4().hex}")
        if target.is_dir():
            shutil.copytree(target, tmp)
        else:
            shutil.copy2(target, tmp)
        link.unlink()
        tmp.rename(link)


def tree_bytes(tree: Path) -> int:
    return sum(p.stat().st_size for p in tree.rglob("*") if p.is_file() and not p.is_symlink()) if tree.is_dir() else 0


def fail(action: str, message: str, code: int = 1, **extra) -> None:
    emit({"status": "error", "action": action, "message": message, **extra})
    raise SystemExit(code)


def write_launcher_and_desktop(target_dir: Path, data_root: Path) -> None:
    bin_dir.mkdir(parents=True, exist_ok=True)
    apps_dir.mkdir(parents=True, exist_ok=True)

    exe_path = target_dir / "AIKB"
    if not exe_path.exists():
        raise FileNotFoundError(f"Bundle missing executable: {exe_path}")
    exe_path.chmod(exe_path.stat().st_mode | stat.S_IXUSR)

    launcher_script, desktop_entry = render_entries(target_dir, data_root)
    write_file_durable(launcher_path, launcher_script, mode=0o755)
    write_file_durable(desktop_path, desktop_entry)


def _desktop_exec_quote(arg: str) -> str:
    """Quote an Exec= argument per the freedesktop.org Desktop Entry Specification."""
    reserved = set(' \t\n"\'\\><~|&;$*?()#`%')
    if not arg or any(ch in reserved for ch in arg):
        # First apply Exec double-quote escaping (\, ", `, $) and field-code %% escaping,
        # then Desktop Entry string escaping (double backslashes for raw .desktop file).
        escaped = (
            arg.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("`", "\\`")
            .replace("$", "\\$")
            .replace("%", "%%")
        )
        file_escaped = escaped.replace("\\", "\\\\")
        return f'"{file_escaped}"'
    return arg


def is_ours(path: Path, data_root: Path) -> bool:
    """The launcher or desktop entry as AIKB writes it, or cut off while writing. The version that wrote it may be gone, so with or without the icon."""
    index = (launcher_path, desktop_path).index(path)
    return any(render_entries(current_dir, data_root, icon)[index].encode().startswith(path.read_bytes()) for icon in (True, False))


def render_entries(target_dir: Path, data_root: Path, icon: bool | None = None) -> tuple[str, str]:
    exe_path = target_dir / "AIKB"
    q_data = shlex.quote(str(data_root))
    q_exe = shlex.quote(str(exe_path))
    launcher_script = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'if [[ -z "${AIKB_DATA_DIR:-}" ]]; then\n'
        f"  export AIKB_DATA_DIR={q_data}\n"
        "fi\n"
        f'exec {q_exe} "$@"\n'
    )
    picture = target_dir / "aikb.png"  # an older version that someone goes back to has none
    desktop_entry = (
        "[Desktop Entry]\n"
        "Version=1.0\n"
        "Type=Application\n"
        "Name=AIKB\n"
        "Comment=AIKB 2.0 Local Knowledge Base\n"
        f"Exec={_desktop_exec_quote(str(launcher_path))}\n"
        + (f"Icon={str(picture).replace(chr(92), chr(92) * 2)}\n" if (picture.is_file() if icon is None else icon) else "") +
        "Terminal=false\n"
        "Categories=Utility;\n"
        "StartupWMClass=AIKB\n"
    )
    return launcher_script, desktop_entry


def save_state(manifest: dict, action: str, rolled_back: bool = False, txn: str | None = None) -> dict:
    prefix.mkdir(parents=True, exist_ok=True)
    state = {
        "app_version": manifest.get("app_version"),
        "format_version": manifest.get("format_version"),
        "gui_backend": manifest.get("gui_backend", "gtk"),
        "prefix": str(prefix),
        "data_dir": str(data_dir),
        "launcher": str(launcher_path),
        "desktop_file": str(desktop_path),
        "owner": "AIKB-v1",
        "checksums": {str(path): sha256_file(path) for path in
                      (launcher_path, desktop_path, current_dir / "aikb-manifest.json",
                       previous_dir / "aikb-manifest.json") if path.is_file()},
        "last_action": action,
        "rolled_back": rolled_back,
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if txn:
        state["txn"] = txn  # commit marker: this update's outcome is on disk
    write_json_atomic(state_file, state)
    return state


def pristine(tree: Path) -> bool:
    """True only if the tree holds exactly its manifest's files, all verified."""
    try:
        ok, _, manifest = verify_dir_against_manifest(tree)
        entries = list(tree.rglob("*"))
        return (ok and not any(p.is_symlink() for p in entries)
                and {p.relative_to(tree).as_posix() for p in entries if not p.is_dir()}
                == {*manifest["files"], "aikb-manifest.json"})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return False


def known_remnant(tree: Path, manifests: list[dict], copy_of: Path | None = None) -> bool:
    """True if every remaining file is a verified file of a known app version:
    what a killed rmtree of an installed tree leaves behind. No symlinks, no
    unlisted or modified files (those may be the user's)."""
    try:
        for p in tree.rglob("*"):
            if p.is_symlink():
                return False
            if p.is_dir():
                continue
            rel = p.relative_to(tree).as_posix()
            if rel == "aikb-manifest.json":
                if not any(sha256_file(p) == m.get("_index") for m in manifests):
                    return False
            elif not any(m.get("files", {}).get(rel) == sha256_file(p) for m in manifests):
                # A copy killed mid-file leaves a truncated prefix of its source.
                src = copy_of / rel if copy_of else None
                if not (src and src.is_file() and not src.is_symlink()
                        and src.stat().st_size > p.stat().st_size
                        and src.read_bytes().startswith(p.read_bytes())):
                    return False
        return True
    except (OSError, ValueError):
        return False


def load_manifest(tree: Path) -> dict:
    index = tree / "aikb-manifest.json"
    m = json.loads(index.read_text(encoding="utf-8"))
    m["_index"] = sha256_file(index)
    return m


def discard(tree: Path, known: list[dict] | None = None, copy_of: Path | None = None, *, uninstall: bool = False) -> None:
    """Delete an exact app copy or a remnant of known versions; move anything
    else aside instead of deleting it."""
    if not tree.exists():
        return
    # When recovering a journaled removal, a replacement manifest cannot
    # authorize its own deletion. Only the recorded versions are disposable.
    if (not uninstall and pristine(tree)) or (known and known_remnant(tree, known, copy_of)):
        shutil.rmtree(tree)
    else:
        tree.rename(Path(tempfile.mkdtemp(prefix="recovered-", dir=prefix)) / tree.name)


def recover_interrupted_update() -> str:
    """Finish or undo a killed install, update, repair, or uninstall. Safe to repeat if killed again.

    Only the journaled scratch (.extract-<txn>, .trash-<txn>) is deleted outright;
    anything unverifiable is moved to recovered-* for manual review."""
    try:
        journal = json.loads(journal_file.read_text(encoding="utf-8"))
        if not owned(journal):
            refuse("Interrupted update ownership or paths do not match")
        txn, phase, jcmd = journal["txn"], journal["phase"], journal.get("cmd", "update")
        if not (isinstance(txn, str) and txn.isalnum()) or jcmd not in ("install", "update", "repair", "uninstall"):
            refuse("Unknown update journal")
        state = (
            json.loads(state_file.read_text(encoding="utf-8"))
            if state_file.exists() or jcmd not in ("install", "uninstall")
            else None
        )
        if state is not None and not owned(state):
            refuse("Interrupted update ownership or paths do not match")
        staging = prefix / f"staging-{jcmd}"
        shutil.rmtree(prefix / f".extract-{txn}", ignore_errors=True)

        if state is not None and state.get("txn") == txn:
            outcome = "rolled_back" if state.get("rolled_back") else "completed"
            discard(staging)
        elif jcmd == "install":
            outcome = undo_install(journal, staging)
        elif jcmd == "repair":
            outcome = finish_repair(journal, staging, txn)
        elif jcmd == "uninstall":
            outcome = finish_uninstall(journal, state)
        elif phase == "prepare":
            # current was never touched; previous is still the last verified copy.
            index = previous_dir / "aikb-manifest.json"
            discard(staging)
            if previous_dir.exists() and not (
                    pristine(previous_dir) and state["checksums"].get(str(index)) == sha256_file(index)):
                discard(previous_dir)
            outcome = "discarded"
        elif phase == "copy-previous":
            # This transaction was replacing previous with a copy of the intact current.
            discard(staging)
            shutil.rmtree(previous_dir, ignore_errors=True)
            outcome = "discarded"
        elif phase == "activate":
            index = previous_dir / "aikb-manifest.json"
            if not pristine(previous_dir) or sha256_file(index) != journal["previous_manifest"]:
                refuse("Previous version failed verification; manual review required")
            for path in (launcher_path, desktop_path):
                # Accept the recorded file or a truncated write of it, never a user edit.
                if path.exists() and sha256_file(path) != state["checksums"].get(str(path)) \
                        and not is_ours(path, data_dir):
                    refuse("Modified launcher or desktop entry")
            # Free space before copying: staging and a half-deleted current hold
            # only verified files of known versions on a tight disk.
            known = [load_manifest(previous_dir)]
            if staging.exists() and pristine(staging):
                known.append(load_manifest(staging))
            discard(staging)
            discard(current_dir, known)
            discard(recover_dir, known[:1], copy_of=previous_dir)  # killed earlier recovery
            shutil.copytree(previous_dir, recover_dir)
            if not pristine(recover_dir):
                refuse("Restored copy failed verification")
            recover_dir.rename(current_dir)
            _fsync_dir(prefix)
            write_launcher_and_desktop(current_dir, data_dir)
            manifest = json.loads((current_dir / "aikb-manifest.json").read_text(encoding="utf-8"))
            save_state(manifest, "update_rollback", rolled_back=True, txn=txn)
            outcome = "rolled_back"
        else:
            refuse("Unknown update journal phase")
        shutil.rmtree(prefix / f".trash-{txn}", ignore_errors=True)
        journal_file.unlink()
        _fsync_dir(prefix)
        return outcome if jcmd == "update" else f"{jcmd}_{outcome}"
    except (OSError, ValueError, KeyError, TypeError):
        refuse("Cannot recover interrupted update; manual review required")


def undo_install(journal: dict, staging: Path) -> str:
    """A killed first install is removed again, so install can simply be rerun."""
    if state_file.exists():
        refuse("Interrupted install left unexpected state; manual review required")
    discard(staging)
    if journal["phase"] == "activate" and current_dir.exists():
        index = current_dir / "aikb-manifest.json"
        if pristine(current_dir) and sha256_file(index) == journal.get("manifest"):
            shutil.rmtree(current_dir)
        else:
            discard(current_dir)
    for path in (launcher_path, desktop_path):
        if path.exists():
            if not is_ours(path, data_dir):
                refuse("Modified launcher or desktop entry")
            path.unlink()
    return "discarded"


def finish_repair(journal: dict, staging: Path, txn: str) -> str:
    """A killed repair rolls forward to its verified replacement tree."""
    if journal["phase"] == "prepare":
        discard(staging)
        return "discarded"
    want = journal["manifest"]

    def is_new(tree: Path) -> bool:
        return tree.is_dir() and pristine(tree) and sha256_file(tree / "aikb-manifest.json") == want

    if not is_new(current_dir):
        if not is_new(staging):
            refuse("Repaired copy failed verification; manual review required")
        trash = prefix / f".trash-{txn}"
        if current_dir.exists():
            if trash.exists():
                discard(current_dir)
            else:
                current_dir.rename(trash)
        staging.rename(current_dir)
        _fsync_dir(prefix)
    discard(staging)
    write_launcher_and_desktop(current_dir, data_dir)
    manifest = json.loads((current_dir / "aikb-manifest.json").read_text(encoding="utf-8"))
    save_state(manifest, "repair", txn=txn)
    return "completed"


def finish_uninstall(journal: dict, state: dict | None) -> str:
    """Finish a killed uninstall without touching user data_dir or user-edited files."""
    if journal.get("phase") != "remove":
        refuse("Unknown uninstall journal phase")
    checks = state.get("checksums", {}) if isinstance(state, dict) else {}
    for path in (launcher_path, desktop_path):
        if path.exists():
            expected_sha = checks.get(str(path))
            if not expected_sha or sha256_file(path) != expected_sha:
                refuse("Modified launcher or desktop entry")
            path.unlink()
            _fsync_dir(path.parent)
    known = journal.get("known_manifests", [])
    if not isinstance(known, list):
        refuse("Corrupt uninstall journal")
    for tree in (current_dir, previous_dir):
        if tree.exists():
            discard(tree, known, uninstall=True)
    if state_file.exists():
        state_file.unlink()
    _fsync_dir(prefix)
    return "completed"


def begin(action: str, phase: str = "prepare", **extra) -> tuple[str, dict]:
    txn = uuid.uuid4().hex
    journal = {**identity, "cmd": action, "txn": txn, "phase": phase, **extra}
    write_json_atomic(journal_file, journal)
    return txn, journal


def unpack(action: str, source: Path, staging: Path, txn: str) -> dict:
    """Extract and verify into staging, or clean up, close the journal and fail."""
    try:
        extract_or_copy_bundle(source, staging, prefix / f".extract-{txn}")
    except BundleError as exc:
        journal_file.unlink()
        fail(action, str(exc))
    ok, errors, manifest = verify_dir_against_manifest(staging)
    if ok and not pristine(staging):
        # Unlisted files would install, then make every later update refuse.
        ok, errors = False, ["Bundle contains files not listed in aikb-manifest.json"]
    if not ok:
        shutil.rmtree(staging, ignore_errors=True)
        journal_file.unlink()
        fail(action, "Bundle failed verification", errors=errors[:20])
    return manifest


if cmd == "preflight":
    report = check_linux_runtime(preferred_gui=gui_backend)
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["status"] in ("ok", "skipped_non_linux") else 3)

def refuse(reason):
    emit({"status": "error", "message": reason})
    raise SystemExit(2)


if cmd in ("install", "repair", "update", "uninstall"):
    if (prefix == data_dir or prefix in data_dir.parents or data_dir in prefix.parents
            or any(data_dir == p or data_dir in p.parents for p in (launcher_path, desktop_path))):
        refuse("Workspace overlaps application paths")
    managed = (current_dir, previous_dir, state_file, launcher_path, desktop_path,
               prefix / "staging-install", prefix / "staging-update", prefix / "staging-repair")
    if any(p.is_symlink() for p in (*managed, journal_file, recover_dir)):
        refuse("Managed paths cannot be symlinks")
    if cmd == "install":
        try:
            prefix.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            refuse(describe(exc))
    if prefix.is_dir():
        # Held until exit, so a running update is never mistaken for a dead one.
        lock_fd = os.open(prefix, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            refuse("Another lifecycle command is running")
        try:
            same = os.stat(prefix).st_ino == os.fstat(lock_fd).st_ino
        except FileNotFoundError:
            same = False
        if not same:  # removed by an uninstall that held the lock first
            refuse("Another lifecycle command is running")
    if journal_file.exists():
        recovered = recover_interrupted_update()
    if cmd == "uninstall" and recovered == "uninstall_completed":
        removed_rec: list[str] = []
        if prefix.exists() and not any(prefix.iterdir()):
            prefix.rmdir()
            removed_rec.append(str(prefix))
        data_files = (
            sorted(str(p.relative_to(data_dir)) for p in data_dir.rglob("*") if p.is_file())
            if data_dir.exists()
            else []
        )
        emit({
            "status": "ok",
            "action": "uninstall",
            "removed": removed_rec,
            "data_dir_preserved": data_dir.exists(),
            "preserved_file_count": len(data_files),
        })
        raise SystemExit(0)
    if any(p.exists() for p in managed[5:]):
        refuse("Existing staging directory requires manual review")
    if cmd == "install":
        if any(p.exists() for p in managed):
            # A rerun after an install that completed just before it was killed
            # (or any plain rerun) must not look like damage: report an owned,
            # pristine install of the requested version as already installed.
            already = None
            try:
                state = json.loads(state_file.read_text())
                checks = state["checksums"]
                if (owned(state) and not previous_dir.exists() and pristine(current_dir)
                        and all(p.exists() and not p.is_symlink() and sha256_file(p) == checks[str(p)]
                                for p in (launcher_path, desktop_path))):
                    already = load_manifest(current_dir).get("app_version")
            except (OSError, ValueError, KeyError, TypeError):
                already = None
            if already is None:
                refuse("Existing application paths require manual review")
            requested = None
            if bundle_arg:
                try:
                    with tarfile.open(Path(bundle_arg).expanduser(), "r:*") as tf:
                        member = tf.getmember("AIKB/aikb-manifest.json")
                        requested = json.load(tf.extractfile(member)).get("app_version")
                except (OSError, KeyError, ValueError, tarfile.TarError, AttributeError):
                    requested = None
            if bundle_arg and requested is None:
                refuse("Existing application paths require manual review")
            if requested is not None and requested != already:
                refuse(f"AIKB {already} is already installed; use update to install {requested}")
            emit({"status": "ok", "action": "install", "already_installed": True,
                  "installed_version": already})
            raise SystemExit(0)
    else:
        try:
            state = json.loads(state_file.read_text())
            if not owned(state):
                refuse("Installation ownership or paths do not match")
            checks = state["checksums"]
            for path in (launcher_path, desktop_path):
                if path.exists() and sha256_file(path) != checks[str(path)]:
                    refuse("Modified launcher or desktop entry")
            for tree in (current_dir, previous_dir):
                if not tree.exists():
                    continue
                index = tree / "aikb-manifest.json"
                if index.is_symlink() or sha256_file(index) != checks[str(index)]:
                    refuse("Unrecognized application manifest")
                files = json.loads(index.read_text())["files"]
                if not isinstance(files, dict) or "AIKB" not in files:
                    refuse("Invalid application manifest")
                for path in tree.rglob("*"):
                    rel = path.relative_to(tree).as_posix()
                    if path.is_symlink():
                        refuse("Unexpected symlink in installation")
                    if path.is_dir() and any(name.startswith(rel + "/") for name in files):
                        continue
                    if path != index and (not path.is_file() or rel not in files):
                        refuse("Unexpected content in installation")
                    if cmd == "uninstall" and path != index and sha256_file(path) != files[rel]:
                        refuse("Modified installation file requires manual review")
        except (OSError, ValueError, KeyError, TypeError):
            refuse("Cannot establish installation ownership")


if cmd == "install":
    if not bundle_arg:
        fail("install", "--bundle is required for install", 2)
    bundle_src = Path(bundle_arg).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    staging = prefix / "staging-install"
    txn, journal = begin("install")
    manifest = unpack("install", bundle_src, staging, txn)
    journal.update(phase="activate", manifest=sha256_file(staging / "aikb-manifest.json"))
    write_json_atomic(journal_file, journal)
    staging.rename(current_dir)
    _fsync_dir(prefix)
    write_launcher_and_desktop(current_dir, data_dir)
    state = save_state(manifest, "install", txn=txn)
    journal_file.unlink()
    _fsync_dir(prefix)
    emit({"status": "ok", "action": "install", "state": state})
    raise SystemExit(0)

if cmd == "update":
    if not bundle_arg:
        fail("update", "--bundle is required for update", 2)
    if not current_dir.exists():
        fail("update", "No existing installation found; run install first.")

    bundle_src = Path(bundle_arg).expanduser().resolve()
    staging = prefix / "staging-update"
    # Staging plus a fresh previous copy must fit; the old previous is freed first.
    app_bytes = tree_bytes(current_dir)
    need = 2 * app_bytes + (64 << 20)
    st = os.statvfs(prefix)
    free = st.f_bavail * st.f_frsize + tree_bytes(previous_dir)
    if free < need:
        fail("update", f"Insufficient disk space: need about {need >> 20} MiB free in {prefix.parent}, "
                       f"have {free >> 20} MiB", need_mib=need >> 20, free_mib=free >> 20)
    txn, journal = begin("update")
    new_manifest = unpack("update", bundle_src, staging, txn)

    # Create verified recovery copy of current app before swap (data_dir untouched)
    journal.update(phase="copy-previous")
    write_json_atomic(journal_file, journal)
    try:
        if previous_dir.exists():
            shutil.rmtree(previous_dir)
        shutil.copytree(current_dir, previous_dir)
    except OSError as exc:
        shutil.rmtree(previous_dir, ignore_errors=True)
        shutil.rmtree(staging, ignore_errors=True)
        journal_file.unlink()
        fail("update", f"Could not create recovery copy: {describe(exc)}")
    prev_ok, prev_errors, prev_manifest = verify_dir_against_manifest(previous_dir)
    if not prev_ok:
        shutil.rmtree(previous_dir, ignore_errors=True)  # it would block a repair and every later update
        shutil.rmtree(staging, ignore_errors=True)
        journal_file.unlink()
        fail("update", "Recovery copy verification failed", errors=prev_errors[:20])

    # From here current may be destroyed: record what a rollback must restore.
    journal.update(phase="activate", previous_manifest=sha256_file(previous_dir / "aikb-manifest.json"))
    write_json_atomic(journal_file, journal)
    try:
        shutil.rmtree(current_dir)
        staging.rename(current_dir)
        _fsync_dir(prefix)
        if sim_fail:
            raise RuntimeError("Simulated interrupted upgrade during activation")
        post_ok, post_errors, _ = verify_dir_against_manifest(current_dir)
        if not post_ok:
            raise RuntimeError(f"Post-update verification failed: {post_errors}")
        write_launcher_and_desktop(current_dir, data_dir)
        state = save_state(new_manifest, "update", rolled_back=False, txn=txn)
    except Exception as exc:
        # Automatic rollback to verified previous version; user data_dir untouched
        if current_dir.exists():
            shutil.rmtree(current_dir)
        shutil.copytree(previous_dir, current_dir)
        write_launcher_and_desktop(current_dir, data_dir)
        state = save_state(prev_manifest, "update_rollback", rolled_back=True, txn=txn)
        journal_file.unlink()
        _fsync_dir(prefix)
        emit({
            "status": "rolled_back",
            "action": "update",
            "error": str(exc),
            "restored_version": prev_manifest.get("app_version"),
            "data_preserved": data_dir.exists(),
            "state": state,
        })
        raise SystemExit(4)
    # Committed. Outside the try so a late failure cannot roll back a finished upgrade.
    journal_file.unlink()
    _fsync_dir(prefix)
    emit({"status": "ok", "action": "update", "previous_version": prev_manifest.get("app_version"), "state": state})
    raise SystemExit(0)

if cmd == "repair":
    ok, errors, manifest = verify_dir_against_manifest(current_dir) if current_dir.exists() else (False, ["Missing current install"], {})
    launcher_ok = launcher_path.exists() and os.access(launcher_path, os.X_OK)
    desktop_ok = desktop_path.exists()
    if not launcher_ok:
        errors.append("Launcher missing or not executable")
    if not desktop_ok:
        errors.append("Desktop entry missing")
    if ok and launcher_ok and desktop_ok:
        emit({"status": "ok", "action": "repair", "repaired": False, "message": "Installation already healthy"})
        raise SystemExit(0)

    source: Path | None = Path(bundle_arg).expanduser().resolve() if bundle_arg else None
    if source is None and previous_dir.exists():
        prev_ok, _, _ = verify_dir_against_manifest(previous_dir)
        if prev_ok:
            source = previous_dir

    if source is None:
        print(json.dumps({"status": "error", "action": "repair", "errors": errors, "message": "Provide --bundle to repair corrupted install"}, indent=2))
        raise SystemExit(1)

    staging = prefix / "staging-repair"
    txn, journal = begin("repair")
    s_manifest = unpack("repair", source, staging, txn)
    journal.update(phase="activate", manifest=sha256_file(staging / "aikb-manifest.json"))
    write_json_atomic(journal_file, journal)
    trash = prefix / f".trash-{txn}"
    if current_dir.exists():
        current_dir.rename(trash)
    staging.rename(current_dir)
    _fsync_dir(prefix)
    write_launcher_and_desktop(current_dir, data_dir)
    state = save_state(s_manifest, "repair", txn=txn)
    shutil.rmtree(trash, ignore_errors=True)
    journal_file.unlink()
    _fsync_dir(prefix)
    emit({
        "status": "ok",
        "action": "repair",
        "repaired": True,
        "prior_errors": errors,
        "state": state,
    })
    raise SystemExit(0)

if cmd == "uninstall":
    known_manifests = [load_manifest(tree) for tree in (current_dir, previous_dir) if tree.exists()]
    txn, journal = begin("uninstall", phase="remove", known_manifests=known_manifests)
    removed: list[str] = []
    for p in (launcher_path, desktop_path):
        if p.exists():
            p.unlink()
            _fsync_dir(p.parent)
            removed.append(str(p))
    for tree in (current_dir, previous_dir):
        if tree.exists():
            shutil.rmtree(tree)
            removed.append(str(tree))
    state_file.unlink()
    removed.append(str(state_file))
    journal_file.unlink()
    _fsync_dir(prefix)
    if not any(prefix.iterdir()):
        prefix.rmdir()
        removed.append(str(prefix))
    # Explicitly NEVER touch data_dir
    data_files = sorted(str(p.relative_to(data_dir)) for p in data_dir.rglob("*") if p.is_file()) if data_dir.exists() else []
    emit({
        "status": "ok",
        "action": "uninstall",
        "removed": removed,
        "data_dir_preserved": data_dir.exists(),
        "preserved_file_count": len(data_files),
    })
    raise SystemExit(0)

if cmd == "status":
    installed = current_dir.exists()
    ok, errors, manifest = verify_dir_against_manifest(current_dir) if installed else (False, ["Not installed"], {})
    check_launcher = launcher_path
    check_desktop = desktop_path
    if state_file.is_file():
        try:
            st_data = json.loads(state_file.read_text(encoding="utf-8"))
            if not check_launcher.exists() and isinstance(st_data.get("launcher"), str):
                check_launcher = Path(st_data["launcher"])
            if not check_desktop.exists() and isinstance(st_data.get("desktop_file"), str):
                check_desktop = Path(st_data["desktop_file"])
        except (OSError, ValueError):
            pass
    print(json.dumps({
        "status": "ok" if (installed and ok) else ("corrupted" if installed else "not_installed"),
        "installed": installed,
        "integrity_ok": ok,
        "errors": errors,
        "app_version": manifest.get("app_version"),
        "format_version": manifest.get("format_version"),
        "launcher_exists": check_launcher.exists(),
        "desktop_exists": check_desktop.exists(),
        "data_dir_exists": data_dir.exists(),
        "recovery_pending": journal_file.exists(),
        "recovery_command": (json.loads(journal_file.read_text()).get("cmd", "update")
                             if journal_file.exists() else None),
    }, indent=2))
    raise SystemExit(0)

print(json.dumps({"status": "error", "message": f"Unknown command: {cmd}"}))
raise SystemExit(2)
PY
