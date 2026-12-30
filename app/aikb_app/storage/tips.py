"""What Git has here but may not have merged: the records folder at every tip (rules 20 and 21). Read-only, no network."""
import hashlib
import os
from pathlib import Path
import subprocess

from .records import DIR


def git_program():
    """The app replaces this: the Git it found may not be on the path."""
    return "git"



class GitTrouble(Exception):
    """Git has news that cannot be read. `commit` names it, if known."""
    def __init__(self, message, commit=None):
        super().__init__(message)
        self.commit = commit


def read_shared(path):
    """The file's bytes. On Windows an ordinary open stops Git from replacing the file, and a fetch then fails."""
    if os.name != "nt":
        return path.read_bytes()
    import _winapi
    import msvcrt
    share_all = 7  # read, write, delete
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, share_all, 0, _winapi.OPEN_EXISTING, 0, 0)
    with open(msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY), "rb") as f:
        return f.read()


def _bytes(path):
    try:
        return read_shared(path)
    except (FileNotFoundError, NotADirectoryError):
        return b""


class Tips:
    def __init__(self, root):
        self.root = Path(root)

    def _place(self):
        """(top of the worktree, its Git folder, the shared Git folder), or None outside Git."""
        for top in (self.root, *self.root.parents):
            git = top / ".git"
            if git.is_file():
                git = top / _bytes(git).decode().partition("gitdir:")[2].strip()
            if git.is_dir():
                return top, git, git / (_bytes(git / "commondir").decode().strip() or ".")
        return None

    def signature(self):
        """Changes whenever a ref, HEAD or FETCH_HEAD does. Runs no program, so every recall can afford it."""
        try:
            place = self._place()
            if not place:
                return ""
            self.top, own, common = place
            self.trees = [common, *sorted((common / "worktrees").glob("*"))]
            parts = [_bytes(common / "packed-refs"), *(_bytes(g / f) for g in dict.fromkeys([*self.trees, own])
                                                       for f in ("HEAD", "FETCH_HEAD", "reftable/tables.list"))]
            for folder, _, files in sorted(os.walk(common / "refs", onerror=self._fail)):
                parts += [part for f in sorted(files) for part in (os.path.join(folder, f).encode(errors="replace"), _bytes(Path(folder, f)))]
            return hashlib.sha256(b"\0".join(b"%d:" % len(p) + p for p in parts)).hexdigest()
        except (OSError, ValueError) as exc:
            raise GitTrouble(str(exc)) from exc

    @staticmethod
    def _fail(exc):
        raise exc

    def _git(self, *args, text=None, quiet=False):
        program = git_program()
        if not program:
            raise GitTrouble("Git is not installed")
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") or k.startswith("GIT_CONFIG")}
        env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="none", GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", LC_ALL="C")
        try:
            done = subprocess.run([program, *args], cwd=self.root, env=env, input=text and text.encode(), check=True, timeout=30,
                                  capture_output=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (OSError, subprocess.SubprocessError) as exc:
            raise GitTrouble(f"git {args[0]}: {(getattr(exc, 'stderr', b'') or b'').decode(errors='replace') or exc}") from exc
        if quiet and done.stderr.strip():
            raise GitTrouble(done.stderr.decode(errors="replace"))
        return done.stdout

    def commits(self, skip=()):
        """Commits at HEAD of every worktree, FETCH_HEAD and the remote-tracking refs, without `skip`."""
        names = self._git("for-each-ref", "--format=%(objectname)", "refs/remotes", quiet=True).decode().split()  # a broken ref is only a warning
        names += [line[5:] for line in self._git("worktree", "list", "--porcelain").decode().splitlines()
                  if line.startswith("HEAD ") and line[5:].strip("0")]
        names += [line.split()[0].decode() for g in self.trees for line in _bytes(g / "FETCH_HEAD").splitlines() if line.strip()]
        names, found = sorted(set(names) - set(skip)), {}
        if names:
            lines = self._git("cat-file", "--batch-check", text="".join(n + "^{}\n" for n in names)).decode().splitlines()
            for name, line in zip(names, lines):
                if line.endswith("missing"):
                    raise GitTrouble("a fetched commit is missing", name)
                found[name] = line.split()[0] if line.split()[1] == "commit" else None  # a tag may name a file
        return found

    def head(self):
        try:
            return self._git("rev-parse", "-q", "--verify", "HEAD^{commit}").decode().strip()
        except GitTrouble:
            return None  # no commit yet; `commits` has already shown that Git works

    def files(self, commit):
        """[(path inside the records folder, is an ordinary file, object)]"""
        prefix = self.root.relative_to(self.top).as_posix()
        path = DIR if prefix == "." else f"{prefix}/{DIR}"
        rows = self._git("ls-tree", "-r", "-z", "--full-tree", commit, "--", path)
        result = []
        for row in filter(None, rows.split(b"\0")):
            (mode, _, oid), name = row.split(b"\t", 1)[0].decode().split(), os.fsdecode(row.split(b"\t", 1)[1])
            if name.startswith(path + "/"):
                result.append((name[len(path) + 1:], mode.startswith("100"), oid))
        return result

    def contents(self, oids, commit):
        """{object: bytes, or None if Git does not have it}"""
        oids = list(dict.fromkeys(oids))
        if not oids:
            return {}
        try:
            out = self._git("cat-file", "--batch", text="".join(o + "\n" for o in oids))
        except GitTrouble:  # an older Git gives up at the first object that a partial clone left out
            listed = self._git("rev-list", "--objects", "--missing=print", "--no-walk", commit).decode().splitlines()
            absent = {line[1:] for line in listed if line.startswith("?")}
            if not absent.intersection(oids):
                raise
            return {**dict.fromkeys(oids), **self.contents([o for o in oids if o not in absent], commit)}
        result, at = {}, 0
        for oid in oids:
            end = out.index(b"\n", at)
            head = out[at:end].split()
            if head[1] == b"missing":
                result[oid], at = None, end + 1
            else:
                size = int(head[2])
                result[oid], at = out[end + 1:end + 1 + size], end + size + 2
        return result
