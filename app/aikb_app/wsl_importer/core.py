"""Safe one-way import of an AIKB 1.x tree from WSL (or any folder) into a new Windows folder.

Guarantees: the source is only ever read; the destination must not exist; files are copied into a
sibling staging folder, hashed, verified, and renamed into place only when everything passes.
No assistant configuration is read or changed, and no credentials are copied on purpose
(anything stored *inside* the AIKB folder, including .git/config, is copied as-is).
Standard library only.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import uuid
from pathlib import Path, PurePosixPath

RESERVED = {"con", "prn", "aux", "nul", "conin$", "conout$",
            *(f"com{i}" for i in "123456789¹²³"), *(f"lpt{i}" for i in "123456789¹²³")}
BAD_CHARS = set('<>:"|?*\\') | {chr(c) for c in range(32)}
SKIP_ALWAYS = {"node_modules", "__pycache__", ".pytest_cache", ".mypy_cache"}
MARKER = ".aikb-import-staging"
# What `git init` would have probed on NTFS, plus no line-ending conversion.
COPY_GIT_CONFIG = {"core.autocrlf": "false", "core.filemode": "false",
                   "core.ignorecase": "true", "core.symlinks": "false"}
STAGING_PREFIX = ".ai-"  # + 8 hex chars, then "/t"
STAGING_LEN = len(STAGING_PREFIX) + 8 + 2
MAX_PATH = 259
MAX_DIR_PATH = 247
CHUNK = 1 << 20
WSL_TIMEOUT = 20
GIT_TIMEOUT = 300


class ImportRefused(Exception):
    """Stable `code` for UI text; `details` is a JSON-safe dict."""

    def __init__(self, code: str, message: str, details: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.details = code, message, details or {}

    def as_dict(self) -> dict:
        return {"status": "error", "code": self.code, "message": self.message, "details": self.details}


# ---------------------------------------------------------------- WSL

def _decode_wsl(raw: bytes) -> str:
    """wsl.exe's own output is UTF-16LE (with or without BOM) unless WSL_UTF8=1."""
    if raw.startswith(b"\xff\xfe") or b"\x00" in raw:
        text = raw.decode("utf-16-le", errors="replace")
    else:
        text = raw.decode("utf-8", errors="replace")
    return text.lstrip("\ufeff")


def _run_wsl(args: list[str], runner) -> bytes:
    try:
        res = runner(["wsl.exe", *args], capture_output=True, timeout=WSL_TIMEOUT, stdin=subprocess.DEVNULL)
    except FileNotFoundError:
        raise ImportRefused("wsl_missing", "WSL isn't installed on this computer.")
    except subprocess.TimeoutExpired:
        raise ImportRefused("wsl_timeout", "WSL didn't respond. Start your Linux distribution once, then try again.")
    except OSError as exc:
        raise ImportRefused("wsl_failed", f"Couldn't run WSL: {type(exc).__name__}")
    if res.returncode != 0:
        raise ImportRefused("wsl_failed", "WSL returned an error.", {"exit_code": res.returncode})
    return res.stdout


def list_distros(runner=subprocess.run) -> list[str]:
    names = [ln.strip() for ln in _decode_wsl(_run_wsl(["-l", "-q"], runner)).splitlines()]
    return [n for n in names if n and not n.lower().startswith("docker-desktop")]


def unc_path(distro: str, linux_path: str) -> str:
    parts = PurePosixPath(linux_path).parts
    if not linux_path.startswith("/") or ".." in parts or re.search(r'[\\/:*?"<>|]', distro) or distro in ("", ".", ".."):
        raise ImportRefused("bad_wsl_path", "That isn't a usable WSL path.")
    return "\\\\wsl.localhost\\" + "\\".join([distro, *parts[1:]])


def wsl_home(distro: str, runner=subprocess.run) -> str:
    out = _run_wsl(["-d", distro, "--exec", "printenv", "HOME"], runner).decode("utf-8", errors="replace").strip()
    if not out.startswith("/") or "\n" in out:
        raise ImportRefused("wsl_failed", "Couldn't find the home folder in that distribution.")
    return out


def looks_like_aikb(p: Path) -> bool:
    return p.is_dir() and any((p / m).exists() for m in (".aikb", "AGENTS.md", "_index.md", "_agents"))


