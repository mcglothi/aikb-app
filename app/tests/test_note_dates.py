"""The day a note last changed, as an assistant sees it."""
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from aikb_app import archive, memory_store, note_dates, record_sync, upgrade
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1.mcp_adapter import AikbM1McpAdapter
import test_record_sync
import test_upgrade
from test_record_sync import git


@unittest.skipUnless(shutil.which("git"), "needs Git")
class NoteDates(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        env = mock.patch.dict(os.environ, {"AIKB_APP_HOME": str(self.base / "app data"), "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})
        env.start()
        patience = mock.patch.object(note_dates, "PATIENCE", 20)  # a busy computer
        patience.start()
        self.addCleanup(patience.stop)
        self.addCleanup(env.stop)
        self.ws = self.base / "ws"
        self.ws.mkdir()
        self.git("init", "-q", "-b", "main")
        self.write("work/old.md", "# Kettle\nThe kettle is red.\n")
        self.commit("2026-01-05")

    def git(self, *args, cwd=None, **env):
        return subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@t.invalid", "-c", "core.autocrlf=false", *args], cwd=cwd or self.ws,
                              env={**os.environ, **env}, check=True, capture_output=True, text=True, encoding="utf-8").stdout

    def write(self, path, text, day=None):
        file = self.ws / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8", newline="\n")
        if day:
            at = datetime.fromisoformat(day + "T12:00:00").timestamp()
            os.utime(file, (at, at))

    def commit(self, day):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "x", GIT_AUTHOR_DATE=day + "T12:00:00", GIT_COMMITTER_DATE=day + "T12:00:00")

    def day(self, path, root=None):
        note = {"target_file": path, "kind": "legacy-markdown"}
        return note_dates.label(root or self.ws, [note])[0].get("changed")

    def test_each_kind_of_note(self):
        self.write("work/new.md", "# Teapot\nThe teapot is blue.\n")
        self.write("work/näme with space.md", "# Cup\n")
        self.commit("2026-02-06")
        self.write("work/loose.md", "# Spoon\n", "2026-03-07")
        self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")  # the first commit: older, nobody knows how much
        self.assertEqual(self.day("work/new.md"), " | changed 2026-02-06")
        self.assertEqual(self.day("work/näme with space.md"), " | changed 2026-02-06")
        self.assertEqual(self.day("work/loose.md"), " | file dated 2026-03-07")
        self.assertIsNone(self.day("work/gone.md"))

    def test_an_edit_shows_at_once_and_a_touch_does_not(self):
        self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")
        self.write("work/old.md", "# Kettle\nThe kettle is green.\n", "2026-04-08")
        self.assertEqual(self.day("work/old.md"), " | file dated 2026-04-08")
        self.write("work/old.md", "# Kettle\nThe kettle is red.\n", "2026-04-09")  # as it was
        self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")
        self.write("work/old.md", "# Kettle\nThe kettle is white.\n")
        self.commit("2026-04-10")
        self.assertEqual(self.day("work/old.md"), " | changed 2026-04-10")

    def test_a_fresh_copy_has_the_same_days_and_a_shortened_one_says_before(self):
        self.write("work/new.md", "# Teapot\n")
        self.commit("2026-02-06")
        for name, more, expected in (("full", (), " | changed 2026-02-06"), ("short", ("--depth", "1"), " | changed before 2026-02-06")):
            self.git("clone", "-q", *more, self.ws.as_uri(), str(self.base / name), cwd=self.base)
            self.assertEqual(self.day("work/new.md", self.base / name), expected)

    def test_a_partial_clone_is_not_completed_over_the_network(self):
        version = tuple(int(n) for n in re.findall(r"\d+", self.git("version"))[:2])
        if version < (2, 45):
            self.skipTest("this Git cannot be told to stay offline")
        self.write("work/new.md", "# Teapot\n")
        self.commit("2026-02-06")
        self.git("config", "uploadpack.allowFilter", "true")
        self.git("config", "uploadpack.allowAnySHA1InWant", "true")
        part = self.base / "part"
        self.git("clone", "-q", "--filter=tree:0", self.ws.as_uri(), str(part), cwd=self.base)
        packs = lambda: sorted(p.name for p in (part / ".git/objects").rglob("*") if p.is_file())
        before = packs()
        self.assertRegex(self.day("work/new.md", part), r"^ \| (file dated|changed) ")
        self.assertEqual(packs(), before)

    def test_a_linked_worktree(self):
        self.write("work/new.md", "# Teapot\n")
        self.commit("2026-02-06")
        self.git("worktree", "add", "-q", "--detach", str(self.base / "tree"))
        self.assertEqual(self.day("work/new.md", self.base / "tree"), " | changed 2026-02-06")

    def test_without_git_the_file_date_is_used_and_nothing_fails(self):
        plain = self.base / "plain"
        plain.mkdir()
        (plain / "a.md").write_text("x")
        today = f" | file dated {datetime.fromtimestamp((plain / 'a.md').stat().st_mtime).date()}"
        self.assertEqual(self.day("a.md", plain), today)
        with mock.patch("aikb_app.record_sync._run_command", side_effect=subprocess.TimeoutExpired("git", 1)) as asked:
            self.assertRegex(self.day("work/old.md"), r"^ \| file dated ")
            asked.assert_called()
        with mock.patch.object(note_dates, "_folder", side_effect=RuntimeError):
            self.assertIsNone(self.day("work/old.md"))

    def test_git_is_asked_once(self):
        self.day("work/old.md")
        with mock.patch.object(note_dates, "_git", side_effect=AssertionError("asked again")):
            self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")

    def test_the_folders_own_git_settings_start_no_program(self):
        ran = self.base / "ran"
        for name in ("core.fsmonitor", "filter.x.clean", "filter.x.process", "filter.x.smudge", "diff.x.textconv", "diff.external"):
            self.git("config", name, f"touch '{ran.as_posix()}'")
        self.git("config", "log.showSignature", "true")
        (self.ws / ".git/info").mkdir(exist_ok=True)
        (self.ws / ".git/info/attributes").write_text("*.md filter=x diff=x\n")
        for text in ("red", "blue"):
            self.write("work/old.md", f"# Kettle\nThe kettle is {text}.\n", "2026-04-08")
            self.assertEqual(self.day("work/old.md"), {"red": " | changed before 2026-01-05", "blue": " | file dated 2026-04-08"}[text])
        self.assertFalse(ran.exists())

    def test_what_a_merge_itself_changed_has_the_day_of_the_merge(self):
        for branch, day in (("side", "2026-01-10"), ("main", "2026-01-15")):
            self.git("checkout", "-q", *(["-b"] if branch == "side" else []), branch)
            self.write("work/old.md", f"# Kettle\nIt is {branch}.\n")
            self.write(f"work/{branch}.md", "x\n")
            self.commit(day)
        self.git("merge", "-q", "--no-commit", "-s", "ours", "side")
        self.git("checkout", "-q", "side", "--", "work/side.md")
        self.write("work/old.md", "# Kettle\nIt is both.\n")
        self.commit("2026-02-20")
        self.assertEqual([self.day(f"work/{n}.md") for n in ("old", "side", "main")],
                         [" | changed 2026-02-20", " | changed 2026-01-10", " | changed 2026-01-15"])

    def test_a_commit_shows_at_once_without_a_reflog(self):
        self.git("config", "core.logAllRefUpdates", "false")
        shutil.rmtree(self.ws / ".git/logs", ignore_errors=True)
        self.day("work/old.md")
        self.write("work/old.md", "# Kettle\nThe kettle is white.\n")
        self.commit("2026-04-10")
        self.assertEqual(self.day("work/old.md"), " | changed 2026-04-10")

    def test_a_workspace_inside_a_repository(self):
        self.write("notes/work/a.md", "x\n")
        self.commit("2026-02-06")
        self.assertEqual(self.day("work/a.md", self.ws / "notes"), " | changed 2026-02-06")

    def test_windows_line_endings(self):
        self.write("work/old.md", "# Kettle\r\nThe kettle is red.\r\n")
        self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")

    def test_a_name_in_another_unicode_form(self):
        import unicodedata
        self.write("work/caf\u00e9.md", "x\n")
        self.commit("2026-02-06")
        folder = note_dates._folder(self.ws)
        folder.refresh().wait(20)
        self.assertIn(note_dates._name(unicodedata.normalize("NFD", "work/caf\u00e9.md")), {path for path, _ in folder.dates})

    @unittest.skipIf(os.name == "nt", "Windows has no such names")
    def test_strange_names_spoil_nothing(self):
        for name in ("\x01a.md", "\x01b.md", "\nc.md", "work/plain.md"):
            self.write(name, "x\n")
        self.commit("2026-02-06")
        for name in ("\x01a.md", "\x01b.md", "\nc.md", "work/plain.md"):
            self.assertEqual(self.day(name), " | changed 2026-02-06")

    def test_a_slow_history_holds_no_search_up(self):
        real, go = note_dates._git, __import__("threading").Event()
        self.addCleanup(go.set)
        with mock.patch.object(note_dates, "_git", lambda *a: go.wait(20) and real(*a)), mock.patch.object(note_dates, "PATIENCE", 0.05):
            started = time.monotonic()
            self.assertRegex(self.day("work/old.md"), r"^ \| file dated ")
            self.assertLess(time.monotonic() - started, 5)
            reading = note_dates._folder(self.ws).reading
            go.set()
            self.assertTrue(reading.wait(20))
            self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")

    def test_a_merge_that_drops_an_edit_drops_its_day(self):
        self.git("checkout", "-q", "-b", "side")
        self.write("work/old.md", "# Kettle\nDropped.\n")
        self.commit("2026-01-20")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-ff", "-s", "ours", "-m", "x", "side", GIT_AUTHOR_DATE="2026-02-01T12:00:00", GIT_COMMITTER_DATE="2026-02-01T12:00:00")
        self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")

    def test_a_thread_that_cannot_start_is_tried_again(self):
        with mock.patch.object(note_dates.threading, "Thread", side_effect=RuntimeError("can't start new thread")):
            self.day("work/old.md")
        self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")

    # The file that keeps the days

    def capture(self, root=None):
        """What a sync does."""
        root = root or self.ws
        file = root / note_dates.FILE
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(note_dates.capture(root, "HEAD", file.read_bytes() if file.exists() else None))
        return note_dates.read(file.read_bytes())

    def test_the_days_survive_a_new_repository_and_need_no_git(self):
        self.write("work/new.md", "# Teapot\n")
        self.commit("2026-02-06")
        self.capture()
        plain = self.base / "plain"
        shutil.copytree(self.ws, plain, ignore=shutil.ignore_patterns(".git"))
        with mock.patch.object(note_dates.subprocess, "run", side_effect=OSError("no Git")):
            self.assertEqual([self.day(f"work/{n}.md", plain) for n in ("old", "new")], [" | changed before 2026-01-05", " | changed 2026-02-06"])
        # A new repository, such as one on another server, where everything looks new.
        self.git("init", "-q", "-b", "main", cwd=plain)
        self.git("add", "-A", cwd=plain)
        self.git("commit", "-q", "-m", "x", cwd=plain, GIT_AUTHOR_DATE="2026-12-01T12:00:00")
        before = (plain / note_dates.FILE).read_bytes()
        self.capture(plain)
        self.assertEqual((plain / note_dates.FILE).read_bytes(), before)
        self.assertEqual(self.day("work/new.md", plain), " | changed 2026-02-06")

    def test_an_edit_after_the_capture_has_its_own_day(self):
        self.capture()
        self.write("work/old.md", "# Kettle\nThe kettle is green.\n", "2026-04-08")
        self.assertEqual(self.day("work/old.md"), " | file dated 2026-04-08")
        self.commit("2026-04-09")
        self.assertEqual(self.day("work/old.md"), " | changed 2026-04-09")
        self.assertEqual(len(self.capture()), 1)  # the day of the old text is gone
        self.assertEqual(self.day("work/old.md"), " | changed 2026-04-09")

    def test_a_captured_day_asks_git_nothing(self):
        self.capture()
        with mock.patch.object(note_dates, "_git", side_effect=AssertionError("asked Git")):
            note_dates.warm(self.ws)
            self.assertEqual(self.day("work/old.md"), " | changed before 2026-01-05")
            self.assertIsNone(note_dates._folder(self.ws).reading)

    def test_history_is_read_only_for_a_new_text(self):
        self.capture()
        with mock.patch.object(note_dates, "_history", side_effect=AssertionError("read the history")):
            self.capture()

    def test_a_moved_note_keeps_its_day(self):
        self.capture()
        self.git("mv", "work/old.md", "work/moved.md")
        self.commit("2026-05-05")
        self.assertEqual(self.capture().keys().__len__(), 1)
        self.assertEqual(self.day("work/moved.md"), " | changed before 2026-01-05")

    def test_damaged_lines_spoil_nothing(self):
        self.capture()
        file = self.ws / note_dates.FILE
        good = file.read_bytes()
        for bad in (b"<<<<<<< HEAD\n", b"[1,2]\n", b"\xff\xfe\n", b'["a","b","2026-13-99T00:00:00Z","changed"]\n', b'["a","b","2026-01-01T00:00:00Z","x"]\n', b'["a","b","0001-01-01T00:00:00Z","changed"]\n', b'{"a":1}\n', b"[[],{},1,2]\n"):
            self.assertEqual(note_dates.read(bad + good + bad), note_dates.read(good), bad)
        self.assertEqual(note_dates.read(good[:-5]), {})
        self.assertEqual(note_dates.read(b"[" * 200_000 + b"\n" + good), note_dates.read(good))  # nested far too deep

    def test_joining_keeps_the_earlier_day_the_same_way_round(self):
        self.write("work/new.md", "# Teapot\n")
        self.commit("2026-02-06")
        old, new = ((name, self.git("rev-parse", f"HEAD:{name}").strip()) for name in ("work/old.md", "work/new.md"))
        a, b = note_dates.write({old: (10 ** 9, False), new: (3 * 10 ** 8, True)}), note_dates.write({old: (10 ** 9 + 5, True), ("work/gone.md", "3"): (4 * 10 ** 8, False)})
        for sides in ((a, b), (b, a), (a, None, b)):
            self.assertEqual(note_dates.read(note_dates.join(self.ws, "HEAD", *sides)), {old: (10 ** 9, False), new: (3 * 10 ** 8, True)})

    def test_only_notes_get_the_words(self):
        found = note_dates.label(self.ws, [{"target_file": "work/old.md", "kind": k} for k in ("legacy-markdown", "preference")])
        self.assertEqual(["changed" in m for m in found], [True, False])

    def test_what_an_assistant_reads(self):
        memory_store.create_workspace(self.ws)
        backend = Aikb2PreviewBackend(self.ws, self.base / "stage", self.base / "state")
        self.assertEqual(backend.set_assistant_access("codex", "read-only", ["work"])["status"], "ok")
        self.write("private/diary.md", "# Kettle\nThe kettle is secret.\n")
        adapter = AikbM1McpAdapter(self.ws, self.base / "stage", "codex")
        for detail in ("full", "summary", "index"):
            text, failed = adapter.aikb_search("kettle", detail=detail)
            self.assertFalse(failed)
            line = next(x for x in text.splitlines() if "work/old.md" in x)
            self.assertIn("changed before 2026-01-05", line)
            self.assertNotIn("diary", text)


def saved(root, commit="HEAD"):
    """{path: the day in the file that Git has}"""
    raw = subprocess.run(["git", "show", f"{commit}:{note_dates.FILE}"], cwd=root, capture_output=True).stdout
    return {path: f"{'before ' if before else ''}{datetime.fromtimestamp(at, timezone.utc).date()}" for (path, _), (at, before) in note_dates.read(raw).items()}


def commit(root, day, **files):
    for name, text in files.items():
        (root / f"{name}.md").write_bytes(text.encode())
        git(root, "add", f"{name}.md")
    with mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": day + "T12:00:00Z", "GIT_COMMITTER_DATE": day + "T12:00:00Z"}):
        git(root, "commit", "-qm", "x")


class SyncedDates(test_record_sync.RecordSync):
    def test_two_computers_agree_and_come_to_rest(self):
        commit(self.a, "2026-02-01", one="1\n", same="s\n")
        self.ok(self.a), self.ok(self.b)
        commit(self.a, "2026-02-02", one="1a\n", here="h\n")
        commit(self.b, "2026-02-03", two="2b\n", there="t\n")
        for root in (self.a, self.b, self.a, self.b):
            self.ok(root)
        for root in (self.a, self.b):
            self.assertEqual({k: v for k, v in saved(root).items() if k != "notes.md"},
                             {"one.md": "2026-02-02", "same.md": "2026-02-01", "here.md": "2026-02-02", "two.md": "2026-02-03", "there.md": "2026-02-03"})
            self.assertEqual((root / note_dates.FILE).read_bytes(), subprocess.run(["git", "show", f"HEAD:{note_dates.FILE}"], cwd=root, capture_output=True).stdout)
            self.assertEqual(git(root, "status", "--porcelain"), "")
        before = git(self.remote, "rev-list", "--count", "main")
        self.ok(self.a), self.ok(self.b)
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), before, "nothing new, nothing to commit")

    def test_a_note_changed_on_both_sides_keeps_both_and_its_days(self):
        self.ok(self.a), self.ok(self.b)
        commit(self.a, "2026-02-02", notes="from a\n")
        commit(self.b, "2026-02-03", notes="from b\n")
        self.ok(self.a)
        self.assertEqual(self.sync(self.b)["files"], ["notes.md"])  # the dates are never what a person has to settle
        self.ok(self.b, keep_both=True)
        self.ok(self.a)
        self.assertEqual(sorted(saved(self.a).values()), ["2026-02-02", "2026-02-03"])

    def test_a_lost_or_damaged_file_is_put_back(self):
        file = self.a / note_dates.FILE
        for spoil in (file.unlink, lambda: file.write_bytes(b"junk\n")):
            self.assertTrue(saved(self.a))
            good = file.read_bytes()
            spoil()
            self.ok(self.a)
            self.assertEqual(file.read_bytes(), good)

    def rests(self, root):
        """Three more syncs commit nothing and leave the folder clean."""
        before = git(self.remote, "rev-list", "--count", "main")
        for _ in range(3):
            self.ok(root)
            self.assertEqual(git(root, "status", "--porcelain"), "")
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), before)
        with mock.patch.object(note_dates, "place", side_effect=AssertionError("written again")):
            self.ok(root)

    def test_windows_line_endings_are_no_change(self):
        self.ok(self.a)
        git(self.base, "clone", "-q", "--config=core.autocrlf=true", str(self.remote), "w")
        w = self.base / "w"
        self.assertIn(b"\r\n", (w / note_dates.FILE).read_bytes())
        self.rests(w)
        (w / note_dates.FILE).unlink()
        self.rests(w)
        commit(w, "2026-02-05", two="2\n")
        self.ok(w)
        self.assertEqual(saved(w)["two.md"], "2026-02-05")
        self.rests(w)

    def hook(self, text):
        file = self.a / ".git/hooks/pre-commit"
        file.parent.mkdir(exist_ok=True)
        file.write_bytes(b"#!/bin/sh\n" + text.encode())
        file.chmod(0o755)

    def test_hooks_that_rewrite_or_add_the_file(self):
        self.ok(self.a)
        rewrite = f"""git cat-file -e :{note_dates.FILE} 2>/dev/null || exit 0
blob=$(git show :{note_dates.FILE} | sed 's/, /,/g' | git hash-object -w --stdin)
git update-index --cacheinfo 100644,$blob,{note_dates.FILE}
"""
        for n, text in enumerate((rewrite, f"git add {note_dates.FILE}\n")):
            self.hook(text)
            commit(self.a, f"2026-02-0{n + 1}", **{f"n{n}": f"{n}\n"})
            self.ok(self.a)
            self.assertEqual(saved(self.a)[f"n{n}.md"], f"2026-02-0{n + 1}")
            self.rests(self.a)

    def test_a_hook_that_refuses_the_dates_stops_nothing(self):
        self.ok(self.a)
        commit(self.a, "2026-02-01", one="1\n")
        self.hook(f"git diff --cached --name-only | grep -q note-dates && exit 1\nexit 0\n")
        self.ok(self.a)
        self.assertEqual(git(self.a, "status", "--porcelain"), "")

    def test_a_file_that_cannot_be_written_stops_nothing(self):
        self.ok(self.a), self.ok(self.b)
        commit(self.a, "2026-02-01", one="1\n")
        with mock.patch.object(note_dates, "place", side_effect=PermissionError(13, "Access is denied")):
            self.ok(self.a)
        self.assertNotIn("one.md", saved(self.a))
        self.ok(self.a)
        self.assertEqual(saved(self.a)["one.md"], "2026-02-01")
        self.rests(self.a)

    def test_a_crash_at_any_step_blocks_no_later_merge(self):
        self.ok(self.a), self.ok(self.b)
        self.hook(f"""git cat-file -e :{note_dates.FILE} 2>/dev/null || exit 0
blob=$(git show :{note_dates.FILE} | sed 's/, /,/g' | git hash-object -w --stdin)
git update-index --cacheinfo 100644,$blob,{note_dates.FILE}
""")
        class Crash(BaseException):
            pass
        real = {"place": note_dates.place, "commit": record_sync.commit_exactly}
        for n, (at, before) in enumerate((("place", 1), ("commit", 0), ("place", 2))):  # before the 2nd write, the commit, or never
            calls = []
            def place(*args):
                calls.append(1)
                if at == "place" and len(calls) == before + 1:
                    raise Crash
                real["place"](*args)
            def exactly(repo, entries, message):
                if at == "commit" and note_dates.FILE in entries:
                    raise Crash
                real["commit"](repo, entries, message)
            commit(self.a, f"2026-02-0{n + 1}", **{f"a{n}": f"a{n}\n"})
            with mock.patch.object(note_dates, "place", place), mock.patch.object(record_sync, "commit_exactly", exactly):
                try:
                    self.sync(self.a)
                except Crash:
                    pass
            commit(self.b, f"2026-02-1{n}", **{f"b{n}": f"b{n}\n"})
            self.ok(self.b)
            for root in (self.a, self.b, self.a):
                self.ok(root)
            self.assertEqual((saved(self.a)[f"a{n}.md"], saved(self.a)[f"b{n}.md"]), (f"2026-02-0{n + 1}", f"2026-02-1{n}"))
            self.assertEqual(git(self.a, "status", "--porcelain"), "")

    def test_nothing_left_in_the_index_or_the_file_blocks_a_merge(self):
        self.spoiled(False)

    def test_nor_with_a_hook_that_refuses_the_file(self):
        self.spoiled(True)

    def spoiled(self, refuse):
        """Every state the file and Git's index can be left in, by a person, a crash or another system."""
        self.ok(self.a), self.ok(self.b)
        file = self.a / note_dates.FILE
        def staged_other():
            file.write_bytes(file.read_bytes() + b'["x.md","' + b"1" * 40 + b'","2026-01-01T00:00:00Z","changed"]\n')
            git(self.a, "add", note_dates.FILE)
        def crashed():
            staged_other()
            git(self.a, "show", f"HEAD:{note_dates.FILE}")
            file.write_bytes(subprocess.run(["git", "-C", str(self.a), "cat-file", "blob", f"HEAD:{note_dates.FILE}"], capture_output=True, check=True).stdout)
        states = {
            "staged": staged_other, "staged, file as saved": crashed,
            "removed": lambda: git(self.a, "rm", "-q", note_dates.FILE), "removed from the index": lambda: git(self.a, "rm", "-q", "--cached", note_dates.FILE),
            "file gone": file.unlink, "windows line ends": lambda: file.write_bytes(file.read_bytes().replace(b"\n", b"\r\n")),
            "hidden from git": lambda: (git(self.a, "update-index", "--assume-unchanged", note_dates.FILE), file.write_bytes(b"x")),
            "skipped by git": lambda: git(self.a, "update-index", "--skip-worktree", note_dates.FILE),
            "nonsense": lambda: file.write_bytes(b"\0nonsense"), "empty and staged": lambda: (file.write_bytes(b""), git(self.a, "add", note_dates.FILE)),
        }
        for n, (name, spoil) in enumerate(states.items()):
            with self.subTest(name, refuse=refuse):
                key = f"{'r' if refuse else 'n'}{n}"
                commit(self.b, f"2026-02-{n + 1:02}", **{key: f"{key}\n"})
                self.ok(self.b)
                spoil()
                (self.a / "mine.md").write_text(key)  # something of the person's own, staged
                git(self.a, "add", "mine.md")
                if refuse:
                    self.hook(f"git diff --cached --name-only | grep -q {note_dates.FILE} && exit 1\nexit 0\n")
                self.ok(self.a)
                self.assertEqual(saved(self.a)[f"{key}.md"], f"2026-02-{n + 1:02}")
                self.assertEqual(git(self.a, "status", "--porcelain").strip(), "A  mine.md")
                git(self.a, "rm", "-q", "--cached", "mine.md")
                (self.a / "mine.md").unlink()
                (self.a / ".git/hooks/pre-commit").unlink(missing_ok=True)

    def test_a_file_that_is_a_program_or_has_a_filter_comes_to_rest(self):
        self.ok(self.a), self.ok(self.b)
        def program():
            git(self.a, "update-index", "--chmod=+x", note_dates.FILE)
            git(self.a, "commit", "-q", "-m", "x")
        def filtered():
            for name, how in (("clean", "sed 's/^ //'"), ("smudge", "sed 's/^/ /'")):
                git(self.a, "config", f"filter.pad.{name}", how)
            (self.a / ".git/info/attributes").write_text(f"{note_dates.FILE} filter=pad\n")
            (self.a / note_dates.FILE).unlink()
        for n, change in enumerate((program, filtered)):
            with self.subTest(change.__name__):
                change()
                self.ok(self.a)
                self.assertEqual(git(self.a, "status", "--porcelain"), "")
                commit(self.b, f"2026-03-0{n + 1}", **{f"m{n}": "x\n"})
                self.ok(self.b)
                self.ok(self.a)
                self.assertEqual(saved(self.a)[f"m{n}.md"], f"2026-03-0{n + 1}")
                self.assertEqual(git(self.a, "status", "--porcelain"), "")

    def test_git_that_does_not_answer_costs_no_day(self):
        """Neither the ones that are saved nor the ones that wait."""
        self.hook("exit 1\n")
        early = b'["notes.md", "%s", "2020-05-05T00:00:00Z", "changed"]\n' % git(self.a, "rev-parse", "HEAD:notes.md").strip().encode()
        (self.a / note_dates.FILE).write_bytes(early)
        self.ok(self.a)
        real = note_dates._git
        for silent in ("ls-tree", "log"):
            with mock.patch.object(note_dates, "_git", lambda root, *args: None if silent in args else real(root, *args)):
                self.ok(self.a)
        (self.a / ".git/hooks/pre-commit").unlink()
        self.ok(self.a)
        self.assertEqual(saved(self.a)["notes.md"], "2020-05-05")
        with mock.patch.object(note_dates, "_git", lambda root, *args: None):
            self.ok(self.a)
        self.assertEqual(saved(self.a)["notes.md"], "2020-05-05")

    def test_a_staged_file_below_its_name_is_left_alone(self):
        git(self.a, "rm", "-q", note_dates.FILE)
        git(self.a, "commit", "-q", "-m", "none")
        (self.a / note_dates.FILE).mkdir(parents=True)
        (self.a / note_dates.FILE / "mine.txt").write_text("mine")
        git(self.a, "add", ".")
        shutil.rmtree(self.a / note_dates.FILE)
        record_sync._commit_dates(record_sync._Repo(self.a))
        self.assertIn("mine.txt", git(self.a, "ls-files"))

    def test_dates_that_cannot_be_committed_yet_are_not_lost(self):
        """A restored AIKB brings days that its Git history does not have. A hook refuses the file, and the other computer has one."""
        for tracked in (True, False):
            with self.subTest(tracked=tracked):
                self.refused(tracked)

    def refused(self, tracked):
        git(self.a, "rm", "-q", note_dates.FILE)
        git(self.a, "commit", "-q", "-m", "none")
        if tracked:
            self.ok(self.a)
        self.hook(f"git diff --cached --name-only | grep -q {note_dates.FILE} && exit 1\nexit 0\n")
        blob = git(self.a, "rev-parse", "HEAD:notes.md").strip()
        early = f'["notes.md", "{blob}", "2020-05-05T00:00:00Z", "changed"]\n'.encode()
        (self.a / ".aikb").mkdir(exist_ok=True)
        (self.a / note_dates.FILE).write_bytes(early)
        self.ok(self.a)
        self.assertEqual(git(self.a, "status", "--porcelain"), "")
        self.ok(self.b)
        self.ok(self.a)  # now it gets the other's file
        (self.a / ".git/hooks/pre-commit").unlink()
        self.ok(self.a)
        self.assertEqual(saved(self.a)["notes.md"], "2020-05-05")
        self.rests(self.a)

    def test_a_link_or_folder_in_its_place_is_never_written_through(self):
        self.ok(self.a)
        file, victim = self.a / note_dates.FILE, self.base / "victim.txt"
        victim.write_text("mine")
        file.unlink()
        try:
            file.symlink_to(victim)
        except OSError:
            self.skipTest("no right to make links")
        self.assertIsNone(note_dates.on_disk(self.a))
        self.ok(self.a)
        self.assertEqual(victim.read_text(), "mine")
        self.assertFalse(file.is_symlink())
        self.assertEqual(git(self.a, "status", "--porcelain"), "")
        file.unlink()
        file.mkdir()
        self.assertEqual(note_dates._Folder(self.a).captured(), {})
        self.sync(self.a)
        self.assertTrue(file.is_dir())

    def test_a_restored_note_with_another_name_keeps_its_day(self):
        raw = note_dates.write({("work/a:b.md", "1"): (10 ** 9, False), ("work/c.md", "2"): (10 ** 9, True)})
        self.assertEqual(set(note_dates.read(note_dates.renamed(raw, {"work/a:b.md": "work/a_b.md", "work/c.md": "work/c.md"}))), {("work/a_b.md", "1"), ("work/c.md", "2")})

    @unittest.skipIf(os.name == "nt", "Windows has no such names")
    def test_a_backup_restored_on_windows(self):
        commit(self.a, "2026-02-01", **{"a:b": "1\n"})
        self.ok(self.a)
        archive.create(self.a, self.base / "b.zip")
        with mock.patch.object(archive, "_is_windows", return_value=True), mock.patch.object(archive, "_fs_path", side_effect=Path):
            done = archive.restore(self.base / "b.zip", self.base / "back")
        new = done["renamed"][0]["new"]
        self.assertEqual(note_dates.label(self.base / "back", [{"target_file": new, "kind": "legacy-markdown"}])[0]["changed"], " | changed 2026-02-01")

    def test_a_backup_brings_the_days_back(self):
        commit(self.a, "2026-02-01", one="1\n")
        self.ok(self.a)
        archive.create(self.a, self.base / "b.zip")
        self.assertTrue(archive.inspect(self.base / "b.zip")["ok"])
        archive.restore(self.base / "b.zip", self.base / "back")
        found = note_dates.label(self.base / "back", [{"target_file": "one.md", "kind": "legacy-markdown"}])
        self.assertEqual(found[0]["changed"], " | changed 2026-02-01")


