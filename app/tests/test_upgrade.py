"""Upgrading a 1.x AIKB in its own repository, joining from a second computer, and going back."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch

from aikb_app import meld, memory_store as ms, platform_dirs as pd, record_sync, upgrade
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.legacy_guard import install as guard
from aikb_app.storage import ledger
from test_record_sync import PRIVATE, git

RUNTIME = '''"""1.x runtime."""
import argparse
import sys


def parse_args():
    p = argparse.ArgumentParser()
    p.add_argument("command")
    return p.parse_args()


def main():
    """Entry."""
    args = parse_args()
    print("ran", args.command)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''.replace("import sys\n", "import sys\nfrom pathlib import Path\n\nROOT = Path(__file__).resolve().parents[2]\n", 1)
WRITER = '''from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

if __name__ == "__main__":
    (ROOT / "written.md").write_text("x")
'''
NOTES = {"_index.md": b"# Index\n", "_state.yaml": b"pending: []\n", "personal/tea.md": b"Tea, because coffee keeps me up.\n",
         "work/windows.md": b"line\r\nline\r\n", "work/caf\xc3\xa9 notes.md".encode("latin-1").decode("utf-8"): "é\n".encode(),
         "_tools/mine.sh": b"#!/bin/sh\necho mine\n"}


class Crash(BaseException):
    pass


def crash_in_process(root, home, step_name, count, back):
    """Run in a separate process that dies at a step, without any cleanup."""
    code = f"""
import os, sys
sys.path[:0] = {[str(Path(__file__).resolve().parents[1])]!r}
from aikb_app import upgrade
left = [{count}]
def step(name):
    if name == {step_name!r}:
        left[0] -= 1
        if left[0] < 0:
            os._exit(77)
