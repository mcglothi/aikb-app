"""Syncing the person's own notes: only what they agreed to, exactly as it was shown."""
import time
import shutil
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import legacy_markdown, memory_store as ms, note_list, notes_sync as ns, record_sync
from test_record_sync import git
import test_record_sync

Folders = next(c for c in vars(test_record_sync).values() if isinstance(c, type) and issubclass(c, unittest.TestCase) and "clone" in vars(c))


class Notes(Folders):
    def files(self):
        found = ns.look(self.a)
        self.assertEqual(found["status"], "ok", found)
        return {one["path"]: one for one in found["files"]}

    def committed(self, root=None):
        return set(git(root or self.a, "show", "--name-only", "--format=", "HEAD").split("\n")) - {""}

    def test_nothing_changed(self):
        ms.add(self.a, "personal", "Coffee")  # AIKB commits its own files by itself
        self.assertEqual(ns.look(self.a), {"status": "ok", "files": [], "refuse": False, "left": [], "more": 0, "first": False})

    def test_chosen_notes_reach_the_other_computer(self):
        (self.a / "work").mkdir()
        (self.a / "work/plan é.md").write_bytes("The why and the how\n".encode())
        (self.a / "notes.md").write_bytes(b"edited\n")
        (self.a / "photo.png").write_bytes(b"\x89PNG")
        (self.a / "secret.md").write_bytes(b"password: hunter2hunter2\naws AKIAIOSFODNN7EXAMPLE\n")
        files = self.files()
        self.assertEqual({p: (f["change"], f["kind"], f["problem"]) for p, f in files.items()}, {
            "work/plan é.md": ("new", "note", None), "notes.md": ("edited", "note", None),
            "photo.png": ("new", "other", "unchecked"), "secret.md": ("new", "note", "secret")})
        self.assertEqual(ns.save(self.a, [files["work/plan é.md"], files["notes.md"]]), {"status": "ok", "saved": 2})
        self.assertEqual(git(self.a, "log", "-1", "--format=%s").strip(), "AIKB: save notes")
        self.assertEqual(set(self.files()), {"photo.png", "secret.md"})
        self.ok(self.a)
        self.ok(self.b)
        self.assertEqual((self.b / "work/plan é.md").read_bytes().replace(b"\r\n", b"\n"), "The why and the how\n".encode())
        self.assertFalse((self.b / "secret.md").exists())

    def test_many_files_at_the_first_save_are_not_chosen_for_the_person(self):
        for n in range(12):
            (self.a / f"old {n}.md").write_bytes(b"waited here\n")
        self.assertTrue(ns.look(self.a)["first"])
        self.assertEqual(ns.save(self.a, [self.files()["old 0.md"]])["status"], "ok")
        self.assertFalse(ns.look(self.a)["first"])

    def test_removed(self):
        (self.a / "notes.md").unlink()
        self.assertEqual(self.files()["notes.md"]["change"], "removed")
        self.assertEqual(ns.save(self.a, list(self.files().values()))["status"], "ok")
        self.ok(self.a)
        self.ok(self.b)
        self.assertFalse((self.b / "notes.md").exists())

    def test_a_note_that_changed_after_it_was_shown(self):
        (self.a / "notes.md").write_bytes(b"shown\n")
        (self.a / "new.md").write_bytes(b"shown\n")
        shown, head = list(self.files().values()), git(self.a, "rev-parse", "HEAD")
        (self.a / "notes.md").write_bytes(b"now with a password\n")
        self.assertEqual(ns.save(self.a, shown)["status"], "notes_changed")
        self.assertEqual((git(self.a, "rev-parse", "HEAD"), git(self.a, "diff", "--cached", "--name-only")), (head, ""))
        self.assertEqual(ns.save(self.a, [{"path": "../outside.md", "blob": "0" * 40}])["status"], "notes_changed")

    def test_what_the_person_prepared_in_git_stays_theirs(self):
        (self.a / "staged.md").write_bytes(b"mine\n")
        git(self.a, "add", "staged.md")
        (self.a / "half.md").write_bytes(b"one\n")
        git(self.a, "add", "half.md")
        (self.a / "half.md").write_bytes(b"one\ntwo\n")
        (self.a / "other.md").write_bytes(b"x\n")
        self.assertEqual(ns.look(self.a)["left"], ["half.md"])
        self.assertEqual(ns.save(self.a, [self.files()["other.md"]])["status"], "ok")
        self.assertEqual(self.committed(), {"other.md"})
        self.assertEqual(set(git(self.a, "diff", "--cached", "--name-only").split()), {"half.md", "staged.md"})

    def test_ignored_links_and_a_merge_in_progress(self):
        (self.a / ".git/info/exclude").open("a").write("private/\n")
        (self.a / "private").mkdir()
        (self.a / "private/diary.md").write_text("no")
        if os.name != "nt":
            (self.a / "link.md").symlink_to("/etc/hosts")
            self.assertEqual(ns.look(self.a)["left"], ["link.md"])
        self.assertEqual(self.files(), {})
        (self.a / ".git/MERGE_HEAD").write_text(git(self.a, "rev-parse", "HEAD"))
        self.assertEqual(ns.look(self.a)["status"], "git_busy")

    def note(self, root, path, raw):
        (root / path).parent.mkdir(exist_ok=True)
        (root / path).unlink() if raw is None else (root / path).write_bytes(raw)
        found = {one["path"]: one for one in ns.look(root)["files"]}
        self.assertEqual(ns.save(root, [found[path]])["status"], "ok")

    def test_keep_both(self):
        for path, raw in (("work/plan.md", b"first\n"), ("gone.md", b"first\n"), ("kept.md", b"first\n"), ("README", b"first\n")):
            self.note(self.a, path, raw)
        self.ok(self.a)
        self.ok(self.b)
        c = self.clone("c")
        for path, here, there in (("work/plan.md", b"from a\n", b"from b\n"), ("gone.md", None, b"changed by b\n"), ("kept.md", b"changed by a\n", None),
                                  ("README", b"a\n", b"b\n"), ("new.md", b"new a\n", b"new b\n")):
            self.note(self.a, path, here)
            self.note(self.b, path, there)
        ms.add(self.b, "personal", "Coffee")
        self.ok(self.a)
        before = git(self.b, "rev-parse", "HEAD")
        stopped = self.sync(self.b)
        self.assertEqual((stopped["status"], stopped["files"]), ("notes_conflict", ["README", "gone.md", "kept.md", "new.md", "work/plan.md"]))
        self.assertNotEqual(before, "")
        done = self.ok(self.b, keep_both=True)
        self.assertEqual(set(done["kept"]), {"README", "new.md", "work/plan.md"})
        self.assertRegex(done["kept"]["work/plan.md"], r"^work/plan \(other version [0-9a-f]{6}\)\.md$")
        self.assertRegex(done["kept"]["README"], r"^README \(other version [0-9a-f]{6}\)$")
        for root in (self.b, self.a, c):
            self.ok(root)
            text = lambda path: (root / path).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual([text(p) for p in ("work/plan.md", done["kept"]["work/plan.md"], "gone.md", "kept.md", "new.md", done["kept"]["new.md"])],
                             [b"from b\n", b"from a\n", b"changed by b\n", b"changed by a\n", b"new b\n", b"new a\n"])
            self.assertIn("Coffee", [m["value"] for m in ms.recall(root, ["personal"])["memories"]])
            self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_both_computers_keep_both_at_once(self):
        self.note(self.a, "notes.md", b"from a\n")
        self.note(self.b, "notes.md", b"from b\n")
        self.ok(self.a)
        # b merges, and a changes and uploads again before b's upload lands
        def race(phase):
            if phase == "merged" and not raced:
                raced.append(1)
                self.note(self.a, "notes.md", b"from a again\n")
                self.ok(self.a)
        raced = []
        done = self.ok(self.b, keep_both=True, step=race)
        self.ok(self.a)
        self.assertEqual({p.read_bytes().replace(b"\r\n", b"\n") for p in self.a.glob("notes*.md")}, {b"from a\n", b"from a again\n", b"from b\n"})
        self.assertIn("notes.md", done["kept"])

    @unittest.skipIf(os.name == "nt", "links need a right on Windows")
    def test_what_cannot_be_kept_twice(self):
        for root, to in ((self.a, "one"), (self.b, "two")):
            (root / "link").symlink_to(to)
            git(root, "add", "link")
            git(root, "commit", "-qm", "link")
        self.ok(self.a)
        head = git(self.b, "rev-parse", "HEAD")
        self.assertEqual(self.sync(self.b, keep_both=True)["status"], "cannot_keep_both")
        self.assertEqual((git(self.b, "rev-parse", "HEAD"), git(self.b, "status", "--porcelain")), (head, ""))

    def shown(self, root):
        return {one["path"]: one for one in ns.look(root)["files"]}

    def test_keep_both_never_takes_the_place_of_a_folder(self):
        self.note(self.a, "plan.md", b"from A\n")
        name = "plan (other version " + git(self.a, "rev-parse", "HEAD:plan.md").strip()[:6] + ").md"
        self.note(self.b, name + "/child.md", b"important\n")
        self.note(self.b, "plan.md", b"from B\n")
        self.ok(self.a)
        kept = self.ok(self.b, keep_both=True)["kept"]["plan.md"]
        self.assertNotEqual(kept, name)
        self.ok(self.a)
        for root in (self.a, self.b):
            self.assertEqual([(root / p).read_bytes().replace(b"\r\n", b"\n") for p in (name + "/child.md", "plan.md", kept)], [b"important\n", b"from B\n", b"from A\n"])

    def test_an_interrupted_merge_is_finished_before_anything_is_listed(self):
        class Cut(BaseException):
            pass
        for edited in (False, True):
            with self.subTest(edited=edited):
                tag = f"{edited}-"
                self.note(self.a, tag + "a.md", b"one\n")
                self.note(self.a, tag + "photo.png", b"V1")
                self.ok(self.a)
                self.note(self.b, tag + "b.md", b"b\n")
                def cut(phase):
                    if phase == "before_branch":
                        raise Cut
                with self.assertRaises(Cut):
                    self.sync(self.b, step=cut)
                self.note(self.a, tag + "photo.png", b"V2")
                self.ok(self.a)
                (self.b / (tag + "mine.md")).write_bytes(b"mine\n")
                if edited:
                    (self.b / (tag + "a.md")).write_bytes(b"changed here\n")
                shown = self.shown(self.b)
                self.assertEqual(set(shown), {tag + "mine.md"} | ({tag + "a.md"} if edited else set()))
                self.assertEqual(ns.save(self.b, list(shown.values()))["status"], "ok")
                self.ok(self.b, keep_both=True)
                self.assertEqual((self.b / (tag + "photo.png")).read_bytes(), b"V2")
                self.assertEqual(git(self.b, "status", "--porcelain"), "")
                self.ok(self.a)

    def cut(self, root, at):
        class Cut(BaseException):
            pass

        def step(phase):
            if phase == at:
                raise Cut
        with self.assertRaises(Cut):
            record_sync.sync(root, safety=test_record_sync.PRIVATE, step=step)

    def both(self, **files):
        for path, raw in files.items():
            (self.a / path).write_bytes(raw)
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "notes")
        self.ok(self.a)
        self.ok(self.b)

    def test_giving_up_a_merge_keeps_what_the_person_staged_since(self):
        self.both(foo=b"a file\n")
        (self.a / "foo").unlink()
        (self.a / "foo").mkdir()
        (self.a / "foo/bar.md").write_bytes(b"in a folder\n")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "folder")
        self.ok(self.a)
        self.cut(self.b, "before_branch")
        (self.b / "foo/bar.md").write_bytes(b"mine\n")
        git(self.b, "add", "foo/bar.md")
        ns.look(self.b)
        self.assertEqual(git(self.b, "show", ":foo/bar.md"), "mine\n")
        self.assertEqual((self.b / "foo/bar.md").read_bytes(), b"mine\n")

    def test_giving_up_a_merge_does_not_bring_back_what_the_person_removed(self):
        self.both(**{"a.md": b"1\n", "b.md": b"1\n"})
        (self.a / "a.md").unlink()
        (self.a / "b.md").write_bytes(b"2\n")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "changes")
        self.ok(self.a)
        self.cut(self.b, "noted")
        git(self.b, "rm", "-q", "a.md")
        (self.b / "b.md").write_bytes(b"mine\n")
        ns.look(self.b)
        self.assertFalse((self.b / "a.md").exists())
        self.assertIn("D  a.md", git(self.b, "status", "--porcelain"))

    @unittest.skipIf(os.name == "nt", "a shell script")
    def test_a_hook_that_changes_the_commit(self):
        hook = self.a / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho formatted > plan.md\necho made > toc.md\ngit add plan.md toc.md\n")
        hook.chmod(0o755)
        (self.a / "plan.md").write_bytes(b"shown\n")
        (self.a / "mine.md").write_bytes(b"staged\n")
        git(self.a, "add", "mine.md")
        files = self.files()
        self.assertEqual(ns.save(self.a, [files["plan.md"]])["status"], "ok")
        self.assertEqual(git(self.a, "status", "--porcelain").splitlines(), ["A  mine.md"])

    @unittest.skipIf(os.name == "nt", "a shell script")
    def test_a_hook_never_pushes_out_what_the_person_staged(self):
        hook = self.a / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nb=$(echo made | git hash-object -w --stdin)\nprintf '100644 blob %s\\tbox\\n' $b | git update-index --index-info\n")
        hook.chmod(0o755)
        (self.a / "box").mkdir()
        (self.a / "box/mine.md").write_bytes(b"staged\n")
        git(self.a, "add", "box/mine.md")
        (self.a / "plan.md").write_bytes(b"shown\n")
        self.assertEqual(ns.save(self.a, [self.files()["plan.md"]])["status"], "ok")
        self.assertIn("box", git(self.a, "ls-tree", "--name-only", "HEAD").splitlines())
        self.assertIn("box/mine.md", git(self.a, "ls-files").splitlines())

    @unittest.skipIf(os.name == "nt", "a shell script")
    def test_a_hook_may_use_a_name_that_the_same_commit_frees(self):
        (self.a / "box").mkdir()
        (self.a / "box/old.md").write_bytes(b"x\n")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "x")
        hook = self.a / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nb=$(echo made | git hash-object -w --stdin)\nprintf '100644 blob %s\\tbox\\n' $b | git update-index --index-info\n")
        hook.chmod(0o755)
        record_sync.commit_exactly(record_sync._Repo(self.a), {"box/old.md": None}, "x")
        self.assertIn("box", git(self.a, "ls-files").splitlines())

    @unittest.skipIf(os.name == "nt", "a shell script")
    def test_a_hook_that_leaves_a_new_file_out(self):
        hook = self.a / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\ngit rm -q --cached --ignore-unmatch keep-out.md\n")
        hook.chmod(0o755)
        for name in ("ok.md", "keep-out.md"):
            (self.a / name).write_bytes(b"x\n")
        self.assertEqual(ns.save(self.a, list(self.files().values()))["status"], "ok")
        self.assertEqual(git(self.a, "status", "--porcelain").splitlines(), ["?? keep-out.md"])

    def test_giving_up_a_merge_never_stages_two_names_that_a_mac_takes_for_one(self):
        self.both(**{"foo.md": b"1\n"})
        git(self.a, "mv", "foo.md", "between.md")
        git(self.a, "mv", "between.md", "FOO.md")
        git(self.a, "commit", "-qm", "rename")
        self.ok(self.a)
        self.cut(self.b, "before_branch")
        (self.b / "FOO.md").write_bytes(b"mine\n")
        git(self.b, "add", "FOO.md")
        ns.look(self.b)
        self.assertEqual([n for n in git(self.b, "ls-files").splitlines() if n.lower() == "foo.md"], ["FOO.md"])
        self.assertEqual((self.b / "FOO.md").read_bytes(), b"mine\n")

    def test_only_what_was_shown_is_committed(self):
        (self.a / "plan.md").write_bytes(b"shown\n")
        real = ns._blobs
        def late(repo, paths, *more):
            done = real(repo, paths, *more)
            if more:
                (self.a / "plan.md").write_bytes(b"never shown\n")
            return done
        shown = self.shown(self.a)
        with patch.object(ns, "_blobs", late):
            self.assertEqual(ns.save(self.a, [shown["plan.md"]])["status"], "ok")
        self.assertEqual(git(self.a, "show", "HEAD:plan.md").strip(), "shown")
        self.assertEqual(self.shown(self.a)["plan.md"]["change"], "edited")

    def test_what_is_staged_survives_a_refusal(self):
        (self.a / "staged.md").write_bytes(b"V1\n")
        (self.a / "other.md").write_bytes(b"other\n")
        git(self.a, "add", "staged.md", "other.md")
        shown = self.shown(self.a)
        (self.a / "staged.md").write_bytes(b"V2\n")
        self.assertEqual(ns.save(self.a, [shown["staged.md"]])["status"], "notes_changed")
        self.assertEqual(git(self.a, "show", ":staged.md").strip(), "V1")
        self.assertEqual(ns.save(self.a, [shown["other.md"]])["status"], "ok")
        self.assertEqual(git(self.a, "show", ":staged.md").strip(), "V1")
        self.assertNotIn("staged.md", git(self.a, "ls-tree", "--name-only", "HEAD"))

    def test_names_that_only_git_can_finish(self):
        for path in ("cached.md", "was-folder/x.md", "was-file"):
            self.note(self.a, path, b"1\n")
        git(self.a, "rm", "-q", "--cached", "cached.md")
        shutil.rmtree(self.a / "was-folder")
        (self.a / "was-folder").write_bytes(b"now a file\n")
        (self.a / "was-file").unlink()
        (self.a / "was-file").mkdir()
        (self.a / "was-file/y.md").write_bytes(b"y\n")
        seen = ns.look(self.a)
        self.assertEqual((seen["files"], seen["left"]), ([], ["cached.md", "was-file", "was-file/y.md", "was-folder", "was-folder/x.md"]))

    @unittest.skipIf(os.name == "nt", "these names and rights do not exist on Windows")
    def test_odd_names_and_unreadable_files(self):
        for name in ('"quoted".md', '"', 'a\\b.md', "line\r", "é ü.md"):
            (self.a / name).write_bytes(b"x\n")
        (self.a / "locked.md").write_bytes(b"x\n")
        (self.a / "locked.md").chmod(0)
        seen = ns.look(self.a)
        self.assertEqual(seen["left"], ["line\r"] + (["locked.md"] if os.getuid() else []))
        picked = [one for one in seen["files"] if one["path"] != "locked.md"]
        self.assertEqual(len(picked), 4)
        self.assertEqual(ns.save(self.a, picked)["status"], "ok")
        self.assertEqual({p for p in git(self.a, "ls-tree", "-z", "--name-only", "HEAD").split("\0") if '"' in p}, {'"quoted".md', '"'})

    def test_many_files(self):
        for i in range(3000):
            (self.a / f"n{i:04}.md").write_bytes(b"word " * 4000)
        start = time.perf_counter()
        seen = ns.look(self.a)
        self.assertEqual(ns.save(self.a, seen["files"])["status"], "ok")
        took = time.perf_counter() - start
        self.assertEqual((len(seen["files"]), seen["more"], ns.look(self.a)["more"]), (300, 2700, 2400))
        self.assertLess(took, 90 if os.name == "nt" else 30)  # 30.2 s was seen on an older laptop busy with other tests
        print(f"[3,000 changed notes: list and save the first 300 in {took:.1f} s]")

    def test_group_of_5095_files_saves_in_one_go(self):
        folder = self.a / "other/files"
        folder.mkdir(parents=True)
        for i in range(5095):
            (folder / f"file {i:04}.bin").write_bytes(b"x")
        started = time.perf_counter()
        view = ns.overview(self.a)
        print(f"[5,095 files grouped in {time.perf_counter() - started:.3f} s including repository commands]")
        group, = view["groups"]
        self.assertEqual((view["total"], group["count"], group["bytes"]), (5095, 5095, 5095))
        self.assertEqual((group["title"], group["reason"], len(group["sample"])), ("other/files", "unknown_folder", 5))
        page = ns.group_files(self.a, group["id"], 100, 1000)
        self.assertEqual((page["total"], len(page["files"]), page["files"][0]), (5095, 200, "other/files/file 0100.bin"))
        self.assertEqual(ns.save_groups(self.a, [group["id"]], view["seen"]), dict(status="ok", saved=5095, skipped=[]))
        self.assertEqual(len(self.committed()), 5095)
        self.assertEqual(ns.overview(self.a)["total"], 0)

    def test_groups_cover_changes_and_skip_blocked_files(self):
        kinds = {
            "safe.md": (b"an ordinary note", "ready"),
            "hidden.md": (b"sshpass -p Synthetic4321 ssh demo", "secret"),
            "unchecked.md": (b"", "unchecked"),
            "huge.bin": (b"", "too_large"),
            "_tools/aikb-search/.venv/bin/env": (b"x", "tool_files"),
            "_tools/aikb-search/aikb_index.db-wal": (b"x", "tool_files"),
            "_tools/aikb-search/index.log": (b"x", "tool_files"),
            "folder/__pycache__/module.pyc": (b"x", "tool_files"),
            "folder/.pytest_cache/content": (b"x", "tool_files"),
            "folder/library/index.log": (b"x", "unknown_folder"),
            "data.bin": (b"sshpass -p Synthetic4321", "unknown_folder"),
        }
        for path, (raw, _) in kinds.items():
            file = self.a / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(raw)
        for path, size in (("unchecked.md", ns.LARGE + 1), ("huge.bin", ns.LARGE_FILE + 1)):
            with (self.a / path).open("r+b") as stream:
                stream.truncate(size)
        self.assertFalse(any(pattern.search(kinds["hidden.md"][0].decode()) for _, pattern in ns.SECRET_PATTERNS))
        (self.a / "notes.md").unlink()
        (self.a / "half.md").write_text("staged")
        git(self.a, "add", "half.md")
        (self.a / "half.md").write_text("edited too")
        expected = {path: reason for path, (_, reason) in kinds.items()} | {"notes.md": "removed", "half.md": "git_only"}
        for i in range(25):
            name = f"note {i:02}.md"
            (self.a / name).write_text("ordinary words")
            expected[name] = "ready"
        with patch.object(ns.app_settings, "read", return_value={"secret_check": "off"}):
            off = ns.overview(self.a)
            reasons = {path: group["reason"] for group in off["groups"]
                       for path in ns.group_files(self.a, group["id"])["files"]}
            self.assertEqual(reasons, expected | {"hidden.md": "ready"})
        with patch.object(ns.app_settings, "read", return_value={"secret_check": "refuse"}):
            view = ns.overview(self.a)
            self.assertEqual(sum(g["count"] for g in view["groups"]), view["total"])
            self.assertEqual(sum(sum(g["changes"].values()) for g in view["groups"]), view["total"])
            pairs = [(path, group["reason"]) for group in view["groups"]
                     for path in ns.group_files(self.a, group["id"])["files"]]
            self.assertEqual(len(pairs), len(dict(pairs)))
            self.assertEqual(dict(pairs), expected)
            chosen = [g["id"] for g in view["groups"] if g["reason"] != "unchecked"]
            result = ns.save_groups(self.a, chosen, view["seen"])
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual({one["path"] for one in result["skipped"]}, {"half.md", "huge.bin", "hidden.md", "data.bin"})
            self.assertIn("safe.md", self.committed())
            self.assertIn("note 24.md", self.committed())
            self.assertNotIn("hidden.md", self.committed())

    def test_seen_refuses_a_changed_group(self):
        (self.a / "first.md").write_text("first")
        view = ns.overview(self.a)
        group, = view["groups"]
        (self.a / "first.md").write_text("a different version")
        self.assertEqual(ns.save_groups(self.a, [group["id"]], view["seen"])["status"], "notes_changed")
        self.assertNotIn("first.md", self.committed())

    @unittest.skipIf(os.name == "nt", "some names are not valid on Windows")
    def test_group_save_and_never_sync_with_odd_names(self):
        names = [':(literal).md', 'has space.md', '"quotes".md', '#hash.md', '!bang.md', 'a*b?.md',
                 '[brackets].md', 'end space.md ', '-dash.md', 'é.md', 'a\\b.md']
        for name in names:
            (self.a / name).write_bytes(b"ordinary words")
        view = ns.overview(self.a)
        self.assertEqual(ns.save_groups(self.a, list(view["seen"]), view["seen"])["saved"], len(names))
        self.assertTrue(set(names) <= set(git(self.a, "ls-tree", "-rz", "--name-only", "HEAD").split("\0")))
        (self.a / "local").mkdir()
        local = ["local/" + name for name in names]
        for name in local:
            (self.a / name).write_bytes(b"ordinary words")
        view = ns.overview(self.a)
        excluded = ns.never_sync(self.a, paths=["notes.md", "new\nline"], group_ids=list(view["seen"]), seen=view["seen"])
        self.assertEqual({one["reason"] for one in excluded["skipped"]}, {"tracked", "invalid"})
        self.assertEqual(len(excluded["patterns"]), len(names))
        self.assertEqual(ns.never_synced(self.a)["count"], len(local))
        self.assertEqual((ns.overview(self.a)["total"], ns.overview(self.a)["never_count"]), (0, len(local)))
        self.assertEqual(ns.sync_again(self.a, excluded["patterns"])["patterns"], excluded["patterns"])
        self.assertEqual(ns.overview(self.a)["total"], len(local))

    @unittest.skipIf(os.name == "nt" or not getattr(os, "getuid", lambda: 0)(), "requires Unix file permissions")
    def test_unreadable_file_does_not_block_its_group(self):
        (self.a / "readable.bin").write_bytes(b"ordinary")
        unreadable = self.a / "unreadable.bin"
        unreadable.write_bytes(b"ordinary")
        unreadable.chmod(0)
        try:
            view = ns.overview(self.a)
            self.assertEqual(len(view["groups"]), 1)
            saved = ns.save_groups(self.a, list(view["seen"]), view["seen"])
            self.assertEqual(saved, dict(status="ok", saved=1, skipped=[dict(path="unreadable.bin", reason="unreadable")]))
            self.assertEqual(self.committed(), {"readable.bin"})
        finally:
            unreadable.chmod(0o600)

    @unittest.skipIf(os.name == "nt", "links need a right on Windows")
    def test_a_folder_with_a_key_in_it_syncs_without_the_key(self):
        folder = self.a / "projects/shop"
        folder.mkdir(parents=True)
        (folder / "logo.svg").write_text("<svg/>")
        (folder / "deploy.env").write_text("sshpass -p Synthetic4321 ssh demo")
        view = ns.overview(self.a)
        group, = view["groups"]
        self.assertEqual(ns.save_groups(self.a, [group["id"]], view["seen"]), dict(
            status="ok", saved=1, skipped=[dict(path="projects/shop/deploy.env", reason="secret")]))
        view = ns.overview(self.a)
        group, = view["groups"]
        self.assertEqual(ns.save_groups(self.a, [group["id"]], view["seen"], ["projects/shop/deploy.env"])["saved"], 1)

    def test_downloaded_program_parts_are_apart_from_the_tool_itself(self):
        tool = self.a / "_tools/transcript"
        for name in ("env/pyvenv.cfg", "env/lib/python3/site-packages/a/README.md", "env/lib/b.py", "node_modules/c/index.js"):
            (tool / name).parent.mkdir(parents=True, exist_ok=True)
            (tool / name).write_text("x")
        if os.name != "nt":
            (tool / "env/python").symlink_to("/usr/bin/python3")
        (tool / "get.py").write_text("print()")
        view = ns.overview(self.a)
        groups = {one["reason"]: one for one in view["groups"]}
        self.assertEqual({r: (g["title"], g["count"]) for r, g in groups.items()},
                         {"tool_files": ("_tools/transcript", 4 if os.name == "nt" else 5), "unknown_folder": ("_tools/transcript", 1)})
        self.assertEqual(ns.never_sync(self.a, group_ids=[groups["tool_files"]["id"]], seen=view["seen"])["patterns"],
                         ["/_tools/transcript/env/", "/_tools/transcript/node_modules/"])
        left, = ns.overview(self.a)["groups"]
        self.assertEqual(left["sample"], ["_tools/transcript/get.py"])

    def test_notes_that_a_rule_leaves_out_are_told(self):
        (self.a / ".gitignore").write_text("private/\n")
        for name in ("private/diary.md", "work/mine.md", "work/kept.md"):
            (self.a / name).parent.mkdir(exist_ok=True)
            (self.a / name).write_text("text")
        ns.never_sync(self.a, ["work/mine.md"])
        view = ns.overview(self.a)
        self.assertEqual((view["left_out"], view["left_out_sample"], view["never_count"]), (1, ["private/diary.md"], 1))

    def test_never_sync_groups_use_seen_and_exact_paths(self):
        folder = self.a / "work/video/raw"
        folder.mkdir(parents=True)
        (folder / "one.mov").write_bytes(b"x")
        view = ns.overview(self.a)
        (folder / "two.mov").write_bytes(b"x")
        self.assertEqual(ns.never_sync(self.a, group_ids=list(view["seen"]), seen=view["seen"])["status"], "notes_changed")
        view = ns.overview(self.a)
        result = ns.never_sync(self.a, group_ids=list(view["seen"]), seen=view["seen"])
        self.assertEqual(result["patterns"], ["/work/video/raw/one.mov", "/work/video/raw/two.mov"])
        (folder / "notes.md").write_text("still visible")
        self.assertEqual(ns.overview(self.a)["total"], 1)
        self.assertEqual(ns.never_sync(self.a, ["work/video/"])["patterns"], ["/work/video/"])

    def test_tool_group_only_hides_the_program_folder(self):
        folder = self.a / "work/project/node_modules/library"
        folder.mkdir(parents=True)
        (folder / "README.md").write_text("tool documentation")
        view = ns.overview(self.a)
        result = ns.never_sync(self.a, group_ids=list(view["seen"]), seen=view["seen"])
        self.assertEqual(result["patterns"], ["/work/project/node_modules/"])
        (folder.parents[1] / "notes.md").write_text("my own notes")
        self.assertEqual(ns.overview(self.a)["total"], 1)

    def test_exclude_lock_recovers_and_git_path_accepts_crlf(self):
        repo = record_sync._Repo(self.a)
        exclude = self.a / ".git/info/exclude"
        exclude.with_suffix(".lock").touch()
        (self.a / "local.md").write_text("local")
        original = record_sync._Repo.out

        def crlf(repo, *args, **kwargs):
            output = original(repo, *args, **kwargs)
            return output.replace(b"\n", b"\r\n") if args == ("rev-parse", "--git-path", "info/exclude") else output

        with patch.object(record_sync._Repo, "out", crlf):
            self.assertEqual(ns.never_sync(self.a, ["local.md"])["patterns"], ["/local.md"])
        self.assertIn(b"/local.md", exclude.read_bytes())

    def test_undo_only_removes_rules_added_by_this_action(self):
        for name in ("first.md", "second.md"):
            (self.a / name).write_text(name)
        ns.never_sync(self.a, ["first.md"])
        choice = ns.never_sync(self.a, ["first.md", "second.md"])
        self.assertEqual(choice["patterns"], ["/second.md"])
        ns.sync_again(self.a, choice["patterns"])
        self.assertEqual(ns.never_synced(self.a)["patterns"], ["/first.md"])

    def test_never_sync_refuses_an_exclude_link(self):
        exclude = self.a / ".git/info/exclude"
        target = self.base / "foreign-exclude"
        exclude.rename(target)
        before = target.read_bytes()
        exclude.symlink_to(target)
        (self.a / "local.md").write_text("private")
        self.assertEqual(ns.never_sync(self.a, ["local.md"])["status"], "never_link")
        self.assertEqual(ns.sync_again(self.a, ["/local.md"])["status"], "never_link")
        self.assertEqual(target.read_bytes(), before)
        self.assertTrue(exclude.is_symlink())

    def test_never_sync_preserves_foreign_lines_and_checks_overrides(self):
        exclude = self.a / ".git/info/exclude"
        foreign = b"# another program\r\noutside/\r\n# no final newline"
        exclude.write_bytes(foreign)
        (self.a / ".gitignore").write_text("!blocked.md\n")
        for name in ("diary.md", "blocked.md"):
            (self.a / name).write_text("private")
        result = ns.never_sync(self.a, ["diary.md", "blocked.md"])
        self.assertEqual(result["patterns"], ["/diary.md"])
        self.assertEqual([(one["path"], one["reason"]) for one in result["skipped"]], [("blocked.md", "overridden")])
        self.assertEqual(exclude.read_bytes(), b"# AIKB: never sync, start\r\n/diary.md\r\n# AIKB: never sync, end\r\n" + foreign)
        ns.sync_again(self.a, result["patterns"])
        self.assertEqual(exclude.read_bytes(), foreign)

    def test_never_synced_note_stays_local_when_the_other_copy_adds_it(self):
        (self.a / "private").mkdir()
        note = self.a / "private/diary.md"
        note.write_text("peculiar aardvark")
        result = ns.never_sync(self.a, ["private/"])
        self.assertEqual(result["patterns"], ["/private/"])
        self.assertEqual(ns.never_synced(self.a)["count"], 1)
        query = "peculiar aardvark"
        listed = note_list._all(self.a)
        self.assertEqual([row[0] for row in note_list._holding(self.a, listed, query)], ["private/diary.md"])
        found = legacy_markdown.search(self.a, {"format_version": 3}, query, [], domains={"private"},
                                       domain=None, project=None, projects=None)
        self.assertEqual([one["target_file"] for one in found], ["private/diary.md"])
        self.note(self.b, "private/diary.md", b"the other copy")
        self.ok(self.b)
        self.assertNotEqual(self.sync(self.a)["status"], "synced")
        self.assertEqual(note.read_text(), query)
        ns.sync_again(self.a, result["patterns"])
        view = ns.overview(self.a)
        self.assertEqual((view["total"], view["never_count"]), (1, 0))

    def test_a_save_cut_short_can_be_done_again(self):
        self.note(self.a, "old.md", b"old\n")
        real = record_sync._Repo.run
        for cut_at in range(1, 40):
            (self.a / "plan.md").write_text(str(cut_at))
            (self.a / "old.md").unlink(missing_ok=True) if cut_at % 2 else (self.a / "old.md").write_text(str(cut_at))
            (self.a / "staged.txt").write_text(str(cut_at))
            git(self.a, "add", "staged.txt")
            count = [0]
            def run(repo, *args, **more):
                count[0] += 1
                if count[0] == cut_at:
                    raise KeyboardInterrupt
                return real(repo, *args, **more)
            chosen = [one for path, one in self.shown(self.a).items() if path != "staged.txt"]
            with patch.object(record_sync._Repo, "run", run):
                try:
                    done = ns.save(self.a, chosen)
                    self.assertEqual(done["status"], "ok")
                    break
                except KeyboardInterrupt:
                    pass
            again = [one for path, one in self.shown(self.a).items() if path != "staged.txt"]
            self.assertEqual(ns.save(self.a, again)["status"], "ok")
            self.assertEqual(git(self.a, "show", "HEAD:plan.md").strip(), str(cut_at))
            self.assertEqual(set(self.shown(self.a)), {"staged.txt"})
            self.assertEqual(git(self.a, "show", ":staged.txt").strip(), str(cut_at))
        self.assertGreater(cut_at, 8)

    def test_a_hook_that_refuses(self):
        if os.name == "nt":
            self.skipTest("shell hook")
        hook = self.a / ".git/hooks/pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        (self.a / "new.md").write_bytes(b"x\n")
        self.assertEqual(ns.save(self.a, list(self.files().values()))["status"], "commit_refused")
        self.assertEqual(git(self.a, "status", "--porcelain").strip(), "?? new.md")


for name in [n for n in dir(Folders) if n.startswith("test_")]:
    setattr(Notes, name, None)
del Folders  # or its own tests would run here again

if __name__ == "__main__":
    unittest.main()