def find_candidates(runner=subprocess.run, probe=looks_like_aikb) -> dict:
    """Look for ~/code/AIKB, ~/AIKB and ~/Documents/AIKB in each distro."""
    found, errors = [], []
    for distro in list_distros(runner):
        try:
            home = wsl_home(distro, runner)
            for rel in ("code/AIKB", "AIKB", "Documents/AIKB"):
                unc = unc_path(distro, f"{home.rstrip('/')}/{rel}")
                if probe(Path(unc)):
                    found.append({"distro": distro, "linux_path": f"{home.rstrip('/')}/{rel}", "path": unc})
        except ImportRefused as exc:
            errors.append({"distro": distro, "code": exc.code})
        except OSError as exc:
            errors.append({"distro": distro, "code": type(exc).__name__})
    return {"candidates": found, "errors": errors}


# ---------------------------------------------------------------- path rules

def is_wsl_unc(path: str) -> bool:
    low = str(path).replace("/", "\\").lower()
    for prefix in ("\\\\?\\unc\\", "\\\\.\\unc\\"):
        if low.startswith(prefix):
            low = "\\\\" + low[len(prefix):]
    return low.startswith(("\\\\wsl$\\", "\\\\wsl.localhost\\"))


def wake_wsl_source(path: str | Path, runner=subprocess.run) -> None:
    """Start the selected distro if its source share is currently unavailable."""
    text = str(path).replace("/", "\\")
    if not is_wsl_unc(text):
        return
    for prefix in ("\\\\?\\unc\\", "\\\\.\\unc\\"):
        if text.lower().startswith(prefix):
            text = "\\\\" + text[len(prefix):]
            break
    parts = text.lstrip("\\").split("\\")
    if len(parts) < 2 or not parts[1]:
        return
    distro = parts[1]
    unc_path(distro, "/")  # validate the distribution name before invoking WSL
    _run_wsl(["-d", distro, "--exec", "true"], runner)


def running_in_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def shared_workspace_problem(path: str, in_wsl: bool | None = None) -> str | None:
    """Why `path` can't be a live workspace (setup C in the design note), or None."""
    if is_wsl_unc(path):
        return "This folder is inside WSL. Windows and WSL can't safely share one AIKB folder."
    in_wsl = running_in_wsl() if in_wsl is None else in_wsl
    if in_wsl and re.match(r"^/mnt/[a-zA-Z](/|$)", str(path)):
        return "This folder is on the Windows drive. WSL and Windows can't safely share one AIKB folder."
    return None


def validate_paths(source: str | Path, dest: str | Path, in_wsl: bool | None = None) -> tuple[Path, Path]:
    for raw in (source, dest):
        if not str(raw).strip():
            raise ImportRefused("bad_path", "A folder path is empty.")
    src, dst = Path(source).expanduser(), Path(dest).expanduser()
    if not src.is_absolute() or not dst.is_absolute():
        raise ImportRefused("bad_path", "Both folders must be full paths.")
    problem = shared_workspace_problem(str(dst), in_wsl)
    if problem:
        raise ImportRefused("shared_destination", problem)
    if not src.is_dir():
        raise ImportRefused("source_missing", "The source folder doesn't exist or can't be read.")
    if src.is_symlink():
        raise ImportRefused("source_is_link", "Choose the real folder, not a link to it.")
    if not looks_like_aikb(src):
        raise ImportRefused("source_not_aikb", "That folder doesn't look like an AIKB.")
    if os.path.lexists(dst):
        raise ImportRefused("destination_exists", "The destination already exists. Pick a new folder name.")
    # resolve() follows links/junctions in the destination's parents, so re-check the real location.
    real_dst = dst.resolve()
    problem = shared_workspace_problem(str(real_dst), in_wsl)
    if problem:
        raise ImportRefused("shared_destination", problem)
    a = os.path.normcase(str(src.resolve())).casefold()
    b = os.path.normcase(str(real_dst)).casefold()
    if a == b or a.startswith(b + os.sep) or b.startswith(a + os.sep):
        raise ImportRefused("overlapping_paths", "Source and destination can't contain each other.")
    if not real_dst.parent.is_dir():
        raise ImportRefused("destination_parent_missing", "The destination's parent folder doesn't exist.")
    return src, real_dst


# ---------------------------------------------------------------- git