safe = lambda: {{"allowed": True}}
seen = upgrade.preview({str(root)!r}, safety=safe, back={back!r})
print(upgrade.run({str(root)!r}, seen.get("confirmation"), safety=safe, back={back!r}, step=step))
"""
    return subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "AIKB_APP_HOME": str(home)}, capture_output=True, text=True, timeout=120)


class Upgrade(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        env = patch.dict(os.environ, {"AIKB_APP_HOME": str(self.base / "app"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(ms._stores.clear)
        git(self.base, "init", "-q", "--bare", "-b", "main", "remote.git")
        self.remote = self.base / "remote.git"
        self.a = self.base / "a"
        for path, raw in {**NOTES, guard.RUNTIME: RUNTIME.encode(), guard.MP + "export_memory.py": WRITER.encode()}.items():
            (self.a / path).parent.mkdir(parents=True, exist_ok=True)
            (self.a / path).write_bytes(raw)
        git(self.a, "init", "-q", "-b", "main")
        git(self.a, "config", "core.autocrlf", "false")
        git(self.a, "add", "-A")
        if os.name != "nt":
            (self.a / "_tools/mine.sh").chmod(0o755)
        git(self.a, "commit", "-qam", "1.x")
        git(self.a, "remote", "add", "origin", str(self.remote))
        git(self.a, "push", "-q", "-u", "origin", "main")

    def clone(self, name, **config):
        git(self.base, "clone", "-q", *[f"--config={k}={v}" for k, v in {"core.autocrlf": "false", **config}.items()], str(self.remote), name)
        return self.base / name

    def look(self, root, **more):
        return upgrade.preview(root, **{"safety": PRIVATE, **more})

    def go(self, root, **more):
        seen = self.look(root, **{k: v for k, v in more.items() if k != "step"})
        self.assertIn("confirmation", seen, seen)
        return upgrade.run(root, seen["confirmation"], **{"safety": PRIVATE, **more})

    def notes(self, root):
        for path, raw in NOTES.items():
            self.assertEqual((root / path).read_bytes(), raw, path)

    def on_2(self, root):
        self.assertTrue(ms.is_format3(root))
        self.assertFalse(upgrade.pending(root))
        self.assertEqual(git(root, "status", "--porcelain"), "")
        self.assertEqual(git(root, "rev-parse", "HEAD"), git(self.remote, "rev-parse", "main"))
        self.assertIn(guard.BEGIN, (root / guard.RUNTIME).read_text(encoding="utf-8"))
        self.notes(root)
        return json.loads((root / ".aikb/workspace.json").read_text())["workspace_id"]

    def on_1(self, root):
        self.assertFalse(ms.is_format3(root))
        self.assertNotIn(guard.BEGIN, (root / guard.RUNTIME).read_text(encoding="utf-8"))
        for path in (".aikb/workspace.json", guard.GUARD_REL, "_records"):
            self.assertFalse(os.path.lexists(root / path), path)
        self.notes(root)

    def snapshot(self, root):
        return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file() and ".git" not in p.relative_to(root).parts}, git(root, "rev-parse", "HEAD")

    def test_upgrade_keeps_everything_and_works(self):
        before, tip = self.snapshot(self.a)
        seen = self.look(self.a)
        self.assertEqual(seen["status"], "ready", seen)
        self.assertEqual(self.snapshot(self.a), (before, tip))
        done = upgrade.run(self.a, seen["confirmation"], safety=PRIVATE)
        self.assertEqual(done["status"], "upgraded", done)
        self.on_2(self.a)
        after = self.snapshot(self.a)[0]
        self.assertEqual({p for p in after if after[p] != before.get(p)}, set(seen["files"]))
        self.assertEqual(git(self.a, "rev-list", "--count", "HEAD").strip(), "2")
        self.assertEqual(git(self.a, "rev-parse", "HEAD~1"), tip)
        self.assertEqual(git(self.a, "log", "-1", "--format=%s"), "Upgrade AIKB to 2.0\n")  # the guide finds it by this line
        self.assertEqual(git(self.base / "remote.git", "log", "-1", "--format=%b", "main").split()[-1], tip.strip())
        if os.name != "nt":
            self.assertTrue(os.access(self.a / "_tools/mine.sh", os.X_OK))
            self.assertEqual(os.stat(done["backup"]).st_mode & 0o777, 0o600)
        git(self.base, "clone", "-q", done["backup"], "from-backup")
        self.assertEqual(git(self.base / "from-backup", "rev-parse", "HEAD"), tip)
        ms.add(self.a, "personal", "Tea")
        self.assertEqual(record_sync.sync(self.a, safety=PRIVATE)["status"], "synced")
        self.assertEqual(self.look(self.a)["status"], "already")

    def test_an_ordinary_folder_with_a_repository_through_the_window(self):
        """Nothing had hidden the access list in a 1.x folder yet, and that used to stop every upgrade with a repository.

        This goes the window's own way in, with everything but the question to GitHub as it really is."""
        from aikb_app import sync_frontend
        other = self.clone("other")
        with patch.object(sync_frontend, "_privacy", return_value=("private", None)):
            for root, end in ((self.a, "upgraded"), (other, "joined")):
                back = Aikb2PreviewBackend(root, pd.staging_dir(), pd.state_dir())
                safety = lambda: sync_frontend.check_safety(root)
                self.assertEqual(git(root, "status", "--porcelain"), "")
                seen = back.upgrade_look()
                self.assertIn("confirmation", seen, seen)
                self.assertEqual(back.upgrade_start(seen["confirmation"])["status"], end)
                self.on_2(root)
                self.assertFalse(back.m1.grant_problem)
                self.assertEqual(back.set_assistant_access("codex", "read-write", ["work"], None)["status"], "ok")
                ms.add(root, "personal", "Tea " + end)
                self.assertEqual(record_sync.sync(root, safety=safety)["status"], "synced")
                git(root, "add", "-A")
                self.assertNotIn("grants", git(root, "ls-files"))
                self.assertEqual(git(root, "status", "--porcelain"), "")
        self.assertEqual({m["value"] for m in ms.recall(other, ["personal"])["memories"]}, {"Tea upgraded", "Tea joined"})

    def test_old_tools_after_the_upgrade(self):
        self.go(self.a)
        run = lambda *a: subprocess.run([sys.executable, "-B", *map(str, a)], capture_output=True, text=True)
        self.assertEqual(run(self.a / guard.MP / "export_memory.py").returncode, 3)
        self.assertFalse((self.a / "written.md").exists())
        self.assertEqual(run(self.a / guard.RUNTIME, "capture").returncode, 3)
        for command in ("status", "im", "claim-session"):
            self.assertIn("ran", run(self.a / guard.RUNTIME, command).stdout)

    def test_second_computer_joins(self):
        for name, change in (("clean", False), ("with-notes", True)):
            with self.subTest(name):
                self.clone(name)
        self.go(self.a)
        identity = self.on_2(self.a)
        ms.add(self.a, "personal", "Tea")
        record_sync.sync(self.a, safety=PRIVATE)
        other = self.base / "clean"
        self.assertEqual(self.look(other)["status"], "ready_to_join")
        self.assertEqual(self.go(other)["status"], "joined")
        self.assertEqual(self.on_2(other), identity)
        self.assertEqual([m["value"] for m in ms.recall(other, ["personal"])["memories"]], ["Tea"])
        other = self.base / "with-notes"  # 1.x saved here and could not push any more
        (other / "personal/new.md").write_text("new\n")
        git(other, "add", "-A")
        git(other, "commit", "-qm", "note from 1.x")
        self.assertEqual(self.go(other)["status"], "joined")
        self.assertEqual((other / "personal/new.md").read_text(), "new\n")
        self.assertEqual(record_sync.sync(other, safety=PRIVATE)["status"], "synced")
        self.assertEqual(self.on_2(other), identity)
        plain = self.clone("plain-pull")  # someone who only runs `git pull` is upgraded too
        self.assertEqual(self.look(plain)["status"], "already")
        self.assertEqual(self.on_2(plain), identity)

    def test_two_computers_at_once(self):
        b = self.clone("b")
        seen = {root: self.look(root)["confirmation"] for root in (self.a, b)}
        gate, done = threading.Barrier(2, timeout=60), {}

        def go(root):
            done[root] = upgrade.run(root, seen[root], safety=PRIVATE, step=lambda s: gate.wait() if s == "journaled" else None)
        threads = [threading.Thread(target=go, args=(root,)) for root in seen]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(sorted(d["status"] for d in done.values()), ["changed", "upgraded"], done)
        loser = next(root for root, d in done.items() if d["status"] == "changed")
        self.on_1(loser)
        self.assertEqual(self.go(loser)["status"], "joined")
        self.assertEqual(self.on_2(self.a), self.on_2(b))

    def test_a_1x_save_between_preview_and_upgrade(self):
        seen = self.look(self.a)
        (self.a / "personal/late.md").write_text("late\n")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "session stop")
        self.assertEqual(upgrade.run(self.a, seen["confirmation"], safety=PRIVATE)["status"], "changed")
        self.on_1(self.a)
        seen = self.look(self.a)
        self.assertEqual(seen["commits_to_upload"], 1)

        def late(step):  # and once more, after the upload
            if step == "uploaded":
                (self.a / "personal/later.md").write_text("later\n")
                git(self.a, "add", "-A")
                git(self.a, "commit", "-qm", "session stop")
        self.assertEqual(upgrade.run(self.a, seen["confirmation"], safety=PRIVATE, step=late)["status"], "upgraded")
        self.assertEqual(record_sync.sync(self.a, safety=PRIVATE)["status"], "synced")
        self.on_2(self.a)
        self.assertEqual((self.a / "personal/later.md").read_text(), "later\n")

    def test_behind_takes_the_new_notes_too(self):
        b = self.clone("b")
        (b / "personal/b.md").write_text("b\n")
        git(b, "add", "-A")
        git(b, "commit", "-qm", "b")
        git(b, "push", "-q")
        self.assertEqual(self.go(self.a)["status"], "upgraded")
        self.on_2(self.a)
        self.assertEqual((self.a / "personal/b.md").read_text(), "b\n")

    def test_unsaved_work_elsewhere_is_left_alone(self):
        (self.a / "personal/tea.md").write_text("half an edit")
        (self.a / "loose.md").write_text("loose")
        (self.a / "staged.md").write_text("staged")
        git(self.a, "add", "staged.md")
        seen = self.look(self.a)
        self.assertEqual((seen["status"], seen["unsaved_elsewhere"]), ("ready", 3))
        self.assertEqual(self.go(self.a)["status"], "upgraded")
        self.assertEqual((self.a / "personal/tea.md").read_text(), "half an edit")
        self.assertEqual(sorted(git(self.a, "status", "--porcelain").splitlines()), [" M personal/tea.md", "?? loose.md", "A  staged.md"])
        self.assertNotIn("staged.md", git(self.remote, "ls-tree", "-r", "--name-only", "main"))

    def refused(self, status, root=None, **more):
        root = root or self.a
        before, remote = self.snapshot(root), git(self.remote, "rev-parse", "main")
        found = self.look(root, **more)
        self.assertEqual(found["status"], status, found)
        self.assertNotIn("confirmation", found)
        self.assertNotIn("Git could not complete the sync", found["message"])
        self.assertEqual(upgrade.run(root, "x", **{"safety": PRIVATE, **more})["status"], status)
        self.assertEqual((self.snapshot(root), git(self.remote, "rev-parse", "main")), (before, remote))
        self.assertFalse(upgrade.pending(root))

    def test_refusals_change_nothing(self):
        self.refused("not_private", safety=lambda: {"allowed": False})
        cases = {
            "finish_files": lambda r: (r / guard.RUNTIME).write_text("edited"),
            "records_folder": lambda r: (r / "_Records").mkdir(),
            "marker_in_the_way": lambda r: ((r / ".aikb").mkdir(), (r / ".aikb/workspace.json").write_text("{}")),
            "no_branch": lambda r: git(r, "checkout", "-q", "--detach"),
            "git_busy": lambda r: (r / ".git/MERGE_HEAD").write_text(git(r, "rev-parse", "HEAD")),
            "git_locked": lambda r: (r / ".git/index.lock").touch(),
            "offline": lambda r: git(r, "remote", "set-url", "origin", str(self.base / "gone.git")),
            "ignored_records": lambda r: (r / ".git/info/exclude").write_text("_records/\n"),
            "unsupported_tools": lambda r: ((r / guard.RUNTIME).write_text("x = 1\n"), git(r, "commit", "-qam", "own")),
        }
        for status, arrange in cases.items():
            with self.subTest(status):
                root = self.clone(status)
                arrange(root)
                self.refused(status, root)
        with self.subTest("no Git"):
            shutil.copytree(self.a, self.base / "plain", ignore=shutil.ignore_patterns(".git"))
            self.assertEqual(self.look(self.base / "plain")["status"], "no_git_repo")
        with self.subTest("diverged"):
            root = self.clone("diverged")
            for at, name in ((self.a, "x.md"), (root, "y.md")):
                (at / name).write_text(name)
                git(at, "add", "-A")
                git(at, "commit", "-qm", name)
            git(self.a, "push", "-q")
            self.refused("diverged", root)

    def test_remote_refuses_the_upload(self):
        hook = self.remote / "hooks/pre-receive"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        before = self.snapshot(self.a)
        self.assertEqual(self.go(self.a)["status"], "push_refused")
        self.assertEqual(self.snapshot(self.a), before)
        self.assertFalse(upgrade.pending(self.a))
        hook.unlink()
        self.assertEqual(self.go(self.a)["status"], "upgraded")

    def test_disk_full_and_bad_backup(self):
        before = self.snapshot(self.a)
        with patch.object(upgrade.shutil, "disk_usage", return_value=type("U", (), {"free": 1})):
            self.assertEqual(self.go(self.a)["status"], "disk_full")
        with patch.object(record_sync._Repo, "run", autospec=True, side_effect=lambda repo, *a, _run=record_sync._Repo.run, **k: _run(
                repo, *(("false-command",) if a[:2] == ("bundle", "verify") else a), **k)):
            self.assertEqual(self.go(self.a)["status"], "backup_failed")
        self.assertEqual(self.snapshot(self.a), before)
        self.assertEqual(list(upgrade.backups().iterdir()), [])

    def test_lost_answer_after_upload(self):
        real = record_sync._Repo.run

        def cut(repo, *args, **more):  # the push arrives, then the network is gone
            if args[0] == "push":
                real(repo, *args, **more)
                git(repo.root, "remote", "set-url", "origin", str(self.base / "gone.git"))
                return subprocess.CompletedProcess(args, 1, b"", b"")
            return real(repo, *args, **more)
        before = self.snapshot(self.a)
        with patch.object(record_sync._Repo, "run", cut):
            self.assertEqual(self.go(self.a)["status"], "unsure")
        self.assertEqual(self.snapshot(self.a), before)
        self.assertTrue(upgrade.pending(self.a))
        self.assertEqual(self.look(self.a)["status"], "unfinished")
        self.assertEqual(upgrade.resume(self.a)["status"], "offline")
        git(self.a, "remote", "set-url", "origin", str(self.remote))
        self.assertEqual(upgrade.resume(self.a)["status"], "upgraded")
        self.on_2(self.a)

    def test_file_edited_after_upload_is_never_overwritten(self):
        def edit(step):
            if step == "uploaded":
                (self.a / guard.RUNTIME).write_text("mine")
        done = self.go(self.a, step=edit)
        self.assertEqual((done["status"], done["why"], done["files"]), ("unfinished", "finish_notes", [guard.RUNTIME]))
        self.assertEqual((self.a / guard.RUNTIME).read_text(), "mine")
        git(self.a, "checkout", "-q", "--", guard.RUNTIME)
        self.assertEqual(upgrade.resume(self.a)["status"], "upgraded")
        self.on_2(self.a)

    def crash_everywhere(self, back):
        """Die at every step, in a process of its own; then one resume, or a new try, must finish the job."""
        names, seen = [], self.base / "seen"
        if back:
            self.go(self.a)
        shutil.copytree(self.a, seen / "a", symlinks=True)
        shutil.copytree(self.remote, seen / "remote.git")
        git(seen / "a", "remote", "set-url", "origin", str(seen / "remote.git"))
        with patch.dict(os.environ, {"AIKB_APP_HOME": str(seen / "home")}):
            self.go(seen / "a", back=back, step=names.append)
        self.assertGreater(len(names), 10)
        ms._stores.clear()

        def one(i):
            place = self.base / f"crash-{i}"
            shutil.copytree(self.a, place / "a", symlinks=True)
            shutil.copytree(self.remote, place / "remote.git")
            git(place / "a", "remote", "set-url", "origin", str(place / "remote.git"))
            died = crash_in_process(place / "a", place / "home", names[i], names[:i].count(names[i]), back)
            if died.returncode != 77:
                return f"{i} {names[i]}: did not die there: {died.stdout} {died.stderr[-400:]}"
            code = (f"import sys; sys.path[:0] = {[str(Path(__file__).resolve().parents[1])]!r}\nfrom aikb_app import upgrade\nr = {str(place / 'a')!r}\n"
                    "safe = lambda: {'allowed': True}\nd = upgrade.resume(r)\n"
                    f"if d['status'] in ('not_upgraded', 'already'):\n    d = upgrade.run(r, upgrade.preview(r, safety=safe, back={back}).get('confirmation'), safety=safe, back={back})\nprint(d['status'], d['message'])")
            done = subprocess.run([sys.executable, "-B", "-c", code], env={**os.environ, "AIKB_APP_HOME": str(place / "home")}, capture_output=True, text=True, timeout=120)
            if not done.stdout.startswith("went_back" if back else "upgraded"):
                return f"{i} {names[i]}: {done.stdout} {done.stderr[-600:]}"
            tips = git(place / "a", "rev-parse", "HEAD"), git(place / "remote.git", "rev-parse", "main")
            if tips[0] != tips[1] or git(place / "a", "status", "--porcelain") or git(place / "a", "rev-list", "--count", "HEAD").strip() != ("3" if back else "2"):
                return f"{i} {names[i]}: {tips} {git(place / 'a', 'status', '--porcelain')}"
            try:
                (self.on_1 if back else self.notes)(place / "a")
            except AssertionError as exc:
                return f"{i} {names[i]}: {exc}"
            left = [p.name for p in (place / "a/.git").iterdir() if p.name.startswith("aikb-") and p.name != upgrade.LOCK]
            return f"{i} {names[i]}: left {left}" if left else None
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual([found for found in pool.map(one, range(len(names))) if found], [])

    def test_crash_at_every_step(self):
        self.crash_everywhere(back=False)

    def test_crash_at_every_step_going_back(self):
        self.crash_everywhere(back=True)

    @unittest.skipIf(os.name == "nt", "links need a permission on Windows")
    def test_a_linked_folder_is_left_alone(self):
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base)
        away = base / "away"
        away.mkdir()
        (away / "mine.txt").write_text("mine")
        folder = base / "linked"
        folder.mkdir()
        (folder / ledger.DIR).symlink_to(away, target_is_directory=True)
        upgrade._clear_records(folder, None)
        self.assertEqual((away / "mine.txt").read_text(), "mine")

    def test_progress_survives_going_back_and_upgrading_again(self):
        ignore = self.a / ".gitignore"
        ignore.write_text("_runtime/events/*.ndjson\n", encoding="utf-8")
        git(self.a, "add", ".gitignore")
        git(self.a, "commit", "-qm", "1.x event ignore")
        git(self.a, "push", "-q")
        self.assertEqual(self.go(self.a)["status"], "upgraded")
        back = Aikb2PreviewBackend(self.a, pd.staging_dir(), pd.state_dir())
        self.assertEqual(back.set_assistant_access("codex", "read-write", ["work"], None)["status"], "ok")
        session = meld.Session(back.m1, "codex")
        def report(summary):
            return session.call("aikb_progress", dict(scope="work", summary=summary, state="working"))
        self.assertFalse(report("This one syncs")[1])
        self.assertEqual(record_sync.sync(self.a, safety=PRIVATE)["status"], "synced")
        self.assertFalse(report("Still local")[1])
        rel, = git(self.a, "ls-files", meld.FOLDER).splitlines()
        saved = (self.a / rel).read_bytes()
        self.assertEqual(self.go(self.a, back=True)["status"], "went_back")
        self.on_1(self.a)
        self.assertTrue(report("While on 1.x")[1])
        self.assertEqual((self.a / rel).read_bytes(), saved)
        self.assertEqual(self.go(self.a)["status"], "upgraded")
        self.assertEqual((self.a / rel).read_bytes(), saved)
        self.assertEqual({row["summary"] for row in back.meld_overview()["entries"]}, {"This one syncs", "Still local"})

    def test_going_back(self):
        (self.a / ".gitattributes").write_text("*.png binary\n")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "attributes")
        before = self.snapshot(self.a)[0]
        self.go(self.a)
        b = self.clone("b")
        ms.add(self.a, "personal", "Tea\nin the morning")
        record_sync.sync(self.a, safety=PRIVATE)
        (self.a / "personal/after.md").write_bytes(b"written on 2.0\n")
        (self.a / guard.RUNTIME).write_bytes((self.a / guard.RUNTIME).read_bytes() + b"# mine\n")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "later work")
        done = self.go(self.a, back=True)
        self.assertEqual(done["status"], "went_back", done)
        self.on_1(self.a)
        self.assertEqual(self.snapshot(self.a)[0], {**before, "personal/after.md": b"written on 2.0\n", guard.RUNTIME: before[guard.RUNTIME] + b"# mine\n"})
        self.assertIn("Tea\n  in the morning", Path(done["export"]).read_text(encoding="utf-8"))
        self.assertEqual(record_sync.sync(b, safety=PRIVATE)["status"], "remote_not_ready")
        self.assertEqual(self.look(b, back=True)["status"], "ready_to_follow_back")
        self.assertEqual(self.go(b, back=True)["status"], "went_back")
        self.on_1(b)
        self.assertEqual(self.go(self.a)["status"], "upgraded")  # and forward again
        self.on_2(self.a)
        self.assertEqual(ms.recall(self.a, ["personal"])["memories"], [])

    def test_other_computer_follows_back_with_its_own_work(self):
        self.go(self.a)
        b, c = self.clone("b"), self.clone("c")
        for root in (b, c):
            ms.add(root, "personal", f"Only on {root.name}")
            (root / "personal/own.md").write_text(f"note of {root.name}\n")
            git(root, "add", "personal/own.md")
            git(root, "commit", "-qm", "own note")
        (self.a / "personal/own.md").write_text("note of a\n")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "a")
        self.assertEqual(self.go(self.a, back=True)["status"], "went_back")
        self.assertEqual(record_sync.sync(b, safety=PRIVATE)["status"], "remote_not_ready")
        done = self.go(b, back=True)  # its note disagrees with a's: 1.x settles that later, as it always did
        self.assertEqual(done["status"], "went_back", done)
        self.on_1(b)
        self.assertEqual((b / "personal/own.md").read_text(), "note of b\n")
        self.assertIn("Only on b", Path(done["export"]).read_text(encoding="utf-8"))
        git(self.a, "rm", "-q", "personal/own.md")
        git(self.a, "commit", "-qm", "a again")
        git(self.a, "push", "-q")
        git(c, "rm", "-q", "personal/own.md")
        git(c, "commit", "-qm", "c again")
        done = self.go(c, back=True)
        self.assertEqual(done["status"], "went_back", done)
        self.on_1(c)
        self.assertTrue(git(c, "merge-base", "--is-ancestor", git(self.remote, "rev-parse", "main").strip(), "HEAD") == "")
        self.assertIn("Only on c", Path(done["export"]).read_text(encoding="utf-8"))
        self.assertEqual(self.go(c)["status"], "upgraded")

    def test_following_back_keeps_unsaved_work_and_files_of_ones_own(self):
        self.go(self.a)
        b = self.clone("b")
        (b / "own.md").write_text("b\n")
        git(b, "add", "own.md")
        git(b, "commit", "-qm", "own")
        self.go(self.a, back=True)
        (self.a / "personal/tea.md").write_text("changed on 1.x\n")
        (self.a / "_records").mkdir()
        (self.a / "_records/notes.md").write_text("a name of my own\n")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "1.x again")
        git(self.a, "push", "-q")
        (b / "personal/tea.md").write_text("half an edit")
        found = self.look(b, back=True)
        self.assertEqual((found["status"], found["files"]), ("finish_files", ["personal/tea.md"]))
        git(b, "checkout", "-q", "--", "personal/tea.md")
        self.assertEqual(self.go(b, back=True)["status"], "went_back")
        self.assertEqual((b / "personal/tea.md").read_text(), "changed on 1.x\n")
        self.assertEqual((b / "_records/notes.md").read_text(), "a name of my own\n")
        self.assertEqual(git(b, "status", "--porcelain"), "")
        self.assertFalse(ms.is_format3(b))

    def test_joining_brings_no_name_that_2_0_needs(self):
        b = self.clone("b")
        self.go(self.a)
        blob = git(b, "rev-parse", "HEAD:personal/tea.md").strip()
        git(b, "update-index", "--add", "--cacheinfo", f"100644,{blob},.AIKB/note.md")
        git(b, "commit", "-qm", "names")
        self.assertEqual(self.look(b)["status"], "folder_case")

    def test_a_damaged_note_about_the_attempt_is_no_dead_end(self):
        for raw in ("{", '{"target": "' + "1" * 40 + '", "uploaded": true}'):
            (self.a / ".git" / upgrade.JOURNAL).write_text(raw)
            self.assertEqual(upgrade.resume(self.a)["status"], "not_upgraded")
            self.assertEqual(self.look(self.a)["status"], "ready")

    def test_a_waiting_memory_is_not_saved_meanwhile(self):
        self.go(self.a)
        (self.a / ".git" / upgrade.JOURNAL).write_text("{}")
        self.assertIn("upgraded", ms.retry_unfinished(self.a, "prepared-x")["message"])

    def test_nothing_is_saved_or_synced_while_going_back(self):
        self.go(self.a)
        ms.add(self.a, "personal", "Tea")
        tried = []

        def meanwhile(step):
            if step == "journaled":
                with self.assertRaises(ms.Unavailable) as stop:
                    ms.add(self.a, "personal", "Late")
                tried.append((str(stop.exception), record_sync.sync(self.a, safety=PRIVATE)["status"]))
        done = self.go(self.a, back=True, step=meanwhile)
        self.assertEqual((done["status"], tried), ("went_back", [("upgrading", "upgrading")]), done)
        self.on_1(self.a)

    def test_a_memory_saved_after_the_text_file_stops_it(self):
        self.go(self.a)
        done = self.go(self.a, back=True, step=lambda s: ms.add(self.a, "personal", "Late") if s == "backed_up" else None)
        self.assertEqual(done["status"], "changed", done)
        self.assertFalse(upgrade.pending(self.a))
        done = self.go(self.a, back=True)
        self.assertEqual(done["status"], "went_back", done)
        self.assertIn("Late", Path(done["export"]).read_text(encoding="utf-8"))

    def test_a_damaged_memory_does_not_leave_it_between_two_versions(self):
        self.go(self.a)
        (self.a / "_records/broken.aikb-record").write_text("damaged")
        self.assertEqual(self.go(self.a, back=True)["status"], "went_back")
        self.on_1(self.a)
        self.assertEqual([p.read_text() for p in upgrade.backups().glob("aikb-records-*/broken.aikb-record")], ["damaged"])
        self.assertEqual(self.look(self.a)["status"], "ready")

    def test_names_that_2_0_needs_are_found_on_the_remote_too(self):
        for path, status in (("_records/mine.md", "records_folder"), (".AIKB/mine.md", "folder_case"), (".aikb/grants.json", "device_grants_in_git"),
                             ("_Tools/memory-pipeline/export_memory.py", "unsupported_tools")):
            with self.subTest(path):
                place = self.base / status
                shutil.copytree(self.remote, place / "remote.git")
                git(place, "clone", "-q", "remote.git", "a")
                git(place, "clone", "-q", "remote.git", "b")
                b = place / "b"
                blob = subprocess.run(["git", "hash-object", "-w", "--stdin"], input=WRITER, cwd=b, capture_output=True, text=True, check=True).stdout.strip()
                if status == "unsupported_tools":
                    git(b, "rm", "-q", "--cached", path.lower())
                git(b, "update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
                git(b, "commit", "-qm", "names")
                git(b, "push", "-q")
                self.assertEqual(self.look(place / "a")["status"], status)

    def test_preview_tells_what_will_be_uploaded_and_what_is_in_the_way(self):
        git(self.base, "init", "-q", "--bare", "-b", "main", "empty.git")
        git(self.a, "remote", "set-url", "origin", str(self.base / "empty.git"))
        self.assertEqual(self.look(self.a)["commits_to_upload"], 1)
        git(self.a, "remote", "set-url", "origin", str(self.remote))
        b = self.clone("b")
        self.go(self.a)
        (b / "mine.md").write_text("mine")
        git(b, "add", "-A")
        git(b, "commit", "-qm", "mine")
        self.assertIn(guard.RUNTIME, self.look(b)["files"])
        (b / guard.RUNTIME).write_text("edited")
        self.assertEqual(self.look(b)["status"], "finish_files")

    def test_without_a_remote_and_back(self):
        git(self.a, "remote", "remove", "origin")
        self.go(self.a)
        ms.add(self.a, "personal", "Tea")
        done = self.go(self.a, back=True)
        self.assertEqual(done["status"], "went_back", done)
        self.on_1(self.a)
        self.assertIn("Tea", Path(done["export"]).read_text(encoding="utf-8"))

    def test_without_a_remote(self):
        git(self.a, "remote", "remove", "origin")
        self.assertEqual(self.go(self.a, safety=lambda: {"allowed": False})["status"], "upgraded")
        self.assertTrue(ms.is_format3(self.a))
        self.notes(self.a)

    def test_windows_line_endings(self):
        root = self.clone("crlf", **{"core.autocrlf": "true"})
        self.assertIn(b"\r\n", (root / guard.RUNTIME).read_bytes())
        self.assertEqual(self.go(root)["status"], "upgraded")
        self.assertEqual(git(root, "status", "--porcelain"), "")
        self.assertNotIn("\r", git(self.remote, "show", f"main:{guard.RUNTIME}"))
        ms.add(root, "personal", "Tea")
        self.assertEqual(record_sync.sync(root, safety=PRIVATE)["status"], "synced")


if __name__ == "__main__":
    unittest.main()
