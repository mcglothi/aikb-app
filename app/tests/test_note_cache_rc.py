"""Repeat searches read only what changed, and never show text that is no longer in the file."""
import os
import re
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aikb_app import legacy_markdown, note_cache
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1 import screening

_opened: list | None = None


def _count(event, args):
    if _opened is not None and event == "open" and isinstance(args[0], (str, os.PathLike)):
        _opened.append(Path(args[0]))


sys.addaudithook(_count)


class NoteCache(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.ws = self.root / "ws"
        self.note("_index.md", "# Index\n")
        self.note("_state.yaml", "version: 1\n")
        for n in range(60):
            self.note(f"projects/p{n % 6}/filler{n}.md", f"# Filler {n}\nEntry {n}.\n")
        self.note("projects/pump.md", "# Pump\nThe flamingo valve is red.\n")
        self.note("personal/trip.md", "# Trip\nThe lagoon was closed.\n")
        self.note("work/salary.md", "# Salary\nThe zebrafish bonus.\n")
        for patch in (mock.patch.object(legacy_markdown, "_notes", (None, note_cache.Reader())),
                      mock.patch.object(legacy_markdown, "_memories", note_cache.Reader())):
            patch.start()
            self.addCleanup(patch.stop)
        self.backend = Aikb2PreviewBackend(self.ws, self.root / "stage", self.root / "state")
        self.assertIn(self.backend.apply_migration(self.backend.preview_migration()["preview_id"])["status"], ("ok", "conflict"))
        self.grant("personal", "projects")
        self.files("warm up")

    def note(self, path, text, *, age=3600, keep_time=False):
        """Write a note that looks an hour old, or exactly as old as the one it replaces."""
        file = self.ws / path
        file.parent.mkdir(parents=True, exist_ok=True)
        before = file.stat() if keep_time else None
        file.write_text(text, encoding="utf-8", newline="")
        if keep_time:
            self.assertEqual(before.st_size, file.stat().st_size)
            os.utime(file, ns=(before.st_atime_ns, before.st_mtime_ns))
        elif age:
            when = file.stat().st_mtime_ns - age * 10**9
            os.utime(file, ns=(when, when))

    def grant(self, *domains):
        self.assertEqual(self.backend.set_assistant_access("codex", "read-only", list(domains))["status"], "ok")

    def matches(self, query):
        result = self.backend.assistant_retrieve("codex", query)
        self.assertEqual(result["status"], "ok", result)
        return result["matches"]

    def files(self, query):
        return [m["target_file"] for m in self.matches(query)]

    def cost(self, query):
        """Notes opened and full link checks in one search."""
        global _opened
        real, checks = legacy_markdown.safe_path, []
        with mock.patch.object(legacy_markdown, "safe_path", lambda root, path: checks.append(path) or real(root, path)):
            _opened = []
            try:
                self.matches(query)
                notes = [p for p in _opened if p.suffix == ".md" and self.ws in p.parents and "_history" not in p.parts]
            finally:
                _opened = None
        return len(notes), len(checks)

    def as_windows(self):
        """Signatures as a Windows folder listing gives them: size and modified time only."""
        patch = mock.patch.object(note_cache, "signature", lambda info: (info.st_size, info.st_mtime_ns))
        patch.start()
        self.addCleanup(patch.stop)
        self.files("warm up")

    def test_repeat_search_opens_only_the_notes_it_shows(self):
        self.files("flamingo")
        self.assertEqual(self.cost("nothing matches this")[0], 0)
        opened, checks = self.cost("flamingo")
        self.assertEqual(opened, 1)
        for n in range(200):
            self.note(f"projects/more/extra{n}.md", f"# Extra {n}\nItem {n}.\n")
        self.files("flamingo")
        # One additional folder check, independent of its 200 files.
        self.assertEqual(self.cost("flamingo"), (1, checks + 1))

    def test_only_changed_notes_are_read_again(self):
        self.note("projects/pump.md", "# Pump\nThe pelican valve is blue.\n")
        self.note("projects/new.md", "# New\nA pelican arrived.\n")
        self.assertEqual(self.cost("nothing matches this")[0], 2)
        self.assertEqual(sorted(self.files("pelican")), ["projects/new.md", "projects/pump.md"])
        self.assertEqual(self.files("flamingo"), [])

    def test_a_note_changed_moments_ago_is_not_trusted_yet(self):
        self.note("projects/pump.md", "# Pump\nThe pelican valve is red.\n", age=0)
        self.assertEqual(self.files("pelican"), ["projects/pump.md"])
        self.as_windows()
        self.note("projects/pump.md", "# Pump\nThe ostrich valve is red.\n", keep_time=True)
        self.assertEqual(self.files("ostrich"), ["projects/pump.md"])

    @unittest.skipIf(os.name == "nt", "Windows has no change time")
    def test_change_time_reveals_an_edit_that_keeps_size_and_time(self):
        self.note("projects/pump.md", "# Pump\nThe pelicans valve is red.\n", keep_time=False)
        self.files("warm up")
        self.note("projects/pump.md", "# Pump\nThe ostrichs valve is red.\n", keep_time=True)
        self.assertEqual(self.files("ostrichs"), ["projects/pump.md"])

    def test_without_a_change_time_old_or_unsafe_text_is_still_never_shown(self):
        self.as_windows()
        self.note("projects/pump.md", "# Pump\nThe penguins valve is red.\n", keep_time=True)
        self.assertEqual(self.files("flamingo"), [])
        self.assertEqual(self.files("penguins"), ["projects/pump.md"])
        self.note("projects/pump.md", "# Pump\npassword: hunter2example..\n", keep_time=True)
        self.assertEqual(screening.screen_text("password: hunter2example..").status, "blocked")
        self.assertEqual(self.files("penguins"), [])

    def test_unchanged_looking_notes_are_reread_from_time_to_time(self):
        self.as_windows()
        self.note("projects/pump.md", "# Pump\nThe penguins valve is red.\n", keep_time=True)
        self.assertEqual(self.files("penguins"), [])  # the known limit on Windows
        with mock.patch.object(note_cache, "RECHECK_SECONDS", 0), mock.patch.object(note_cache, "RECHECK_FILES", 5):
            # Once for notes, and once for each scope that may hold approved memories.
            self.assertIn(self.cost("nothing matches this")[0], range(5, 21))
        with mock.patch.object(note_cache, "RECHECK_SECONDS", 0), mock.patch.object(note_cache, "RECHECK_FILES", 1000):
            self.assertEqual(self.files("penguins"), ["projects/pump.md"])

    def test_every_note_gets_its_turn_to_be_reread(self):
        """Even when searches are so far apart that every file is due each time."""
        self.as_windows()
        self.note("projects/p5/filler59.md", "# Filler 59\npenguin..\n", keep_time=True)  # last in the walk
        clock = note_cache.time.monotonic()
        found = None
        with mock.patch.object(note_cache, "RECHECK_FILES", 10), mock.patch.object(note_cache.time, "monotonic", lambda: clock):
            for turn in range(1, 12):  # 62 notes, 10 at a time
                clock += note_cache.RECHECK_SECONDS + 1
                if not found and self.files("penguin"):
                    found = turn
                self.backend.assistant_retrieve("codex", "penguin", project="p1")  # narrower searches take no turns away
        self.assertIsNotNone(found, "never reread")
        self.assertLessEqual(found, 8)

    def test_deleted_and_moved_notes(self):
        reader = legacy_markdown._reader()
        (self.ws / "projects/pump.md").unlink()
        self.assertEqual(self.files("flamingo"), [])
        self.assertFalse([f for g in reader.groups.values() for f in g if f.name == "pump.md"])
        self.note("projects/a/pump.md", "# Pump\nThe flamingo valve is red.\n")
        self.assertEqual(self.files("flamingo"), ["projects/a/pump.md"])
        (self.ws / "projects/a").rename(self.ws / "projects/b")
        self.assertEqual(self.files("flamingo"), ["projects/b/pump.md"])
        (self.ws / "projects/b").rename(self.ws / "work/b")
        self.assertEqual(self.files("flamingo"), [])
        (self.ws / "work/b").rename(self.ws / "projects/_b")
        self.assertEqual(self.files("flamingo"), [])

    def link(self, path, target, *, folder=False):
        try:
            (self.ws / path).symlink_to(target, target_is_directory=folder)
        except OSError:
            self.skipTest("links are not allowed here")

    def test_links_are_never_followed_even_when_the_note_was_known(self):
        self.note("projects/a/pump.md", "# Pump\nThe ostrich valve.\n")
        self.assertEqual(self.files("ostrich"), ["projects/a/pump.md"])
        outside = self.root / "outside"
        (self.ws / "projects/a").rename(outside)  # same files, same times, now outside
        self.link("projects/a", outside, folder=True)
        self.assertEqual(self.files("ostrich"), [])
        listed = [str(f.relative_to(self.ws)) for f, _ in legacy_markdown._files(self.ws, "projects")]
        self.assertFalse([f for f in listed if Path(f).parts[1] == "a"], "listed through a link")
        (self.ws / "projects/a").unlink()
        self.link("projects/a", self.ws / "work", folder=True)
        self.assertEqual(self.files("zebrafish"), [])
        (self.ws / "projects/pump.md").unlink()
        self.link("projects/pump.md", outside / "pump.md")
        self.assertEqual(self.files("ostrich"), [])

    def test_a_link_put_in_place_after_the_listing_is_not_followed(self):
        listing = list(legacy_markdown._files(self.ws, "projects"))
        outside = self.root / "outside.md"
        (self.ws / "projects/pump.md").rename(outside)
        self.link("projects/pump.md", outside)
        real = legacy_markdown._files
        for known in (True, False):
            if not known:
                legacy_markdown._reader().forget((self.ws, "projects"), self.ws / "projects/pump.md")
            with mock.patch.object(legacy_markdown, "_files", lambda root, scope: iter(listing) if scope == "projects" else real(root, scope)):
                self.assertEqual(self.files("flamingo"), [])

    @unittest.skipUnless(os.name == "nt", "Windows junctions")
    def test_junction_replacing_a_folder_is_never_followed(self):
        self.note("projects/a/pump.md", "# Pump\nThe ostrich valve.\n")
        self.assertEqual(self.files("ostrich"), ["projects/a/pump.md"])
        outside = self.root / "outside"
        folder = self.ws / "projects/a"
        folder.rename(outside)
        result = subprocess.run(["cmd", "/c", "mklink", "/J", str(folder), str(outside)],
                                capture_output=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.addCleanup(folder.rmdir)
        self.assertTrue(folder.is_junction())
        self.assertFalse(legacy_markdown.safe_path(self.ws, folder / "pump.md"))
        self.assertEqual(self.files("ostrich"), [])
        self.assertNotIn(folder / "pump.md", [file for file, _ in legacy_markdown._files(self.ws, "projects")])

    def test_windows_entries_that_stand_for_another_place_are_rejected_but_onedrive_files_are_not(self):
        for tag, seen in ((0xA0000003, 0), (0xA000000C, 0), (0xA000001D, 0), (None, 0), (0x9000001A, 1), (0x9000301A, 1)):
            with self.subTest(tag=tag and hex(tag)):  # junction, symlink, WSL symlink, unknown; two OneDrive tags
                entry = mock.Mock(path=str(self.ws / "note.md"))
                entry.name = "note.md"
                entry.stat.return_value = SimpleNamespace(
                    st_mode=stat.S_IFREG, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT, st_size=1,
                    st_mtime_ns=1, st_ctime_ns=1, st_ino=1, st_dev=1, **({"st_reparse_tag": tag} if tag else {}))
                with mock.patch.object(note_cache.os, "scandir") as scandir:
                    scandir.return_value.__enter__.return_value = [entry]
                    self.assertEqual(len(list(note_cache.walk(self.ws, self.ws, lambda *_: True, lambda _: True))), seen)

    def test_project_scope_and_revocation_take_effect_with_a_warm_cache(self):
        self.assertEqual(self.files("flamingo"), ["projects/pump.md"])
        self.assertEqual(self.backend.set_assistant_access("codex", "read-only", ["projects"], ["p1"])["status"], "ok")
        self.assertEqual(self.files("flamingo"), [])
        self.assertTrue(self.files("filler"))
        self.assertEqual(self.backend.set_assistant_access("codex", "none", [])["status"], "ok")
        result = self.backend.assistant_retrieve("codex", "filler")
        self.assertEqual(result["matches"], [])

    def test_concurrent_searches_and_empty_cache_entries_are_bounded(self):
        reader = note_cache.Reader()
        found = (0, 0)

        def read(n):
            file = Path(str(n))
            self.assertEqual(reader.get(n, file, found, lambda: (0, []), due=set()), [])
            reader.due([(n, file)])

        with mock.patch.object(note_cache, "MAX_ENTRIES", 4):
            with ThreadPoolExecutor(8) as pool:
                list(pool.map(read, range(100)))
            self.assertEqual(reader.entries, 4)
            self.assertEqual(len(reader.groups), 4)
            for n in list(reader.groups):
                reader.keep_only(n, set())
            self.assertEqual(reader.groups, {})
            self.assertEqual(reader.entries, 0)
        with mock.patch.object(note_cache, "MAX_CHARACTERS", 4):
            reader.get("scope", Path("large"), found, lambda: (5, "abcde"), due=set())
            self.assertEqual(reader.groups, {})
            self.assertEqual(reader.characters, 0)
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(list(pool.map(self.files, ["flamingo"] * 12)), [["projects/pump.md"]] * 12)

    def test_access_and_screening_rules_are_applied_on_every_search(self):
        self.assertEqual(self.files("flamingo"), ["projects/pump.md"])
        with mock.patch.object(screening, "INJECTION_PATTERNS", [*screening.INJECTION_PATTERNS, ("x", re.compile("flamingo"))]):
            self.assertEqual(self.files("flamingo"), [])
        self.assertEqual(self.files("flamingo"), ["projects/pump.md"])
        self.grant("personal", "work")
        self.assertEqual(self.files("flamingo"), [])
        self.assertEqual(self.files("zebrafish"), ["work/salary.md"])
        self.grant("projects")
        self.assertEqual(self.files("zebrafish"), [])

    def test_blocked_text_is_not_kept_and_nothing_is_written(self):
        def tree():
            return sorted(str(p) for p in self.root.rglob("*"))
        self.note("projects/leak.md", "# Leak\nflamingo password: hunter2example\n")
        before = tree()
        self.files("flamingo")
        self.files("flamingo")
        self.assertEqual(tree(), before)
        self.assertIn("flamingo valve", repr(legacy_markdown._reader().groups))
        self.assertNotIn("hunter2", repr(legacy_markdown._reader().groups))

    def test_memories_arriving_from_elsewhere_are_found(self):
        def save(text):
            preview = self.backend.preview_typed(text, "personal", None, "tea")
            return self.backend.apply_preview(preview["preview_id"], {i["revision_key"]: "accept" for i in preview["items"]})
        file = self.ws / save("Likes rooibos tea")["touched_files"][0]
        self.assertEqual([m["value"] for m in self.matches("rooibos")], ["Likes rooibos tea"])
        original = file.read_text(encoding="utf-8")
        file.write_text(original.replace("rooibos", "jasmine"), encoding="utf-8", newline="")
        self.assertEqual([m["value"] for m in self.matches("jasmine")], ["Likes jasmine tea"])
        file.write_text("# Nothing here\n", encoding="utf-8", newline="")
        legacy_markdown._memories = note_cache.Reader()  # so it is first seen without any memory
        self.assertEqual(self.matches("jasmine"), [])
        file.write_text(original, encoding="utf-8", newline="")
        self.assertEqual([m["value"] for m in self.matches("rooibos")], ["Likes rooibos tea"])

    def test_warmup_loads_grants_only_when_the_file_changed(self):
        self.grant("projects")
        for i in range(80):
            self.note(f"projects/n{i}.md", "# Note\nflamingo example\n")
        legacy_markdown._notes = (None, note_cache.Reader())
        with mock.patch.object(legacy_markdown, "_grants", wraps=legacy_markdown._grants) as load:
            warm = legacy_markdown.NoteWarmup(self.backend.m1, "codex")
            warm.thread.join(20)
        self.assertLessEqual(load.call_count, 2)  # at the start and when it ends; each may start Git

    def test_search_during_warmup_rechecks_changed_deleted_and_blocked_notes(self):
        self.grant("projects")
        for name in ("a-change", "b-delete", "c-block", "d-pause"):
            self.note(f"projects/{name}.md", "# Note\nflamingo example\n")
        legacy_markdown._notes = (None, note_cache.Reader())
        reached, release = threading.Event(), threading.Event()
        real = legacy_markdown._safe_sections

        def read(root, file, blocked):
            result = real(root, file, blocked)
            if file.name == "d-pause.md" and threading.current_thread().name.startswith("aikb-note-warmup"):
                reached.set()
                if not release.wait(10):
                    raise AssertionError("warmup was never released")
            return result

        with mock.patch.object(legacy_markdown, "_safe_sections", read):
            warm = legacy_markdown.NoteWarmup(self.backend.m1, "codex")
            self.backend.m1.note_warmup = warm
            try:
                self.assertTrue(reached.wait(10))
                self.note("projects/a-change.md", "# Note\npelican example\n")
                for _ in range(100):  # Windows keeps a file while another reader still has it open
                    try:
                        (self.ws / "projects/b-delete.md").unlink()
                        break
                    except PermissionError:
                        time.sleep(0.05)
                self.assertFalse((self.ws / "projects/b-delete.md").exists())
                self.note("projects/c-block.md", "# Note\nflamingo password: hunter2example\n")
                with ThreadPoolExecutor(1) as pool:
                    result = pool.submit(self.files, "flamingo")
                    try:
                        self.assertTrue(warm.stop.wait(10))
                        self.assertFalse(result.done())
                    finally:
                        release.set()
                    self.assertEqual(set(result.result(10)), {"projects/d-pause.md", "projects/pump.md"})
                self.assertEqual(self.files("pelican"), ["projects/a-change.md"])
                self.assertFalse(warm.thread.is_alive())
            finally:
                release.set()
                warm.close()

    def test_warmup_obeys_grant_and_search_rechecks_revocation(self):
        self.grant("projects")
        legacy_markdown._notes = (None, note_cache.Reader())
        warm = legacy_markdown.NoteWarmup(self.backend.m1, "codex")
        self.backend.m1.note_warmup = warm
        try:
            warm.thread.join(10)
            self.assertFalse(warm.thread.is_alive())
            self.assertTrue(legacy_markdown._reader().groups)
            self.assertEqual({scope for _, scope in legacy_markdown._reader().groups}, {"projects"})
            self.grant("work")
            self.assertEqual(self.files("flamingo"), [])
            self.assertEqual(self.files("zebrafish"), ["work/salary.md"])
        finally:
            warm.close()

    def test_stop_cancels_queued_reads_and_bounds_close(self):
        self.grant("projects")
        legacy_markdown._notes = (None, note_cache.Reader())
        reached, release = threading.Event(), threading.Event()
        opened = []

        def read(root, file, blocked):
            opened.append(file)
            reached.set()
            release.wait(10)
            return 0, []

        with mock.patch.object(legacy_markdown, "_safe_sections", read):
            warm = legacy_markdown.NoteWarmup(self.backend.m1, "codex")
            try:
                self.assertTrue(reached.wait(5))
                started = time.monotonic()
                warm.close()
                self.assertLess(time.monotonic() - started, 1.0)
                self.assertTrue(warm.thread.is_alive())
                before = len(opened)
                self.assertLessEqual(before, 2)
            finally:
                release.set()
                warm.take_over()
            self.assertEqual(len(opened), before)

    def test_memory_warmup_stops_queued_reads(self):
        self.grant("personal")
        for n in range(12):
            self.note(f"personal/n{n:02}.md", "# Note\nExample\n")
        legacy_markdown._memories = note_cache.Reader()
        stop, reached, release = threading.Event(), threading.Event(), threading.Event()
        opened = []
        real = Path.read_text

        def read(file, *args, **kwargs):
            opened.append(file)
            reached.set()
            release.wait(10)
            return real(file, *args, **kwargs)

        with mock.patch.object(Path, "read_text", read):
            thread = threading.Thread(target=lambda: list(legacy_markdown.memory_texts(
                self.ws, "personal", searching=True, stop=stop)), daemon=True)
            thread.start()
            try:
                self.assertTrue(reached.wait(5))
                stop.set()
            finally:
                release.set()
                thread.join(10)
            self.assertFalse(thread.is_alive())
            self.assertLessEqual(len(opened), 2)

    def test_live_grants_drop_revoked_scope_and_skip_remaining_notes(self):
        self.grant("personal", "projects")
        for n in range(20):
            self.note(f"personal/n{n:02}.md", "# Note\nExample\n")
        legacy_markdown._notes = (None, note_cache.Reader())
        reached, release = threading.Event(), threading.Event()
        opened = []
        real = legacy_markdown._safe_sections

        def read(root, file, blocked):
            opened.append(file)
            if file.name == "n08.md":
                reached.set()
                release.wait(10)
            return real(root, file, blocked)

        with mock.patch.object(legacy_markdown, "_safe_sections", read):
            warm = legacy_markdown.NoteWarmup(self.backend.m1, "codex")
            try:
                self.assertTrue(reached.wait(5))
                self.grant("projects")
            finally:
                release.set()
                warm.thread.join(10)
            self.assertFalse(warm.thread.is_alive())
        self.assertFalse(any(p.name == "n19.md" for p in opened))
        self.assertEqual({scope for _, scope in legacy_markdown._reader().groups}, {"projects"})

    def test_shared_grants_read_each_note_once_without_timer_wait(self):
        self.grant("projects")
        self.assertEqual(self.backend.set_assistant_access("claude-code", "read-only", ["projects"])["status"], "ok")
        legacy_markdown._notes = (None, note_cache.Reader())
        real = legacy_markdown._safe_sections
        opened = []

        def read(root, file, blocked):
            opened.append(file)
            return real(root, file, blocked)

        with mock.patch.object(legacy_markdown, "_safe_sections", read), \
             mock.patch.object(threading.Event, "wait", autospec=True, side_effect=threading.Event.wait) as wait:
            warm = legacy_markdown.NoteWarmup(self.backend.m1)
            warm.thread.join(10)
        self.assertFalse(warm.thread.is_alive())
        self.assertEqual(len(opened), 61)
        self.assertEqual(len(set(opened)), 61)
        self.assertFalse(any(call.args[1:] == (0.005,) for call in wait.call_args_list))

    def test_unexpected_warmup_exception_isolated_from_other_files(self):
        self.grant("projects")
        legacy_markdown._notes = (None, note_cache.Reader())
        real = legacy_markdown._safe_sections

        def read(root, file, blocked):
            if file.name == "pump.md":
                raise RuntimeError("broken note")
            return real(root, file, blocked)

        with mock.patch.object(legacy_markdown, "_safe_sections", read), \
             mock.patch.object(threading, "excepthook") as hook:
            warm = legacy_markdown.NoteWarmup(self.backend.m1, "codex")
            warm.thread.join(10)
            self.assertFalse(warm.thread.is_alive())
            self.assertEqual(legacy_markdown._reader().entries, 60)
            hook.assert_not_called()
            with self.assertRaisesRegex(RuntimeError, "broken note"):
                self.files("flamingo")

    def test_grant_revoked_while_search_is_ranking(self):
        real = legacy_markdown.search

        def search(*args, **kwargs):
            matches = real(*args, **kwargs)
            self.grant("work")
            return matches

        with mock.patch.object(legacy_markdown, "search", search):
            result = self.backend.assistant_retrieve("codex", "flamingo")
        self.assertEqual(result["status"], "denied")
        self.assertEqual(result["matches"], [])

    def test_saving_never_relies_on_the_cache(self):
        with mock.patch.object(note_cache.Reader, "get", side_effect=AssertionError("cache used")):
            preview = self.backend.preview_typed("Likes green tea", "personal", None, "tea")
            result = self.backend.apply_preview(preview["preview_id"], {i["revision_key"]: "accept" for i in preview["items"]})
        self.assertEqual(result["status"], "ok")


if __name__ == "__main__":
    unittest.main()