def _git(repo: Path, args: list[str], runner, git: str, *, check: bool = True, data: bytes | None = None) -> bytes:
    # safe.directory: WSL shares look foreign-owned to Git for Windows. Passed per call, nothing persisted.
    # fsmonitor/hooksPath: never execute programs named by the imported repo's config.
    cmd = [git, "-c", "safe.directory=*",
           "-c", "core.fsmonitor=false", "-c", f"core.hooksPath={os.devnull}",
           "-c", "core.autocrlf=false", "-c", "core.filemode=false", "-C", str(repo), *args]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_NOSYSTEM")}
    env["GIT_OPTIONAL_LOCKS"] = "0"  # status must not rewrite the source index
    feed = {"stdin": subprocess.DEVNULL} if data is None else {"input": data}
    res = runner(cmd, capture_output=True, timeout=GIT_TIMEOUT, env=env, **feed)
    if check and res.returncode != 0:
        raise ImportRefused("git_failed", "Git couldn't read the repository.",
                            {"command": args[0], "exit_code": res.returncode})
    return res.stdout


def _filter_drivers(repo: Path, runner, git: str) -> list[str]:
    """Filters defined by the repo's own config, which `git status` would execute.

    --local on purpose: the user's own global/system filters (Git for Windows ships LFS) are theirs.
    """
    out = _git(repo, ["config", "--local", "--includes", "--name-only", "--get-regexp", r"^filter\..*\.(clean|smudge|process)$"],
               runner, git, check=False)
    return sorted(set(out.decode("utf-8", "replace").split()))


def _filtered_paths(repo: Path, paths: list[str], runner, git: str) -> list[str]:
    """Paths that any attributes file (repo, user or system) sends through a filter.

    `git status` could then run that program on the source (git-lfs writes under .git/lfs). check-attr runs nothing.
    """
    if not paths:
        return []
    data = "".join(p + "\0" for p in paths).encode("utf-8", "surrogateescape")
    out = _git(repo, ["check-attr", "-z", "--stdin", "filter"], runner, git, data=data)
    fields = out.decode("utf-8", "surrogateescape").split("\0")
    return [p for p, value in zip(fields[0::3], fields[2::3]) if value not in ("unspecified", "unset")]


def git_snapshot(repo: Path, runner, git: str) -> dict:
    def run(*a, check=True):
        return _git(repo, list(a), runner, git, check=check).decode("utf-8", "surrogateescape")

    return {
        "head": run("rev-parse", "--verify", "-q", "HEAD", check=False).strip(),
        "branch": run("symbolic-ref", "-q", "HEAD", check=False).strip(),
        "refs": run("for-each-ref", "--format=%(refname) %(objectname)"),
        "stashes": run("stash", "list", "--format=%H"),
        "status": run("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=all"),
        "staged": run("ls-files", "--stage", "-z"),
    }


def _status_without_skipped(status: str, skipped: list[str]) -> list[str]:
    """Porcelain -z entries, minus untracked entries that live in folders we deliberately skipped."""
    entries, out, i = status.split("\0"), [], 0
    while i < len(entries):
        e = entries[i]
        i += 1
        if not e:
            continue
        if e[:2] in ("??", "!!") and any(e[3:] == s or e[3:].startswith(s + "/") for s in skipped):
            continue
        out.append(e)
        if "R" in e[:2] or "C" in e[:2]:
            out.append(entries[i])
            i += 1
    return out


def _tracked_paths(source: Path, runner, git: str) -> tuple[set[str], set[str]]:
    """(tracked files, every ancestor folder of a tracked file)."""
    raw = _git(source, ["ls-files", "-z"], runner, git).decode("utf-8", "surrogateescape")
    files = {p for p in raw.split("\0") if p}
    dirs = {str(a) for f in files for a in PurePosixPath(f).parents if str(a) != "."}
    return files, dirs


# ---------------------------------------------------------------- preflight

def _unverifiable_skips(source: Path, skipped: list[str]) -> list[str]:
    """Without Git: skipped folders that might hold tracked files, judged from the raw index bytes."""
    dot = source / ".git"
    try:
        index = (dot / "index").read_bytes()
    except FileNotFoundError:
        return []
    # v4 and split indexes don't store whole paths, so nothing can be ruled out.
    if index[4:8] == b"\0\0\0\x04" or any(dot.glob("sharedindex.*")):
        return list(skipped)
    return [s for s in skipped if (s + "/").encode("utf-8", "surrogateescape") in index]

def _win_len(s: str) -> int:
    return len(s.encode("utf-16-le", "surrogatepass")) // 2


