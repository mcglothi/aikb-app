"""Small cross-platform helpers the milestone code needs on every OS.

- lock_nb/unlock: non-blocking advisory lock on an open fd (fcntl on Unix, msvcrt on Windows).
- estimate_recovery_bytes: free space a verified recovery copy of a workspace needs.
- recreate_symlinks: put recorded symlinks back without ever following one.
- remove_tree: best-effort folder delete that also removes read-only files.
"""
from __future__ import annotations

import os
import shutil
import stat
from pathlib import Path


class LockHeld(Exception):
    """Another process holds the lock."""


if os.name == "nt":
    import msvcrt

    def lock_nb(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            raise LockHeld() from exc

    def unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def lock_nb(fd: int) -> None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LockHeld() from exc

    def unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


MARGIN = 64 * 1024 * 1024


def estimate_recovery_bytes(ws_dir: Path) -> int:
    """Peak extra space a migration needs on the state volume: the archive (at most the files' total size)
    plus a full unpacked copy used to verify it, plus a margin. Links are not followed."""
    total = 0
    for dirpath, dirnames, filenames in os.walk(ws_dir, followlinks=False):
        for name in filenames:
            try:
                st = os.lstat(os.path.join(dirpath, name))
            except OSError:
                continue
            if not os.path.islink(os.path.join(dirpath, name)):
                total += st.st_size
    return 2 * total + MARGIN


def recreate_symlinks(root: Path, links: dict[str, str]) -> list[str]:
    """Create each recorded link under root. Never writes through an existing link. Returns rels not restored."""
    failed: list[str] = []
    root = root.resolve()
    for rel, target in sorted(links.items()):
        dest = root / rel
        parent = dest.parent
        cur = parent
        unsafe = False
        while cur != root and root in cur.parents:
            if cur.is_symlink():
                unsafe = True
                break
            cur = cur.parent
        if unsafe or (root not in parent.resolve().parents and parent.resolve() != root) or os.path.lexists(dest):
            failed.append(rel)
            continue
        try:
            parent.mkdir(parents=True, exist_ok=True)
            os.symlink(target, dest)
        except OSError:
            failed.append(rel)
    return failed


def remove_tree(path: Path) -> None:
    """Delete a folder as far as possible, never raising. Windows won't delete read-only files, and Git
    objects are read-only, so make such a file writable and try once more. Links are never chmodded."""

    def retry(func, target, _exc):
        try:
            info = os.lstat(target)
            if not stat.S_ISLNK(info.st_mode) and not getattr(info, "st_reparse_tag", 0):
                os.chmod(target, info.st_mode | stat.S_IWRITE)
                func(target)
        except Exception:
            pass  # leave it behind, as before

    shutil.rmtree(path, onexc=retry)


def git_executable() -> str | None:
    """Find installed Git without launching macOS's developer-tools installer."""
    import shutil
    import subprocess
    import sys
    path = shutil.which("git")
    if path and not os.path.isabs(path):  # the PATH names the current folder, which may be a stranger's project
        path = None
    if sys.platform == "win32" and not path:
        for env in ("ProgramFiles", "ProgramW6432", "LOCALAPPDATA"):
            directory = os.environ.get(env)
            if not directory:
                continue
            prefix = Path(directory) / "Programs" if env == "LOCALAPPDATA" else Path(directory)
            candidate = prefix / "Git" / "cmd" / "git.exe"
            if candidate.is_file():
                path = str(candidate)
                break
    if sys.platform == "darwin" and path and os.path.realpath(path) == "/usr/bin/git":
        try:
            if subprocess.run(["/usr/bin/xcode-select", "-p"], capture_output=True, timeout=5).returncode != 0:
                path = None
        except (OSError, subprocess.SubprocessError):
            path = None
    if sys.platform == "darwin" and not path:
        for candidate in (Path("/opt/homebrew/bin/git"), Path("/usr/local/bin/git")):
            if candidate.is_file() and os.access(candidate, os.X_OK) and os.path.realpath(candidate) != "/usr/bin/git":
                path = str(candidate)
                break
    return path or bundled_git()


def bundled_git() -> str | None:
    """The Git inside the Windows app. An installed Git comes first: it knows the person's settings and sign-ins."""
    import sys
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return None
    candidate = Path(sys.executable).parent / "git" / "cmd" / "git.exe"
    return str(candidate) if candidate.is_file() else None


def git_available() -> bool:
    return git_executable() is not None