class UpgradedDates(test_upgrade.Upgrade):
    def test_the_upgrade_fills_the_file_and_going_back_removes_it(self):
        commit(self.a, "2026-02-01", fresh="f\n")
        git(self.a, "push", "-q")
        root = git(self.a, "log", "--max-parents=0", "--format=%as")
        self.assertEqual(self.go(self.a)["status"], "upgraded")
        found = saved(self.a)
        self.assertEqual(found["fresh.md"], "2026-02-01")
        self.assertTrue(any(day.startswith("before ") for day in found.values()), (found, root))
        self.assertFalse([p for p in found if p.startswith(("_", "."))and "/" in p])
        self.go(self.a, back=True)
        self.assertFalse((self.a / note_dates.FILE).exists())
        self.on_1(self.a)

    def test_a_history_that_cannot_be_read_does_not_stop_the_upgrade(self):
        with mock.patch.object(note_dates, "_history", side_effect=OSError("a clone without its history")):
            seen = self.look(self.a)
            self.assertEqual(upgrade.run(self.a, seen["confirmation"], safety=test_upgrade.PRIVATE)["status"], "upgraded")
        self.assertFalse((self.a / note_dates.FILE).exists())
        self.assertEqual(record_sync._Repo(self.a).run("status", "--porcelain").stdout, b"")


for case, base in ((SyncedDates, test_record_sync.RecordSync), (UpgradedDates, test_upgrade.Upgrade)):  # only this file's own tests
    for name in dir(base):
        if name.startswith("test_") and name not in case.__dict__:
            setattr(case, name, None)
del case, base  # or they would be collected again under these names


if __name__ == "__main__":
    unittest.main()