def name_problems(rels: list[tuple[str, bool]], dest_prefix_len: int) -> dict[str, list[str]]:
    """`rels` = (posix relative path, is_dir). Pure function so case rules are testable anywhere."""
    out: dict[str, list[str]] = {}
    seen: dict[str, str] = {}
    for rel, is_dir in rels:
        name = rel.rsplit("/", 1)[-1]
        def add(kind, value=rel):
            out.setdefault(kind, []).append(value)
        if name.split(".")[0].rstrip(" ").lower() in RESERVED:
            add("reserved_name")
        if any(ch in BAD_CHARS for ch in name):
            add("invalid_char")
        if name.endswith((" ", ".")):
            add("trailing_dot_or_space")
        try:
            name.encode("utf-8")
        except UnicodeEncodeError:
            add("name_not_unicode", rel.encode("utf-8", "replace").decode())
        if dest_prefix_len + 1 + _win_len(rel) > (MAX_DIR_PATH if is_dir else MAX_PATH):
            add("path_too_long")
        key = rel.upper()  # NTFS compares by upper-case table
        if seen.setdefault(key, rel) != rel:
            add("case_collision", f"{seen[key]} | {rel}")
    return out


def _is_link(st: os.stat_result) -> bool:
    # Junctions, WSL (LX) symlinks and any other Windows reparse point are refused, not guessed at.
    return stat.S_ISLNK(st.st_mode) or getattr(st, "st_reparse_tag", 0) != 0


def _walk(source: Path, tracked: set[str], tracked_dirs: set[str]):
    """Never follows links. Returns (files {rel: stat}, dirs [rel], skipped [rel], special {kind: [rel]})."""
    files, dirs, skipped, special = {}, [], [], {}

    def fail(exc: OSError):
        raise ImportRefused("source_unreadable", "Part of the source can't be read.", {"error": type(exc).__name__})

    def visit(folder: Path, prefix: str):
        try:
            entries = sorted(os.scandir(folder), key=lambda e: e.name)
        except OSError as exc:
            fail(exc)
        for e in entries:
            rel = prefix + e.name
            try:
                st = os.lstat(e.path)
            except OSError as exc:
                fail(exc)
            if _is_link(st):
                special.setdefault("symlink", []).append(rel)
            elif stat.S_ISDIR(st.st_mode):
                in_git = rel == ".git" or rel.startswith(".git/")
                # A folder with pyvenv.cfg is a Python virtual environment, whatever it's called.
                regenerable = e.name in SKIP_ALWAYS or os.path.isfile(os.path.join(e.path, "pyvenv.cfg"))
                if regenerable and not in_git and rel not in tracked_dirs and rel not in tracked:
                    skipped.append(rel)
                    continue
                dirs.append(rel)
                visit(Path(e.path), rel + "/")
            elif stat.S_ISREG(st.st_mode):
                files[rel] = st
            else:
                special.setdefault("special_file", []).append(rel)

    visit(source, "")
    return files, dirs, skipped, special


def _fingerprint(files: dict, dirs: list[str], skipped: list[str], special: dict) -> tuple:
    return (sorted((r, s.st_size, s.st_mtime_ns) for r, s in files.items()), sorted(dirs), sorted(skipped),
            sorted((k, tuple(v)) for k, v in special.items()))


def _layout_problems(source: Path) -> dict[str, list[str]]:
    """Git layouts that point outside the folder, or a repo that is busy."""
    out: dict[str, list[str]] = {}
    dot = source / ".git"
    if dot.is_file():
        out["git_link_file"] = [".git"]
    if not dot.is_dir():
        return out
    for rel, kind in (("objects/info/alternates", "git_alternates"), ("commondir", "git_linked_worktree"),
                      ("worktrees", "git_linked_worktree"), ("modules", "git_submodules"),
                      ("config.worktree", "git_config_external")):
        if (dot / rel).exists():
            out.setdefault(kind, []).append(f".git/{rel}")
    locks = [p.relative_to(source).as_posix() for p in dot.rglob("*.lock")]
    if locks:
        out["git_busy"] = locks
    cfg = dot / "config"
    if cfg.is_file() and re.search(r"(?im)^\s*\[\s*include|^\s*worktree\s*=", cfg.read_text("utf-8", "replace")):
        out["git_config_external"] = [".git/config"]
    return out


