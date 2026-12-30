"""Mailboxes on two and three computers: Sync joins them line by line, while agents and 1.x go on writing."""
import json, os, random, subprocess, sys, threading, unittest, uuid
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import app_settings, folder_change, messages, notes_sync, platform_dirs, record_sync
import test_record_sync
from test_record_sync import git, PRIVATE

BOX = messages.INBOX + "codex.ndjson"


class Owner(messages.MessagesOwner):
    def __init__(self, root):
        self.workspace_dir = root


class MessageSync(test_record_sync.RecordSync):
    def write(self, root, text, box=BOX, end=b"\n", **more):
        """As 1.x writes a line: open, add, close."""
        msg = {"id": more.pop("id", str(uuid.uuid4())), "ts_utc": more.pop("ts", "2026-12-01T10:00:00Z"), "from": "Claude Code", "to": "Codex", "summary": text, "body": "", **more}
        (root / box).parent.mkdir(parents=True, exist_ok=True)
        messages._append_line(root / box, json.dumps(msg).encode())
        return msg["id"]

    def there(self, root, box=BOX):
        file = root / box
        return sorted(json.loads(x)["summary"] for x in messages.box_lines(file.read_bytes())) if file.is_file() else None

    def round(self, *roots):
        for _ in range(2):
            for root in roots:
                self.ok(root)

    def test_both_write_and_both_get_everything(self):
        self.write(self.a, "a1"); self.write(self.b, "b1")
        self.round(self.a, self.b)
        self.write(self.a, "a2"); self.write(self.b, "b2"); self.write(self.b, "all", messages.INBOX + "broadcast.ndjson")
        self.round(self.a, self.b)
        for root in (self.a, self.b):
            self.assertEqual(self.there(root), ["a1", "a2", "b1", "b2"])
            self.assertEqual(self.there(root, messages.INBOX + "broadcast.ndjson"), ["all"])
            self.assertEqual(git(root, "status", "--porcelain"), "", "plain Git and 1.x see a clean folder")
        before = git(self.remote, "rev-list", "--count", "main")
        self.round(self.a, self.b)
        self.assertEqual(git(self.remote, "rev-list", "--count", "main"), before, "nothing new, nothing to commit")

    def test_archived_on_one_computer_goes_from_both(self):
        first, _ = self.write(self.a, "done"), self.write(self.a, "open")
        self.round(self.a, self.b)
        found = Owner(self.b).messages_archive("codex", first)
        self.assertEqual(found["status"], "ok")
        self.write(self.a, "later")
        self.round(self.b, self.a)
        self.assertEqual((self.there(self.a), self.there(self.b)), (["later", "open"],) * 2)
        self.assertEqual(git(self.b, "ls-files", "_runtime").split(), [BOX])  # the archive and what was read stay here

    def test_removed_before_sync_disappears_from_other_computer_and_fresh_checkout(self):
        removed = self.write(self.a, "removed")
        self.write(self.a, "still open")
        self.round(self.a, self.b)
        self.write(self.b, "from second computer")
        owner = Owner(self.a)
        self.assertEqual(owner.messages_archive("codex", removed)["status"], "ok")
        self.assertEqual(owner.messages_delete_many([removed])["count"], 1)
        self.round(self.b, self.a)
        expected = ["from second computer", "still open"]
        self.assertEqual(self.there(self.a), expected)
        self.assertEqual(self.there(self.b), expected)
        fresh = self.clone("fresh")
        self.assertEqual(self.there(fresh), expected)
        self.assertEqual(git(fresh, "ls-files", "_runtime").split(), [BOX])

    def test_a_message_with_a_key_stays_here(self):
        key = "ghp_" + "a1B2" * 9
        self.write(self.a, "fine"); self.write(self.a, "login", body="use " + key)
        found = self.ok(self.a)
        self.assertEqual(found["messages_held"], 1); self.assertIn("1 message may contain a password", found["message"])
        self.write(self.b, "from b")
        self.round(self.b, self.a)
        self.assertEqual((self.there(self.a), self.there(self.b)), (["fine", "from b", "login"], ["fine", "from b"]))
        self.assertNotIn(key, git(self.remote, "log", "-p", "main"))
        os.makedirs(app_settings._file().parent, exist_ok=True)
        self.assertEqual(app_settings.SettingsOwner().set_app_setting("secret_check", "off", True)["status"], "ok")
        self.round(self.a, self.b)
        self.assertEqual(self.there(self.b), ["fine", "from b", "login"])

    def test_no_part_of_a_message_hides_a_key(self):
        key = "ghp_" + "a1B2" * 9
        for more in ({"repo": key}, {"links": ["https://x.example", {"deep": [key]}]}, {"summary": "password:", "body": "hunter2_99"}, {"extra": {key: "x"}},
                     {"summary": "door code:", "body": "1234"}, {"summary": "door code:", "body": 1234}, {"summary": "Bearer", "body": "abcdef1234567890123456"}):
            self.write(self.a, **{"text": "x", **{("text" if k == "summary" else k): v for k, v in more.items()}})
        self.assertEqual(self.ok(self.a).get("messages_held"), 7)
        self.assertEqual(git(self.remote, "ls-tree", "-r", "--name-only", "main", "_runtime"), "")

    def test_damage_on_one_computer_removes_nothing_elsewhere(self):
        for text in ("one", "two", "three"):
            self.write(self.a, text)
        self.round(self.a, self.b)
        whole = (self.a / BOX).read_bytes()
        for damaged in (whole[:-40], b"", whole.replace(b"two", b"t\nwo"), b"NOT JSON\n", whole.split(b"\n")[0] + b"\n"):
            (self.a / BOX).write_bytes(damaged); self.write(self.a, "new", id="n", ts="2026-12-02T10:00:00Z")
            self.round(self.a, self.b)
            self.assertEqual(self.there(self.b), ["new", "one", "three", "two"], damaged)
            self.assertEqual(json.loads(git(self.remote, "show", "main:" + BOX).splitlines()[0])["summary"], "one")

    def test_archived_during_the_sync(self):
        first = self.write(self.a, "first"); self.write(self.a, "second"); self.round(self.a, self.b)
        self.write(self.a, "third"); self.ok(self.a)
        self.sync(self.b, step=lambda phase: phase == "fetched" and Owner(self.b).messages_archive("codex", first))
        self.assertEqual(self.there(self.b), ["second", "third"])
        self.round(self.b, self.a)
        self.assertEqual((self.there(self.a), self.there(self.b)), (["second", "third"],) * 2)

    def test_a_mailbox_that_a_crash_left_aside_goes_with_the_first_sync(self):
        self.write(self.a, "one")
        (self.a / BOX).rename((self.a / BOX).with_name(".codex.ndjson.dead.aside"))
        self.ok(self.a); self.ok(self.b)
        self.assertEqual(self.there(self.b), ["one"])

    def test_selection_change_after_a_note_is_replaced_does_not_interrupt_sync(self):
        self.write(self.a, "new message")
        (self.a / "notes.md").write_text("new note\n")
        git(self.a, "commit", "-qam", "edit note")
        self.ok(self.a)
        platform_dirs.remember_workspace(self.b)

        def select_other(phase):
            if phase == "after_file":
                folder_change.choose_workspace(self.a)

        token = platform_dirs.workspace_client.set("desktop")
        try:
            self.ok(self.b, step=select_other)
        finally:
            platform_dirs.workspace_client.reset(token)
        self.assertEqual(platform_dirs.configured_workspace(), self.a.resolve())
        self.assertEqual(self.there(self.b), ["new message"])
        self.assertEqual(git(self.b, "status", "--porcelain"), "")

    def test_a_merge_given_up_takes_its_messages_back(self):
        self.write(self.a, "one"); self.round(self.a, self.b)
        third = self.write(self.a, "third"); (self.a / "notes.md").write_text("from a\n"); git(self.a, "commit", "-qam", "a"); self.ok(self.a)
        class Crash(BaseException):
            pass
        def step(phase):
            if phase == "before_index":
                raise Crash
        with self.assertRaises(Crash):
            self.sync(self.b, step=step)
        self.assertEqual(self.there(self.b), ["one", "third"])
        (self.b / "notes.md").write_text("from b\n"); self.write(self.b, "mine")
        Owner(self.a).messages_archive("codex", third); self.ok(self.a)
        notes_sync.look(self.b)  # the person has moved on, so the merge is given up
        self.assertEqual(self.there(self.b), ["mine", "one"])
        git(self.b, "commit", "-qam", "b"); self.ok(self.b, keep_both=True); self.ok(self.a)
        self.assertEqual((self.there(self.a), self.there(self.b)), (["mine", "one"],) * 2)

    def crash(self, root, at):
        class Crash(BaseException):
            pass
        def step(phase):
            if phase == at:
                raise Crash
        with self.assertRaises(Crash):
            self.sync(root, step=step, push=False)

    def test_a_merge_given_up_touches_nothing_else(self):
        first = self.write(self.a, "first"); self.round(self.a, self.b)
        self.write(self.b, "mine"); self.sync(self.b, push=False)
        self.write(self.a, "third"); Owner(self.a).messages_archive("codex", first); (self.a / "notes.md").write_text("a\n")
        git(self.a, "commit", "-qam", "a"); self.ok(self.a)
        for at, there in (("noted", ["first", "mine"]), ("before_index", ["mine", "third"]), ("before_branch", ["mine", "third"])):
            with self.subTest(at):
                self.crash(self.b, at)
                self.assertEqual(self.there(self.b), there)
                if at == "noted":
                    Owner(self.b).messages_archive("codex", first)  # archived here too, after the crash
                git(self.b, "reset", "-q", "--soft", "HEAD~1")  # the person takes the commit of "mine" back
                notes_sync.look(self.b)
                self.assertEqual(self.there(self.b), ["mine"])
                self.assertNotIn("third", git(self.b, "show", ":" + BOX), "nor is it staged")
        self.round(self.b, self.a)
        self.assertEqual((self.there(self.a), self.there(self.b)), (["mine", "third"],) * 2)

    def test_windows_line_ends_and_a_crash(self):
        self.write(self.a, "one"); self.round(self.a, self.b)
        lf = (self.b / BOX).read_bytes()
        (self.b / BOX).with_name(".codex.ndjson.dead.aside").write_bytes(lf.replace(b"\n", b"\r\n"))
        self.write(self.a, "two"); self.round(self.a, self.b)
        self.assertEqual([json.loads(x)["summary"] for x in (self.b / BOX).read_bytes().splitlines()], ["one", "two"])

    def test_a_note_conflict_still_asks_and_messages_join(self):
        for root, text in ((self.a, "from a"), (self.b, "from b")):
            self.write(root, text)
            (root / "notes.md").write_text(text + "\n"); git(root, "commit", "-qam", text)
        self.ok(self.a)
        found = self.sync(self.b)
        self.assertEqual((found["status"], found["files"]), ("notes_conflict", ["notes.md"]))
        self.ok(self.b, keep_both=True); self.ok(self.a)
        self.assertEqual((self.there(self.a), self.there(self.b)), (["from a", "from b"],) * 2)

    def test_the_list_of_notes_leaves_mailboxes_out(self):
        self.write(self.a, "x"); (self.a / "new.md").write_text("n\n")
        self.assertEqual([f["path"] for f in notes_sync.look(self.a)["files"]], ["new.md"])

    def test_a_mailbox_that_git_ignores_is_left_alone(self):
        (self.a / ".gitignore").write_text("_runtime/\n"); git(self.a, "add", ".gitignore"); git(self.a, "commit", "-qm", "ignore")
        self.write(self.a, "x"); self.ok(self.a)
        self.assertEqual(git(self.a, "ls-files", "_runtime"), "")

    def test_windows_line_ends_and_a_deleted_mailbox(self):
        self.write(self.a, "one"); self.write(self.a, "two"); self.round(self.a, self.b)
        (self.b / BOX).write_bytes((self.b / BOX).read_bytes().replace(b"\n", b"\r\n"))
        before = git(self.b, "rev-parse", "HEAD"); self.ok(self.b)
        self.assertEqual(git(self.b, "rev-parse", "HEAD"), before)
        (self.b / BOX).unlink(); self.ok(self.b); self.write(self.a, "three"); self.round(self.a, self.b)
        self.assertEqual((self.there(self.a), self.there(self.b)), (["one", "three", "two"],) * 2)

    def test_a_write_at_any_moment_of_a_sync_is_kept(self):
        self.write(self.a, "start"); self.round(self.a, self.b)
        self.write(self.a, "a-new"); self.ok(self.a)
        wrote = ["start", "a-new"]
        def step(phase):
            wrote.append(f"during {phase} {len(wrote)}"); self.write(self.b, wrote[-1])
        self.sync(self.b, step=step)
        self.assertIn("during before_mailbox", " ".join(wrote))
        self.round(self.b, self.a)
        self.assertEqual((self.there(self.a), self.there(self.b)), (sorted(wrote),) * 2)

    def test_1x_that_writes_and_archives_all_the_time(self):
        self.write(self.a, "start"); self.round(self.a, self.b)
        stop, wrote, errors = threading.Event(), [], []
        def busy():
            try:
                while not stop.is_set():
                    wrote.append(f"w{len(wrote)}"); self.write(self.b, wrote[-1])
                    stop.wait(0.01)
            except Exception as error:
                errors.append(error)
        thread = threading.Thread(target=busy); thread.start()
        try:
            for i in range(4):
                self.write(self.a, f"a{i}"); self.ok(self.a); self.assertEqual(self.sync(self.b)["status"], "synced")
        finally:
            stop.set(); thread.join()
        self.assertEqual(errors, [])
        self.round(self.b, self.a)
        self.assertEqual((self.there(self.a), self.there(self.b)), (sorted(["start", *wrote, *(f"a{i}" for i in range(4))]),) * 2)

    def test_a_mailbox_that_is_busy_for_a_moment(self):
        """As on Windows, where a scanner or a rename makes the next open fail."""
        self.write(self.a, "first")
        box = self.a / BOX
        real_open, real_append, fails = Path.open, messages._open_to_append, []

        def busy(real):
            def call(path, *a, **k):
                if Path(path) == box and len(fails) < 3:
                    fails.append(real); raise PermissionError(13, "Permission denied")
                return real(path, *a, **k)
            return call
        for name, target, real in (("check", (Path, "open"), real_open), ("append", (messages, "_open_to_append"), real_append)):
            fails.clear()
            with self.subTest(name), patch.object(messages, "_BUSY", 5), patch.object(messages.time, "sleep"), patch.object(*target, busy(real)):
                self.write(self.a, name)
                self.assertEqual(len(fails), 3)
        with patch.object(messages, "_BUSY", 2), patch.object(messages.time, "sleep"), patch.object(messages, "_open_to_append", side_effect=PermissionError(13, "no")):
            with self.assertRaises(PermissionError):
                self.write(self.a, "never")
        self.assertEqual(self.there(self.a), ["append", "check", "first"])

    def test_after_a_wait_it_looks_again(self):
        self.write(self.a, "first")
        box, outside, real = self.a / BOX, self.tmp_outside(), messages._open_to_append

        def meanwhile(change):
            first = []
            def call(path):
                if not first:
                    first.append(1); change(); raise PermissionError(13, "busy")
                return real(path)
            return patch.object(messages, "_open_to_append", call)
        with patch.object(messages, "_BUSY", 5), patch.object(messages.time, "sleep") as waits:
            with meanwhile(lambda: box.open("ab").write(b'{"cut')):  # another program was cut off
                self.write(self.a, "second")
            self.assertEqual(box.read_bytes().splitlines()[1], b'{"cut')
            self.assertIn("second", json.loads(box.read_bytes().splitlines()[2])["summary"])
            links = [lambda: (box.unlink(), os.link(outside, box))]
            if os.name != "nt":
                links.append(lambda: (box.unlink(), os.symlink(outside, box)))
            for link in links:
                with meanwhile(link), self.assertRaises(OSError):
                    self.write(self.a, "out")
                self.assertEqual(outside.read_bytes(), b"mine\n")
                box.unlink(); self.write(self.a, "again")
            waits.reset_mock()
            box.chmod(0o444)
            self.addCleanup(lambda: box.exists() and box.chmod(0o644))
            with patch.object(messages, "_open_to_append", side_effect=PermissionError(13, "read-only")), self.assertRaises(PermissionError):
                self.write(self.a, "never")
            waits.assert_not_called()  # a read-only file is refused at once
            box.chmod(0o644)

    def tmp_outside(self):
        file = Path(self.a).parent / "outside.txt"
        file.write_bytes(b"mine\n")
        return file

    def test_a_crash_at_every_step_loses_and_repeats_nothing(self):
        code = ("import os, sys; sys.path.insert(0, sys.argv[1]); from aikb_app import record_sync as r, messages as m\n"
                "n = [int(sys.argv[3])]\n"
                "def step(p):\n    n[0] -= 1\n    if n[0] < 0: os._exit(9)\n"
                "for name in ('_append_line', '_move_aside', '_settled', '_put_back'):\n"
                "    def wrap(real):\n        def call(*a, **k):\n            step(''); out = real(*a, **k); step(''); return out\n        return call\n"
                "    setattr(m, name, wrap(getattr(m, name)))\n"
                "r.sync(sys.argv[2], safety=lambda: {'allowed': True}, step=step)")
        self.write(self.a, "keep"); gone = self.write(self.a, "gone 0"); self.round(self.a, self.b)
        want, crashes = {"keep"}, 0
        for cut in range(0, 80, 5 if os.name == "nt" else 1):  # every step takes a while there
            self.write(self.a, f"a{cut}"); self.write(self.b, f"b{cut}"); want |= {f"a{cut}", f"b{cut}"}
            self.assertEqual(Owner(self.a).messages_archive("codex", gone)["status"], "ok")
            gone = self.write(self.a, f"gone {cut + 1}")
            self.ok(self.a)
            done = subprocess.run([sys.executable, "-B", "-c", code, str(Path(__file__).resolve().parents[1]), str(self.b), str(cut)], timeout=60)
            crashes += done.returncode == 9
            self.round(self.b, self.a)
            for root in (self.a, self.b):
                raw = [json.loads(x)["summary"] for x in (root / BOX).read_bytes().splitlines()]
                self.assertEqual(sorted(raw), sorted(want | {f"gone {cut + 1}"}), cut)
                self.assertEqual(list((root / BOX).parent.glob(".*.aside")), [])
            if done.returncode != 9:
                break
        self.assertGreater(crashes, 3 if os.name == "nt" else 12)
        self.assertNotEqual(done.returncode, 9, "every step was reached")

    def test_three_computers_in_any_order(self):
        c, rng = self.clone("c"), random.Random(7)
        roots, live = [self.a, self.b, c], {}
        for turn in range(40):
            root = rng.choice(roots)
            what = rng.random()
            if what < 0.5:
                live[self.write(root, f"m{turn}", ts=f"2026-12-01T10:{rng.randrange(60):02}:00Z")] = f"m{turn}"
            elif what < 0.7 and live:
                mid = rng.choice(sorted(live))
                if Owner(root).messages_archive("codex", mid)["status"] == "ok":
                    del live[mid]
            else:
                self.ok(root)
        self.round(*roots, *roots)
        for root in roots:
            self.assertEqual(self.there(root), sorted(live.values()))
        self.assertEqual(len({(root / BOX).read_bytes() for root in roots}), 1)


for name in dir(test_record_sync.RecordSync):  # only this file's own tests
    if name.startswith("test_") and name not in MessageSync.__dict__:
        setattr(MessageSync, name, None)

if __name__ == "__main__":
    unittest.main()
