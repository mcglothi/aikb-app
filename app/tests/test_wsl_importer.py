"""Synthetic repos only. WSL is mocked. Nothing outside a temp folder is written."""
import hashlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from aikb_app.wsl_importer import __main__ as cli, core  # noqa: E402

GIT = shutil.which("git")


def snapshot(root: Path) -> dict:
    out = {}
    for p in sorted([root, *root.rglob("*")]):
        st = os.lstat(p)
        if p.is_symlink():
            body = os.readlink(p)
        elif p.is_file():
            body = hashlib.sha256(p.read_bytes()).hexdigest()
        else:
            body = None
        out[p.relative_to(root).as_posix()] = (st.st_mode, st.st_mtime_ns, st.st_ino, body)
    return out


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        (self.tmp / "gitconfig").write_text("")
        env = mock.patch.dict(os.environ, {
            "HOME": str(self.tmp), "GIT_CONFIG_GLOBAL": str(self.tmp / "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        self.addCleanup(env.stop)
        self.src = self.tmp / "src"
        self.out = self.tmp / "out"
        self.src.mkdir()
        self.out.mkdir()
        self.dst = self.out / "AIKB"
        self.write("_index.md", "index\n")

    def write(self, rel, text="x\n", root=None):
        p = (root or self.src) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text.encode() if isinstance(text, str) else text)
        return p

    def git(self, *args, repo=None):
        env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@example.invalid",
                   GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@example.invalid")
        return subprocess.run([GIT, "-C", str(repo or self.src), *args], check=True, capture_output=True,
                              env=env).stdout.decode()

    def init(self):
        self.git("init", "-q", "-b", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "one")

    def refused(self, code, fn, *a, **kw):
        with self.assertRaises(core.ImportRefused) as cm:
            fn(*a, **kw)
        self.assertEqual(cm.exception.code, code, cm.exception.details)
        return cm.exception

    def blocked(self, kind, **kw):
        rep = core.preflight(self.src, self.dst, in_wsl=False, **kw)
        self.assertEqual(rep["status"], "blocked", rep)
        self.assertIn(kind, rep["problems"])
        self.refused("preflight_blocked", core.run_import, self.src, self.dst, in_wsl=False, **kw)
        self.assertNothingCreated()

    @contextmanager
    def listed_as(self, rel, stand_in):
        """Make the walk report the real file `stand_in` as `rel`.

        NTFS can't hold some names that a WSL source can, so this is how those are tried on Windows.
        KeyError means the walk never reached the stand-in.
        """
        real = core._walk
        def walk(*a):
            files, dirs, skipped, special = real(*a)
            files[rel] = files.pop(stand_in)
            return files, dirs, skipped, special
        self.write(stand_in)
        with mock.patch.object(core, "_walk", walk):
            yield
        (self.src / stand_in).unlink()

    def assertNothingCreated(self):
        self.assertEqual(list(self.out.iterdir()), [])

    def run_ok(self, **kw):
        return core.run_import(self.src, self.dst, in_wsl=False, **kw)


@unittest.skipUnless(GIT, "git needed")
class RealisticImport(Base):
    def setUp(self):
        super().setUp()
        self.write("notes/a.md", "one\n")
        self.write("run.sh", "#!/bin/sh\n").chmod(0o755)
        self.write("crlf.md", b"a\r\nb\r\n")
        self.write(".gitignore", ".venv/\nnode_modules/\nprivate/\n")
        self.init()
        self.git("branch", "side")
        self.write("notes/a.md", "stashed\n")
        self.git("stash", "-q")
        self.write("notes/a.md", "uncommitted\n")
        self.write("staged.md", "s\n")
        self.git("add", "staged.md")
        self.write("untracked note.md", "u\n")
        self.write("private/ignored.md", "kept\n")
        self.write(".venv/pyvenv.cfg", "home=/usr\n")
        self.write(".venv/lib/x.py")
        (self.src / ".venv/lib64").symlink_to("lib")
        self.write("web/node_modules/m/index.js")

    def test_full_import_keeps_everything_and_never_writes_source(self):
        os.utime(self.src / "_index.md")  # stale index stat: a plain `git status` would rewrite .git/index
        before = snapshot(self.src)
        seen = []
        res = self.run_ok(progress=lambda i, n, rel: seen.append((i, n)))
        self.assertEqual(snapshot(self.src), before)
        self.assertEqual(res["status"], "ok")
        self.assertTrue(res["byte_verified"] and res["git_validated"])
        self.assertFalse(res["assistants_rewired"])
        self.assertEqual(sorted(res["skipped_dirs"]), [".venv", "web/node_modules"])
        self.assertEqual(seen[-1], (res["files"], res["files"]))
        for rel in ("notes/a.md", "untracked note.md", "private/ignored.md", "crlf.md", "staged.md", ".git/HEAD"):
            self.assertEqual((self.dst / rel).read_bytes(), (self.src / rel).read_bytes(), rel)
        self.assertFalse((self.dst / ".venv").exists())
        self.assertIn("side", self.git("branch", repo=self.dst))
        self.assertEqual(len(self.git("stash", "list", repo=self.dst).splitlines()), 1)
        self.assertEqual(self.git("config", "core.autocrlf", repo=self.dst).strip(), "false")
        self.assertEqual(self.git("config", "core.filemode", repo=self.dst).strip(), "false")
        self.assertEqual(self.git("config", "core.ignorecase", repo=self.dst).strip(), "true")
        self.assertEqual(self.git("config", "core.symlinks", repo=self.dst).strip(), "false")
        self.assertEqual(sorted(p.name for p in self.out.iterdir()), ["AIKB"])

    def test_tracked_cache_folder_is_copied(self):
        self.write("vendor/node_modules/keep.js")
        self.git("add", "-f", "vendor/node_modules/keep.js")
        res = self.run_ok()
        self.assertTrue((self.dst / "vendor/node_modules/keep.js").is_file())
        self.assertNotIn("vendor/node_modules", res["skipped_dirs"])

    def test_unignored_skipped_cache_still_validates(self):
        self.write("tools/__pycache__/m.pyc")
        self.assertTrue(self.run_ok()["git_validated"])

    def test_no_git_is_reported_not_validated(self):
        res = self.run_ok(git=None)
        self.assertFalse(res["git_validated"])
        self.assertTrue(any("git_not_found" in w for w in res["warnings"]))
        self.assertTrue((self.dst / ".git/HEAD").is_file())

    def test_no_git_refuses_to_skip_a_tracked_cache_folder(self):
        self.write("vendor/node_modules/keep.js")
        self.git("add", "-f", "vendor/node_modules/keep.js")
        self.blocked("git_needed_to_check_skipped", git=None)

    def test_tracked_but_deleted_bad_name_is_refused(self):
        # Put the name straight into the index: Windows Git won't `add` it, but a WSL repo can hold it.
        oid = self.git("hash-object", "-w", str(self.write("blob", root=self.tmp))).strip()
        self.git("-c", "core.protectNTFS=false", "update-index", "--add", "--cacheinfo", f"100644,{oid},aux.md")
        self.assertIn("aux.md", self.git("ls-files", "-z").split("\0"))
        self.assertNotIn("aux.md", os.listdir(self.src))
        self.blocked("reserved_name")

    def test_global_filter_does_not_block(self):
        self.git("config", "--global", "filter.lfs.clean", "cat")
        self.assertEqual(self.run_ok()["status"], "ok")

    def test_global_filter_in_use_is_refused_and_not_run(self):
        flag = self.tmp / "ran"
        self.write(".gitattributes", "*.md filter=lfs\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "attrs")
        self.git("config", "--global", "filter.lfs.clean", f"touch '{flag}'; cat")
        os.utime(self.src / "_index.md", (1, 1))
        self.blocked("git_filters")
        self.assertFalse(flag.exists())

    def test_require_git(self):
        self.refused("git_required", self.run_ok, git=None, require_git=True)
        self.assertNothingCreated()

    def test_git_mismatch_publishes_nothing(self):
        real = core.git_snapshot
        def fake(repo, *a):
            snap = real(repo, *a)
            if repo != self.src:
                snap["head"] = "0" * 40
            return snap
        with mock.patch.object(core, "git_snapshot", fake):
            self.refused("git_mismatch", self.run_ok)
        self.assertNothingCreated()

    def test_commit_during_copy_is_detected(self):
        def commit(i, n, rel):
            if i == n:
                self.git("commit", "-qam", "hook")
        self.refused("source_changed", self.run_ok, progress=commit)
        self.assertNothingCreated()


class Failures(Base):
    def test_interrupted_copy_recovers_on_rerun(self):
        self.write("b.md")
        before = snapshot(self.src)
        real, calls = core._copy_file, []
        def flaky(s, d):
            calls.append(s)
            if len(calls) == 2:
                raise OSError(28, "disk full")
            return real(s, d)
        with mock.patch.object(core, "_copy_file", flaky):
            self.refused("io_error", self.run_ok)
        self.assertNothingCreated()
        self.assertEqual(snapshot(self.src), before)
        self.assertEqual(self.run_ok()["status"], "ok")

    def test_keyboard_interrupt_cleans_staging(self):
        def stop(*a):
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.run_ok(progress=stop)
        self.assertNothingCreated()

    def test_corrupted_copy_is_caught(self):
        real = core._copy_file
        def corrupt(s, d):
            digest = real(s, d)
            d.write_bytes(d.read_bytes() + b"!")
            return digest
        with mock.patch.object(core, "_copy_file", corrupt):
            self.refused("verify_failed", self.run_ok)
        self.assertNothingCreated()

    def test_new_file_during_copy_is_detected(self):
        self.refused("source_changed", self.run_ok, progress=lambda *a: self.write("late.md"))
        self.assertNothingCreated()

    def test_destination_appearing_late_is_not_replaced(self):
        self.refused("destination_exists", self.run_ok, progress=lambda *a: self.dst.mkdir(exist_ok=True))
        self.assertEqual([p.name for p in self.out.iterdir()], ["AIKB"])
        self.assertEqual(list(self.dst.iterdir()), [])

    def test_foreign_folder_is_never_removed(self):
        other = self.tmp / "other"
        self.write("keep", root=other)
        self.assertFalse(core._remove_staging(other, "token"))
        self.assertTrue((other / "keep").is_file())


class Paths(Base):
    def check(self, code, src=None, dst=None, in_wsl=False):
        self.refused(code, core.validate_paths, src or self.src, dst or self.dst, in_wsl)

    def test_refusals(self):
        self.check("destination_exists", dst=self.out)
        self.check("overlapping_paths", dst=self.src / "copy")
        self.check("source_missing", src=self.tmp / "nope")
        self.check("source_not_aikb", src=self.out, dst=self.tmp / "d2")
        self.check("bad_path", dst="relative/dir")
        self.check("destination_parent_missing", dst=self.out / "a" / "b")

    def test_dangling_link_destination_counts_as_existing(self):
        self.dst.symlink_to(self.tmp / "nowhere")
        self.check("destination_exists")

    def test_cross_boundary(self):
        for p in (r"\\wsl.localhost\Ubuntu\home\u\AIKB", r"\\WSL$\Ubuntu\AIKB", "//wsl.localhost/Ubuntu/x",
                  r"\\?\UNC\wsl.localhost\Ubuntu\x"):
            self.assertTrue(core.shared_workspace_problem(p, in_wsl=False), p)
        self.assertTrue(core.shared_workspace_problem("/mnt/c/Users/u/AIKB", in_wsl=True))
        self.assertIsNone(core.shared_workspace_problem("/mnt/c/Users/u/AIKB", in_wsl=False))
        self.assertIsNone(core.shared_workspace_problem("/home/u/AIKB", in_wsl=True))
        self.refused("shared_destination", core.validate_paths, self.src, r"\\wsl$\U\AIKB"
                     if os.name == "nt" else "/mnt/c/AIKB", True)


class Preflight(Base):
    def test_symlink_outside_skipped_folder(self):
        (self.src / "link").symlink_to("_index.md")
        self.blocked("symlink")

    def test_folder_symlink_and_venv_without_cfg(self):
        self.write("venv/notes.md")
        (self.src / "venv/l").symlink_to(self.out)
        self.blocked("symlink")

    def test_venv_without_cfg_is_copied(self):
        self.write("venv/notes.md")
        self.assertEqual(self.run_ok()["skipped_dirs"], [])
        self.assertTrue((self.dst / "venv/notes.md").is_file())

    @unittest.skipUnless(hasattr(os, "mkfifo"), "posix")
    def test_fifo(self):
        os.mkfifo(self.src / "pipe")
        self.blocked("special_file")

    def test_bad_names(self):
        for name, kind in (("aux.md", "reserved_name"), ("a:b", "invalid_char"), ("end.", "trailing_dot_or_space")):
            with self.subTest(name):
                if os.name == "nt" and name != "aux.md":
                    self.skipTest("NTFS can't hold this name; test_bad_names_as_listed covers it")
                p = self.write(name)
                self.blocked(kind)
                p.unlink()

    def test_bad_names_as_listed(self):
        for name, kind in (("aux.md", "reserved_name"), ("a:b", "invalid_char"), ("end.", "trailing_dot_or_space")):
            with self.subTest(name), self.listed_as(name, "stand-in"):
                self.blocked(kind)

    @unittest.skipIf(os.name == "nt", "NTFS can't hold this name; test_bad_name_inside_dot_git_as_listed covers it")
    def test_bad_name_inside_dot_git(self):
        self.write(".git/refs/heads/a|b")
        self.blocked("invalid_char", git=None)

    def test_bad_name_inside_dot_git_as_listed(self):
        with self.listed_as(".git/refs/heads/a|b", ".git/refs/heads/ab"):
            self.blocked("invalid_char", git=None)

    def test_git_pointing_elsewhere_and_busy(self):
        self.write(".git", "gitdir: /home/u/x\n")
        self.blocked("git_link_file")
        (self.src / ".git").unlink()
        for rel, kind in ((".git/objects/info/alternates", "git_alternates"), (".git/index.lock", "git_busy")):
            with self.subTest(rel):
                p = self.write(rel)
                self.blocked(kind, git=None)
                p.unlink()

    @unittest.skipUnless(GIT, "git needed")
    def test_nested_git_link_file(self):
        self.write("sub/.git", "gitdir: /home/u/x\n")
        self.blocked("git_link_file", git=None)

    @unittest.skipUnless(GIT, "git needed")
    def test_filter_driver_is_refused_and_not_run(self):
        self.write(".gitattributes", "*.md filter=evil\n")
        self.init()
        flag = self.tmp / "ran"
        self.git("config", "filter.evil.clean", f"touch '{flag}'; cat")
        os.utime(self.src / "_index.md", (1, 1))
        self.blocked("git_filters")
        self.assertFalse(flag.exists())

    def test_any_reparse_point_is_a_link(self):
        for tag in (0xA0000003, 0xA000001D, 0x80000023):
            self.assertTrue(core._is_link(SimpleNamespace(st_mode=stat.S_IFREG, st_reparse_tag=tag)))
        self.assertFalse(core._is_link(SimpleNamespace(st_mode=stat.S_IFREG, st_reparse_tag=0)))

    def test_venv_of_any_name_is_skipped(self):
        self.write("env/pyvenv.cfg")
        (self.src / "env/lib64").symlink_to("lib")
        self.assertEqual(self.run_ok(git=None)["skipped_dirs"], ["env"])

    def test_rename_retries_then_gives_up_cleanly(self):
        real, calls = os.rename, []
        def held(a, b):
            calls.append(a)
            if len(calls) < 3:
                raise PermissionError(13, "held")
            real(a, b)
        with mock.patch.object(core.time, "sleep"):
            with mock.patch.object(core.os, "rename", side_effect=PermissionError(13, "held")):
                self.refused("io_error", self.run_ok, git=None)
            self.assertNothingCreated()
            with mock.patch.object(core.os, "rename", held):
                self.assertEqual(self.run_ok(git=None)["status"], "ok")
        self.assertEqual(len(calls), 3)

    def test_pure_name_rules(self):
        got = core.name_problems([("A/x.md", False), ("a/X.md", False), ("COM1.txt", False)], 10)
        self.assertEqual(set(got), {"case_collision", "reserved_name"})
        self.assertIn("path_too_long", core.name_problems([("n" * 250, False)], 20))
        self.assertIn("path_too_long", core.name_problems([("n" * 227, True)], 20))
        self.assertEqual(core.name_problems([("n" * 227, False)], 20), {})


def fake_runner(outputs, error=None):
    calls = []
    def run(cmd, **kw):
        calls.append((cmd, kw))
        if error:
            raise error
        key = "list" if "-l" in cmd else cmd[cmd.index("-d") + 1]
        return subprocess.CompletedProcess(cmd, 0, outputs[key], b"")
    run.calls = calls
    return run


class Wsl(unittest.TestCase):
    LIST = "Ubuntu\r\ndocker-desktop\r\nDebian\r\n\r\n"

    def test_utf16_and_utf8_listing(self):
        for raw in (self.LIST.encode("utf-16"), self.LIST.encode("utf-16-le"), self.LIST.encode()):
            run = fake_runner({"list": raw})
            self.assertEqual(core.list_distros(run), ["Ubuntu", "Debian"])
        self.assertEqual(run.calls[0][0], ["wsl.exe", "-l", "-q"])
        self.assertTrue(run.calls[0][1]["timeout"])

    def test_errors(self):
        for error, code in ((FileNotFoundError(), "wsl_missing"), (subprocess.TimeoutExpired("wsl", 1), "wsl_timeout"),
                            (PermissionError(), "wsl_failed")):
            with self.assertRaises(core.ImportRefused) as cm:
                core.list_distros(fake_runner({}, error))
            self.assertEqual(cm.exception.code, code)

    def test_find(self):
        run = fake_runner({"list": "Ubuntu\n".encode("utf-16-le"), "Ubuntu": b"/home/u\n"})
        got = core.find_candidates(run, probe=lambda p: str(p).endswith("code\\AIKB"))
        self.assertEqual(got["candidates"][0]["path"], r"\\wsl.localhost\Ubuntu\home\u\code\AIKB")
        self.assertEqual(run.calls[1][0], ["wsl.exe", "-d", "Ubuntu", "--exec", "printenv", "HOME"])

    def test_wake_selected_distribution(self):
        run = fake_runner({"Ubuntu": b""})
        for path in (r"\\wsl.localhost\Ubuntu\home\u\AIKB", r"\\wsl$\Ubuntu\home\u\AIKB",
                     r"\\?\UNC\wsl.localhost\Ubuntu\home\u\AIKB"):
            core.wake_wsl_source(path, run)
        core.wake_wsl_source(r"C:\Users\u\AIKB", run)
        self.assertEqual([call[0] for call in run.calls],
                         [["wsl.exe", "-d", "Ubuntu", "--exec", "true"]] * 3)

    def test_bad_unc_input(self):
        for distro, path in (("a\\b", "/x"), ("U", "x"), ("U", "/a/../b"), ("..", "/x")):
            with self.assertRaises(core.ImportRefused):
                core.unc_path(distro, path)


class Cli(Base):
    def call(self, *argv):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli.main(list(argv))
        return rc, json.loads(buf.getvalue())

    def test_preflight_import_and_refusal(self):
        rc, out = self.call("preflight", str(self.src), str(self.dst))
        self.assertEqual((rc, out["status"]), (0, "ok"))
        self.assertFalse(self.dst.exists())
        self.assertEqual(self.call("import", str(self.src), str(self.dst))[0], 0)
        rc, out = self.call("import", str(self.src), str(self.dst))
        self.assertEqual((rc, out["code"]), (1, "destination_exists"))


if __name__ == "__main__":
    unittest.main()