def preflight(source: str | Path, dest: str | Path, *, runner=subprocess.run, git: str | None = "auto",
              in_wsl: bool | None = None, examples: int = 20) -> dict:
    """Read-only. `status` is "ok" or "blocked"; every blocking path class is listed."""
    if os.name == "nt" and is_wsl_unc(str(source)) and not Path(source).is_dir():
        wake_wsl_source(source, runner)
    src, dst = validate_paths(source, dest, in_wsl)
    git = shutil.which("git") if git == "auto" else git
    problems = _layout_problems(src)
    warnings: list[str] = []
    tracked: set[str] = set()
    tracked_dirs: set[str] = set()
    has_git = (src / ".git").is_dir()
    if has_git and git and not problems:
        if _filter_drivers(src, runner, git):
            problems["git_filters"] = _filter_drivers(src, runner, git)
        else:
            tracked, tracked_dirs = _tracked_paths(src, runner, git)
    elif has_git and not git:
        warnings.append("git_not_found: Git history is copied but can't be validated")
    # Without Git's index we can't tell whether a cache-named folder is tracked, so the fixed rules apply.
    files, dirs, skipped, special = _walk(src, tracked, tracked_dirs)
    problems.update(special)
    if has_git and git and not problems.keys() - special.keys():
        worktree = sorted(f for f in {*files, *tracked} if not f.startswith(".git/"))
        filtered = _filtered_paths(src, worktree, runner, git)
        if filtered:
            problems["git_filters"] = filtered
    nested = [f for f in files if f.endswith("/.git")]
    if nested:
        problems["git_link_file"] = nested
    if has_git and not git:
        unsure = _unverifiable_skips(src, skipped)
        if unsure:
            problems["git_needed_to_check_skipped"] = unsure
    # Tracked names are checked too: a deleted file, or one hidden by a case-insensitive disk, still matters.
    rels = {d: True for d in dirs} | {d: True for d in tracked_dirs} | {f: False for f in [*files, *tracked]}
    prefix = max(_win_len(str(dst)), _win_len(str(dst.parent)) + 1 + STAGING_LEN)
    problems.update(name_problems(sorted(rels.items()), prefix))
    if MARKER in files:
        problems["reserved_by_importer"] = [MARKER]
    missing = sorted(f for f in tracked if f not in files)
    if missing:
        warnings.append(f"{len(missing)} tracked file(s) are deleted or absent in the working tree")
    total = sum(s.st_size for s in files.values())
    if shutil.disk_usage(dst.parent).free < total + 64 * CHUNK:
        problems["not_enough_space"] = [str(total)]
    executables = sum(1 for r, s in files.items() if not r.startswith(".git/") and s.st_mode & 0o111)
    if executables:
        warnings.append(f"{executables} file(s) have executable bits, which NTFS does not keep")
    return {
        "status": "blocked" if problems else "ok",
        "source": str(src), "destination": str(dst),
        "files": len(files), "bytes": total, "git_repo": has_git, "git_available": bool(git),
        "skipped_dirs": skipped,
        "problems": {k: {"count": len(v), "examples": v[:examples]} for k, v in problems.items()},
        "warnings": warnings,
    }


# ---------------------------------------------------------------- copy

def _hash(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(CHUNK):
            h.update(block)
    return h.hexdigest()


def _copy_file(src: Path, dst: Path) -> str:
    """Copy and return the SHA-256 of the bytes read from the source."""
    h = hashlib.sha256()
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(src, flags), "rb") as r, open(dst, "xb") as w:
        while block := r.read(CHUNK):
            h.update(block)
            w.write(block)
        w.flush()
        os.fsync(w.fileno())
    return h.hexdigest()


def _make_writable_and_retry(func, path, _exc):
    os.chmod(path, stat.S_IWRITE | stat.S_IREAD | stat.S_IEXEC)  # Git objects are read-only on Windows
    func(path)


def _remove_staging(staging: Path, token: str) -> bool:
    """Delete only a folder that carries our own marker."""
    try:
        if staging.is_symlink() or (staging / MARKER).read_text("utf-8") != token:
            return False
        shutil.rmtree(staging, onexc=_make_writable_and_retry)
        return True
    except OSError:
        return False


def run_import(source: str | Path, dest: str | Path, *, runner=subprocess.run, git: str | None = "auto",
               in_wsl: bool | None = None, require_git: bool = False, progress=None) -> dict:
    """Copy `source` to the not-yet-existing `dest`. `progress(done, total, relpath)` is optional.

    Raises ImportRefused; on any failure the destination is not created. Safe to simply run again.
    """
    git = shutil.which("git") if git == "auto" else git
    try:
        report = preflight(source, dest, runner=runner, git=git, in_wsl=in_wsl)
        if report["status"] != "ok":
            raise ImportRefused("preflight_blocked", "Some items can't be copied to Windows unchanged.", report)
        if require_git and report["git_repo"] and not git:
            raise ImportRefused("git_required", "Install Git, then try again.")
        src, dst = Path(report["source"]), Path(report["destination"])
        return _copy_and_publish(src, dst, report, runner, git, progress)
    except ImportRefused:
        raise
    except subprocess.TimeoutExpired:
        raise ImportRefused("git_timeout", "Git took too long to answer. Nothing was imported.")
    except OSError as exc:
        raise ImportRefused("io_error", "A file couldn't be read or written. Nothing was imported.",
                            {"error": type(exc).__name__, "errno": exc.errno})


