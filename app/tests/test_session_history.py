"""The full local copy of sessions, with synthetic sessions in temporary homes."""
import json
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from aikb_app import app_settings, session_history as history

ID = "0f8fad5b-d9cb-469f-a165-70867728950e"
OLD = 10 ** 9


class Kept(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        env = patch.dict(os.environ, AIKB_APP_HOME=str(self.home / "app"), CLAUDE_CONFIG_DIR=str(self.home / "claude"), CODEX_HOME=str(self.home / "codex"))
        env.start()
        self.addCleanup(env.stop)
        self.switch(True)

    def switch(self, value):
        self.assertEqual(app_settings.SettingsOwner().set_app_setting("keep_history", value)["status"], "ok")

    def put(self, name, data, when=OLD):
        path = self.home / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        os.utime(path, (when, when))
        return path

    def claude(self, data, name=f"{ID}.jsonl", when=OLD):
        return self.put(f"claude/projects/demo/{name}", data, when)

    def codex(self, data, name="rollout-a.jsonl", folder="sessions/2026/12/24", when=OLD):
        return self.put(f"codex/{folder}/{name}", data, when)

    def run_(self, **more):
        result = history.run(**more)
        self.assertEqual((result["status"], result["problems"]), ("ok", 0), result)
        return result

    def only(self):
        rows = history.listing()
        self.assertEqual(len(rows), 1, rows)
        return rows[0]

    def text(self, key, version=-1):
        return b"".join(history.read(key, version))

    def test_nothing_is_read_or_written_while_it_is_off(self):
        self.claude(b"secret\n")
        self.switch(False)
        with patch.object(history, "sources", side_effect=AssertionError("looked")):
            self.assertEqual(history.run(), {"status": "off"})
        self.assertFalse(history.root().exists())

    def test_a_growing_session_is_kept_byte_for_byte_and_only_the_new_part_is_added(self):
        self.claude(b'{"a":1}\n{"b"')
        self.run_()
        key = self.only()["key"]
        first = {p.name: p.read_bytes() for p in (history.root() / key).glob("*.xz")}
        self.claude(b'{"a":1}\n{"b":2}\n', when=OLD + 9)
        self.assertEqual(self.run_()["added"], 4)
        self.assertEqual(self.text(key), b'{"a":1}\n{"b":2}\n')
        after = {p.name: p.read_bytes() for p in (history.root() / key).glob("*.xz")}
        self.assertEqual(len(after), 2)
        self.assertEqual({n: after[n] for n in first}, first)
        self.assertEqual(self.run_()["added"], 0)

    def test_a_session_in_use_waits_until_it_is_quiet_or_has_grown(self):
        now = time.time()
        self.claude(b"x\n", when=now - 60)
        self.assertEqual(self.run_(now=now)["added"], 0)
        self.assertEqual(self.run_(now=now + history.SOON)["added"], 2)
        self.claude(b"x\n" + b"y" * history.GREW, when=now)
        self.assertEqual(self.run_(now=now)["added"], history.GREW)

    def test_a_rewritten_or_shortened_session_keeps_what_was_there(self):
        self.claude(b"one two three\n")
        self.run_()
        self.claude(b"one TWO three four\n", when=OLD + 5)
        self.run_()
        self.claude(b"one\n", when=OLD + 9)
        self.run_()
        row = self.only()
        self.assertEqual([self.text(row["key"], n) for n in row["versions"]], [b"one two three\n", b"one TWO three four\n", b"one\n"])

    def test_what_an_app_deletes_stays(self):
        path = self.claude(b"kept\n")
        self.run_()
        path.unlink()
        self.run_()
        self.assertEqual(self.text(self.only()["key"]), b"kept\n")

    def test_codex_compressing_or_archiving_a_session_makes_no_second_one(self):
        path = self.codex(b"kept\n")
        self.run_()
        path.unlink()
        self.codex(b"kept\n", folder="archived_sessions")
        self.assertEqual(self.run_()["added"], 0)
        (self.home / "codex/archived_sessions/rollout-a.jsonl").unlink()
        self.codex(b"packed", "rollout-a.jsonl.zst")
        self.assertEqual(self.run_()["added"], 0)
        self.assertEqual(self.only()["versions"], [0])

    def test_a_session_that_codex_compressed_before_is_kept_as_it_is(self):
        self.codex(b"packed bytes", "rollout-b.jsonl.zst")
        self.run_()
        row = self.only()
        self.assertEqual(row["versions"], [])
        self.assertEqual([p.read_bytes() for p in (history.root() / row["key"]).glob("*.zst")], [b"packed bytes"])
        self.assertEqual(self.run_()["added"], 0)

    def test_parts_of_a_claude_session_are_kept_and_other_files_are_not(self):
        for name in (f"{ID}/subagents/agent-1.jsonl", f"{ID}/tool-results/out.txt", "memory/MEMORY.md", "notes.jsonl"):
            self.claude(b"x\n", name)
        self.put("claude/settings.json", b"{}")
        self.put("codex/auth.json", b"{}")
        self.codex(b"x\n", "other.jsonl")
        self.run_()
        self.assertEqual({row["name"] for row in history.listing()}, {f"demo/{ID}/subagents/agent-1.jsonl", f"demo/{ID}/tool-results/out.txt"})

    @unittest.skipIf(os.name == "nt", "needs links")
    def test_links_are_not_followed(self):
        secret = self.put("private.jsonl", b"private\n")
        folder = self.claude(b"x\n").parent
        (folder / f"{ID[:-1]}f.jsonl").symlink_to(secret)
        (folder / ID).symlink_to(self.home)
        self.run_()
        self.assertEqual(self.only()["name"], f"demo/{ID}.jsonl")

    @unittest.skipIf(os.name == "nt", "Windows keeps this folder in the person's own profile")
    def test_only_the_person_can_open_it(self):
        self.claude(b"x\n")
        self.run_()
        for path in (history.root(), *history.root().rglob("*")):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode) & 0o077, 0, path)

    def test_a_long_session_is_kept_in_pieces_and_shows_only_when_it_is_whole(self):
        data = os.urandom(5000)
        with patch.multiple(history, PIECE=1000, MIB=1000):
            self.claude(data)
            stop, write = threading.Event(), history._write

            def interrupted(path, content):
                if path.name.startswith("001-0000000002000"):
                    raise KeyboardInterrupt
                write(path, content)
            with patch.object(history, "_write", interrupted), self.assertRaises(KeyboardInterrupt):
                history.run(stop=stop)
            self.assertEqual(history.listing(), [])
            self.assertEqual(self.run_()["added"], 5000)
            key = self.only()["key"]
            self.assertEqual(self.text(key), data)
            self.assertEqual(self.only()["versions"], [0])

    def test_a_piece_the_index_does_not_know_yet_is_written_again(self):
        self.claude(b"whole\n")
        real = history._save

        def crash(key, index):
            if index["versions"]:
                raise KeyboardInterrupt
            real(key, index)
        with patch.object(history, "_save", crash), self.assertRaises(KeyboardInterrupt):
            history.run()
        self.assertEqual(history.listing(), [])
        self.run_()
        self.assertEqual(self.text(self.only()["key"]), b"whole\n")

    def test_it_stops_before_the_disk_is_full(self):
        self.claude(b"x\n")
        with patch.object(history.shutil, "disk_usage", return_value=type("U", (), dict(free=history.SPARE - 1))):
            self.assertEqual(history.run()["status"], "full")
        self.assertEqual(history.listing(), [])
        self.run_()

    def test_turning_it_off_stops_a_copy_under_way(self):
        self.claude(b"x\n")
        self.codex(b"y\n", when=OLD + 5)
        copy = history._copy

        def once(*args):
            done = copy(*args)
            self.switch(False)
            return done
        with patch.object(history, "_copy", once):
            self.assertEqual(history.run()["status"], "stopped")
        self.assertEqual(self.only()["app"], "claude-code")

    def test_two_at_once_do_not_mix(self):
        self.claude(b"x\n")
        inside = []

        def sources(*_):
            thread = threading.Thread(target=lambda: inside.append(history.filelock.LockHeld if self.held() else None))
            thread.start(); thread.join()
            return []
        with patch.object(history, "sources", sources):
            history.run()
        self.assertEqual(inside, [history.filelock.LockHeld])

    def held(self):
        fd = history._locked()
        try:
            history.filelock.lock_nb(fd)
        except history.filelock.LockHeld:
            return True
        finally:
            os.close(fd)
        return False

    def test_damage_is_noticed(self):
        self.claude(b"x\n")
        self.run_()
        key = self.only()["key"]
        index = json.loads((history.root() / key / "index.json").read_text())
        index["versions"][0]["pieces"][0]["sha256"] = "0" * 64
        (history.root() / key / "index.json").write_text(json.dumps(index))
        with self.assertRaises(ValueError):
            self.text(key)

    def test_a_deleted_session_does_not_come_back(self):
        self.claude(b"private\n")
        self.run_()
        row = self.only()
        self.assertTrue(history.forget(row["session"]))
        self.assertFalse((history.root() / row["key"]).exists())
        self.claude(b"private and more\n", when=OLD + 9)
        self.run_()
        self.assertEqual(history.listing(), [])
        for bad in ("../../x", "", None):
            self.assertFalse(history.forget(bad))

    def test_what_belongs_to_a_deleted_session_stays_away_too(self):
        self.claude(b"private\n")
        self.run_()
        self.assertTrue(history.forget(self.only()["session"]))
        self.claude(b"later\n", name=f"{ID}/subagents/agent-9.jsonl")
        self.put(f"claude/projects/renamed/{ID}.jsonl", b"private\n")
        self.assertEqual(self.run_()["added"], 0)
        self.assertEqual(history.listing(), [])

    def test_a_deletion_that_fails_stays_in_the_list_and_can_be_repeated(self):
        self.claude(b"private\n")
        self.run_()
        chosen, real = self.only()["session"], Path.unlink

        def stuck(path, *args, **more):
            if path.suffix == ".xz":
                raise PermissionError(path)
            return real(path, *args, **more)
        with patch.object(Path, "unlink", stuck), self.assertRaises(OSError):
            history.forget(chosen)
        self.assertEqual(self.only()["session"], chosen)
        self.run_()
        self.assertTrue(history.forget(chosen))
        self.assertEqual(history.listing(), [])
        self.assertEqual(list(history.root().rglob("*.xz")), [])

    def test_a_session_rewritten_while_it_is_copied_is_never_a_mix(self):
        path = self.claude(b"a" * 100 + b"b" * 100)
        real = history._write

        def write(target, data):
            if target.suffix == ".xz" and target.name.startswith("001-0000000000000"):
                path.write_bytes(b"c" * 200)
            real(target, data)
        with patch.object(history, "PIECE", 100), patch.object(history, "_write", write):
            self.run_()
        self.assertEqual(history.listing(), [])
        os.utime(path, (OLD + 5, OLD + 5))
        self.run_()
        self.assertEqual(self.text(self.only()["key"]), b"c" * 200)

    def test_a_session_that_grows_while_it_is_copied_keeps_what_was_read(self):
        path = self.claude(b"a" * 100)
        real = history._write

        def write(target, data):
            if target.suffix == ".xz" and path.stat().st_size == 100:
                with path.open("ab") as handle:
                    handle.write(b"b" * 10)
            real(target, data)
        with patch.object(history, "_write", write):
            self.run_()
        self.assertEqual(self.text(self.only()["key"]), b"a" * 100)
        os.utime(path, (OLD + 5, OLD + 5))
        self.run_()
        self.assertEqual((self.text(self.only()["key"]), self.only()["versions"]), (b"a" * 100 + b"b" * 10, [0]))

    def test_another_file_with_the_same_size_and_time_is_noticed(self):
        path = self.claude(b"one\n")
        self.run_()
        new = path.with_name("new")
        new.write_bytes(b"two\n")
        os.utime(new, (OLD, OLD))
        os.replace(new, path)
        self.run_()
        self.assertEqual((self.text(self.only()["key"], 0), self.text(self.only()["key"])), (b"one\n", b"two\n"))

    def test_half_a_copy_does_not_stand_in_for_what_codex_compressed(self):
        path = self.codex(b"a" * 300)
        real, stop = history._write, threading.Event()

        def write(target, data):
            real(target, data)
            if target.suffix == ".xz":
                stop.set()
        with patch.object(history, "PIECE", 100), patch.object(history, "_write", write):
            self.assertEqual(history.run(stop=stop)["status"], "stopped")
        path.unlink()
        self.codex(b"packed", "rollout-a.jsonl.zst")
        self.assertEqual(self.run_()["added"], 6)

    def test_a_mix_is_not_kept_when_the_copy_is_stopped_too(self):
        path, stop, real = self.claude(b"a" * 200), threading.Event(), history._write

        def write(target, data):
            real(target, data)
            if target.name.startswith("001-0000000000000"):
                path.write_bytes(b"c" * 200)
            elif target.suffix == ".xz":
                stop.set()
        with patch.object(history, "PIECE", 100), patch.object(history, "_write", write):
            self.assertEqual(history.run(stop=stop)["status"], "stopped")
        self.assertEqual(history.listing(), [])

    def test_a_copy_of_a_session_that_grew_does_not_stand_in_for_what_codex_compressed(self):
        path, real = self.codex(b"a" * 100), history._write

        def write(target, data):
            real(target, data)
            if target.suffix == ".xz":
                path.write_bytes(b"a" * 150)
        with patch.object(history, "_write", write):
            self.run_()
        path.unlink()
        self.codex(b"packed", "rollout-a.jsonl.zst")
        self.assertEqual(self.run_()["added"], 6)

    def test_a_mix_is_noticed_when_the_file_changes_during_the_comparison(self):
        path, real, same = self.claude(b"a" * 100 + b"b" * 100), history._write, history._same
        looks = []

        def write(target, data):
            if target.name.startswith("001-0000000000000"):
                path.write_bytes(b"d" * 100 + b"c" * 100)
            real(target, data)

        def compare(handle, version, stop):
            looks.append(1)
            path.write_bytes(b"a" * 100 + b"c" * 100)  # looks right for a moment
            os.utime(path, (OLD + len(looks), OLD + len(looks)))
            found = same(handle, version, stop)
            path.write_bytes(b"d" * 100 + b"c" * 100)
            os.utime(path, (OLD + 50 + len(looks), OLD + 50 + len(looks)))  # two writes can fall into one tick of the clock
            return found
        with patch.object(history, "PIECE", 100), patch.object(history, "_write", write), patch.object(history, "_same", compare):
            self.run_()
        self.assertEqual((len(looks), history.listing()), (3, []))

    def test_a_compressed_session_that_is_a_little_newer_is_kept(self):
        path = self.codex(b"one\n")
        self.run_()
        path.unlink()
        new = self.codex(b"packed", "rollout-a.jsonl.zst")
        os.utime(new, ns=(OLD * 10**9, OLD * 10**9 + 500_000_000))
        self.assertEqual(self.run_()["added"], 6)

    def test_nothing_is_written_when_it_is_turned_off_before_the_first_piece(self):
        self.claude(b"x\n")
        real = history._open

        def off(path):
            self.switch(False)
            return real(path)
        with patch.object(history, "_open", off):
            self.assertEqual(history.run()["status"], "stopped")
        self.assertEqual([p.name for p in history.root().iterdir()], ["lock"])

    def test_a_file_that_is_open_for_a_moment_stops_nothing(self):
        self.claude(b"x\n")
        real, busy = (os.replace, Path.read_text, Path.unlink), dict(replace=2, read=2, unlink=2)

        def moment(name, work):
            def attempt(*args, **more):
                if busy[name]:
                    busy[name] -= 1
                    raise PermissionError(name)
                return work(*args, **more)
            return attempt
        with patch.object(history, "TRIES", 3), patch.object(history.os, "replace", moment("replace", real[0])):
            self.assertEqual(self.run_()["problems"], 0)
        with patch.object(history, "TRIES", 3), patch.object(Path, "read_text", moment("read", real[1])):
            row = self.only()
        with patch.object(history, "TRIES", 3), patch.object(Path, "unlink", moment("unlink", real[2])):
            with patch.object(history, "_write"):
                self.assertTrue(history.forget(row["session"]))
        self.assertEqual((busy, list(history.root().rglob("*.xz"))), (dict(replace=0, read=0, unlink=0), []))

    def test_deleting_also_finds_what_a_crash_left(self):
        self.claude(b"private\n")
        self.run_()
        self.claude(b"helper\n", name=f"{ID}/subagents/agent-1.jsonl")
        real, calls = history._save, []

        def crash(key, index):
            if index["versions"]:
                raise KeyboardInterrupt
            calls.append(real(key, index))
        with patch.object(history, "_save", crash), self.assertRaises(KeyboardInterrupt):
            self.run_()
        self.assertEqual((len(calls), len(list(history.root().rglob("*.xz")))), (1, 2))
        self.assertTrue(history.forget(self.only()["session"]))
        self.assertEqual(list(history.root().rglob("*.xz")), [])

    def test_deleting_says_so_when_an_index_cannot_be_read(self):
        self.claude(b"private\n")
        self.run_()
        row = self.only()
        (history.root() / row["key"] / "index.json").write_text("{")
        self.assertFalse(history.forget(row["session"]))

    def test_turning_it_off_stops_in_the_middle_of_a_session(self):
        self.claude(b"a" * 1000)
        real = history._write

        def write(target, data):
            real(target, data)
            if target.suffix == ".xz":
                self.switch(False)
        with patch.object(history, "PIECE", 100), patch.object(history, "_write", write):
            self.assertEqual(history.run()["status"], "stopped")
        self.assertEqual(len(list(history.root().rglob("*.xz"))), 1)
        self.assertEqual(history.listing(), [])
        self.assertFalse((history.root() / "last.json").exists())

    def test_the_list_knows_the_folder_and_the_first_request(self):
        self.claude(json.dumps(dict(type="user", cwd="/work/demo", sessionId=ID, message=dict(role="user", content="Water the ferns"))).encode() + b"\n")
        self.run_()
        row = self.only()
        self.assertEqual((row["title"], row["folder"], row["app"]), ("Water the ferns", "/work/demo", "claude-code"))