def _publish(tree: Path, dst: Path, attempts: int = 6) -> None:
    for attempt in range(attempts):
        # POSIX rename would replace an empty folder, so check right before (Windows refuses by itself).
        if os.path.lexists(dst):
            raise ImportRefused("destination_exists", "The destination appeared during the import.")
        try:
            os.rename(tree, dst)
            return
        except PermissionError:  # antivirus often holds just-written files for a moment on Windows
            if attempt == attempts - 1:
                raise
            time.sleep(0.5 * (attempt + 1))


def _copy_and_publish(src, dst, report, runner, git, progress) -> dict:
    use_git = bool(git) and report["git_repo"]
    tracked, tracked_dirs = _tracked_paths(src, runner, git) if use_git else (set(), set())
    before_walk = _walk(src, tracked, tracked_dirs)
    before_git = git_snapshot(src, runner, git) if use_git else None
    files, dirs, skipped, special = before_walk
    if special:  # appeared since preflight
        raise ImportRefused("source_changed", "The source changed. Close your assistants and try again.")

    token = uuid.uuid4().hex
    staging = dst.parent / f"{STAGING_PREFIX}{token[:8]}"  # short; preflight counts its length
    staging.mkdir()
    published = False
    try:
        (staging / MARKER).write_text(token, "utf-8")
        tree = staging / "t"
        tree.mkdir()
        for rel in dirs:  # parents come before children
            (tree / rel).mkdir()
        digests = {}
        for i, (rel, st) in enumerate(files.items(), 1):
            digests[rel] = _copy_file(src / rel, tree / rel)
            os.utime(tree / rel, ns=(st.st_atime_ns, st.st_mtime_ns))
            if progress:
                progress(i, len(files), rel)

        changed = "The source changed during the copy. Close your assistants and try again."
        for rel, digest in digests.items():
            if _hash(tree / rel) != digest:
                raise ImportRefused("verify_failed", "A copied file doesn't match the original.", {"path": rel})
            if not (src / rel).is_file() or _hash(src / rel) != digest:
                raise ImportRefused("source_changed", changed, {"path": rel})
        copied = _walk(tree, tracked, tracked_dirs)
        if set(copied[0]) != set(files) or copied[3]:
            raise ImportRefused("verify_failed", "The copy doesn't contain the same files as the original.")

        validated = False
        if use_git:
            for key, value in COPY_GIT_CONFIG.items():
                _git(tree, ["config", "--local", key, value], runner, git)
            after = git_snapshot(tree, runner, git)
            expected = dict(before_git, status=_status_without_skipped(before_git["status"], skipped))
            actual = dict(after, status=_status_without_skipped(after["status"], skipped))
            differs = sorted(k for k in expected if expected[k] != actual[k])
            if differs:
                raise ImportRefused("git_mismatch", "Git in the copy doesn't agree with the original.",
                                    {"differs": differs})
            validated = True

        if _fingerprint(*_walk(src, tracked, tracked_dirs)) != _fingerprint(*before_walk) or (
                use_git and git_snapshot(src, runner, git) != before_git):
            raise ImportRefused("source_changed", changed)

        _publish(tree, dst)
        published = True
    finally:
        removed = _remove_staging(staging, token)
        if not removed and not published:
            # Surfaced on the in-flight exception so the UI can tell the user where the partial copy is.
            import sys
            exc = sys.exc_info()[1]
            if isinstance(exc, ImportRefused):
                exc.details["leftover_staging"] = str(staging)

    result = {
        "status": "ok", "destination": str(dst), "files": len(files), "bytes": report["bytes"],
        "skipped_dirs": skipped, "warnings": report["warnings"], "byte_verified": True,
        "git_repo": report["git_repo"], "git_validated": validated,
        "assistants_rewired": False,
    }
    if not removed:
        result["warnings"] = result["warnings"] + [f"Temporary folder left behind: {staging}"]
    return result


def manifest_json(result: dict) -> str:
    return json.dumps(result, indent=2, ensure_ascii=True)
