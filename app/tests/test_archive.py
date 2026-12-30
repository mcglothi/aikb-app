"""Tests for format 3 workspace archive: create, inspect, and restore."""
from __future__ import annotations

import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import zipfile

from aikb_app import archive, memory_store
from aikb_app.storage import Store, ledger
from aikb_app.storage.records import candidate, encode, file_name, new_id


def _make_format3_workspace(ws: Path, *, app_ws_id: str = "test-ws") -> Store:
    ws.mkdir(parents=True, exist_ok=True)
    store = Store.create(ws, memory_store.local_dir(ws))
    meta_dir = ws / ".aikb"
    meta_dir.mkdir(exist_ok=True)
    (meta_dir / "workspace.json").write_text(
        json.dumps({"format": "aikb.workspace/2", "format_version": 3, "workspace_id": app_ws_id}, indent=2) + "\n",
        encoding="utf-8",
    )
    return store


def _rewrite_zip(src: Path, dst: Path, transform) -> None:
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            out = transform(info, data)
            if out is not None:
                zout.writestr(out[0], out[1])


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.app_home = self.root / "app-home"
        env = patch.dict(os.environ, {"AIKB_APP_HOME": str(self.app_home)})
        env.start()
        self.addCleanup(env.stop)
        self.ws = self.root / "workspace"
        self.store = _make_format3_workspace(self.ws)

    def _fresh_app_home(self, name: str = "restored-home"):
        return patch.dict(os.environ, {"AIKB_APP_HOME": str(self.root / name)})

    def _write_note(self, rel: str, content: bytes | str) -> Path:
        p = archive._fs_path(self.ws / rel)
        archive._fs_path((self.ws / rel).parent).mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            p.write_text(content, encoding="utf-8")
        else:
            p.write_bytes(content)
        return p

    def _child(self, code: str, *args: str) -> subprocess.Popen:
        env = {**os.environ, "AIKB_APP_HOME": str(self.app_home)}
        return subprocess.Popen(
            [sys.executable, "-B", "-c", code, *args],
            cwd=Path(__file__).resolve().parents[1],
            env=env,
        )

    # ---------------- Round trip, user cases, exclusions, left_out ----------------

    @unittest.skipIf(os.name == "nt", "Windows can't make such names")
    def test_a_name_another_system_could_mistake_does_not_stop_the_backup(self):
        self._write_note("work/a.md", b"a")
        self._write_note("GIT~1/b.md", b"b")
        self._write_note(".aikb./c.md", b"c")
        dest = self.root / "odd.zip"
        created = archive.create(self.ws, dest)
        self.assertEqual({(x["path"], x["reason"]) for x in created["left_out"]}, {("GIT~1", "own_name"), (".aikb.", "own_name")})
        archive.restore(dest, self.root / "odd")
        self.assertTrue((self.root / "odd/work/a.md").exists())

    def test_round_trip_user_cases_unicode_and_exclusions(self):
        repeated_2mb = ("Repeated note line for backup test.\n" * 60_000).encode("utf-8")
        self.assertGreater(len(repeated_2mb), 2 * 1024 * 1024)
        note_bytes = {
            "personal/notes.md": b"# Personal\r\nLine 1\r\nLine 2\r\n",
            "draft-letter.md": b"Dear friend,\nStill drafting.\n",
            "work/prepared-remarks.md": b"# Opening remarks\n",
            "inbox/item.md": b"User inbox note\n",
            "inbox/nested/p2.json": b'{"user":true}',
            "projects/data.db": b"SQLite format 3\x00user database",
            "What next.md" if os.name == "nt" else "What next?.md": b"# What next?\n",
            "notes/repeated-2mb.md": repeated_2mb,
            "日本語/メモ.md": "会議のメモ：東京チーム\n".encode("utf-8"),
            "données/café.md": "Résumé des notes\n".encode("utf-8"),
            "заметки/привет.md": "Привет мир\n".encode("utf-8"),
            ".gitattributes": b"*.aikb-record -text\n*.md text eol=lf\n",
        }
        for rel, raw in note_bytes.items():
            self._write_note(rel, raw)

        # Excluded: .git, .aikb/* except workspace.json, OS junk, links
        subprocess.run(["git", "init", "-q"], cwd=self.ws, check=True)
        (self.ws / ".aikb" / "grants.json").write_text('{"format":"aikb.grants/1"}', encoding="utf-8")
        (self.ws / ".aikb" / "inbox").mkdir()
        (self.ws / ".aikb" / "inbox" / "p1.json").write_text('{"secret":"pending"}', encoding="utf-8")
        (self.ws / ".DS_Store").write_bytes(b"mac junk")
        (self.ws / "work" / "Thumbs.db").write_bytes(b"win junk")
        (self.ws / "work" / "desktop.ini").write_bytes(b"win ini")

        outside_file = self.root / "outside-secret.txt"
        outside_file.write_text("TOP SECRET", encoding="utf-8")
        outside_dir = self.root / "outside-dir"
        outside_dir.mkdir()
        (outside_dir / "escape.md").write_text("ESCAPED", encoding="utf-8")
        os.symlink(outside_file, self.ws / "outside-link.md")
        os.symlink(outside_dir, self.ws / "outside-dir-link")

        # Memories: kept, edited, deleted, rejected
        ws_id = memory_store._workspace_id(self.ws)
        memory_store.add(self.ws, "work", "Editor: neovim (日本語)")
        m_edit = memory_store.add(self.ws, "work", "Drink: tea")
        memory_store.replace(self.ws, m_edit, "Drink: espresso")
        m_del = memory_store.add(self.ws, "personal", "Secret temporary note to delete")
        self.store.save(self.store.make(dict(
            kind="delete", memory=m_del, scope="personal", parents=self.store.tip(m_del)
        )))
        rej_text = "Never store this rejected suggestion"
        self.store.save(self.store.make(dict(kind="reject", candidate=candidate(ws_id, "work", rej_text))))

        arc = self.root / "backup.aikb-archive"
        created = archive.create(self.ws, arc)
        self.assertTrue(created["complete"])
        self.assertEqual(created["workspace_id"], ws_id)
        self.assertEqual(created["notes_count"], len(note_bytes))
        self.assertGreaterEqual(created["records_count"], 5)
        self.assertEqual(
            {(x["path"], x["reason"]) for x in created["left_out"]},
            {("outside-link.md", "link"), ("outside-dir-link", "link")},
        )

        with self.assertRaises(FileExistsError):
            archive.create(self.ws, arc)

        info = archive.inspect(arc)
        self.assertTrue(info["ok"])
        self.assertTrue(info["complete"])
        self.assertEqual(info["workspace_id"], ws_id)
        self.assertEqual(info["notes_count"], len(note_bytes))
        self.assertEqual(info["records_count"], created["records_count"])
        self.assertEqual(info["problems"], [])

        restored_ws = self.root / "restored-missing"
        res = archive.restore(arc, restored_ws)
        self.assertTrue(res["complete"])
        self.assertEqual(res["notes_restored"], len(note_bytes))
        self.assertEqual(res["skipped_notes"], [])
        self.assertEqual(res["damaged_records"], [])
        self.assertEqual(res["renamed"], [])

        for rel, raw in note_bytes.items():
            self.assertEqual((restored_ws / rel).read_bytes(), raw)
        self.assertEqual(
            (restored_ws / ".aikb" / "workspace.json").read_bytes(),
            (self.ws / ".aikb" / "workspace.json").read_bytes(),
        )
        for absent in (".git", ".aikb/grants.json", ".aikb/inbox", ".DS_Store", "work/Thumbs.db", "work/desktop.ini", "outside-link.md", "outside-dir-link"):
            self.assertFalse(os.path.lexists(restored_ws / absent))

        with self._fresh_app_home("device-2"):
            work_res = memory_store.recall(restored_ws, {"work"})
            self.assertTrue(work_res["complete"])
            self.assertEqual({m["value"] for m in work_res["memories"]}, {"Editor: neovim (日本語)", "Drink: espresso"})
            self.assertEqual(memory_store.recall(restored_ws, {"personal"})["memories"], [])
            self.assertEqual(len(memory_store.details(restored_ws, m_edit)["history"]), 2)
            self.assertTrue(memory_store._store(restored_ws).contains_rejected(rej_text, "work"))

        empty_dir = self.root / "restored-empty"
        empty_dir.mkdir()
        self.assertEqual(archive.restore(arc, empty_dir)["notes_restored"], len(note_bytes))

        non_empty = self.root / "non-empty"
        non_empty.mkdir()
        (non_empty / "existing.txt").write_text("keep", encoding="utf-8")
        with self.assertRaises(archive.ArchiveError):
            archive.restore(arc, non_empty)
        self.assertEqual((non_empty / "existing.txt").read_text(encoding="utf-8"), "keep")

    def test_unreadable_file_and_dir_do_not_stop_backup_and_mark_incomplete(self):
        if os.name == "nt" or os.geteuid() == 0:
            self.skipTest("POSIX non-root chmod test")
        self._write_note("work/good.md", "good content\n")
        bad_file = self._write_note("work/locked.md", "secret\n")
        bad_dir = self.ws / "locked-dir"
        bad_dir.mkdir()
        (bad_dir / "inside.md").write_text("hidden\n", encoding="utf-8")
        os.chmod(bad_file, 0)
        os.chmod(bad_dir, 0)
        self.addCleanup(lambda: (os.chmod(bad_file, 0o644), os.chmod(bad_dir, 0o755)))
        memory_store.add(self.ws, "work", "still backed up")

        arc = self.root / "incomplete.zip"
        created = archive.create(self.ws, arc)
        self.assertFalse(created["complete"])
        self.assertEqual(created["notes_count"], 2)  # good.md + .gitattributes
        left = {(x["path"], x["reason"]) for x in created["left_out"]}
        self.assertIn(("work/locked.md", "unreadable"), left)
        self.assertIn(("locked-dir", "unreadable"), left)

        info = archive.inspect(arc)
        self.assertTrue(info["ok"])
        self.assertFalse(info["complete"])
        self.assertEqual(len(info["left_out"]), 2)

        dest = self.root / "restored-incomplete"
        res = archive.restore(arc, dest)
        self.assertFalse(res["complete"])
        self.assertEqual((dest / "work" / "good.md").read_text(encoding="utf-8"), "good content\n")
        self.assertFalse((dest / "work" / "locked.md").exists())

    # ---------------- 150 MB sparse file ----------------

    def test_large_150mb_sparse_file_streams(self):
        size = 150 * 1024 * 1024
        sparse = self.ws / "media" / "big.bin"
        sparse.parent.mkdir(parents=True, exist_ok=True)
        with open(sparse, "wb") as f:
            f.write(b"HEAD")
            f.seek(size - 4)
            f.write(b"TAIL")
        memory_store.add(self.ws, "work", "has large file")

        arc = self.root / "sparse-150mb.zip"
        created = archive.create(self.ws, arc)
        self.assertEqual(created["notes_count"], 2)  # big.bin + .gitattributes
        self.assertTrue(archive.inspect(arc)["ok"])

        dest = self.root / "restored-sparse"
        res = archive.restore(arc, dest)
        self.assertEqual(res["notes_restored"], 2)
        restored_file = dest / "media" / "big.bin"
        self.assertEqual(restored_file.stat().st_size, size)
        with open(restored_file, "rb") as f:
            self.assertEqual(f.read(4), b"HEAD")
            f.seek(size - 4)
            self.assertEqual(f.read(4), b"TAIL")

    # ---------------- Cross-OS names in both directions ----------------

    def test_cross_os_names_both_directions_simulating_windows(self):
        if os.name == "nt":
            self.skipTest("POSIX source names with ? : \\")
        # Direction 1: Mac/Linux -> Windows (simulated) and Mac/Linux -> Mac/Linux
        files = {
            "What next?.md": b"question",
            "work/a:b.md": b"colon",
            "work/a\\b.md": b"backslash",
            "work/a%5Cb.md": b"literal-percent",
            "work/CON.md": b"reserved",
            "work/note.": b"trailing-dot",
            "work/note": b"plain-note",
            "work/trail ": b"trailing-space",
            'work/a<b|c>d*e"f.md': b"bad-chars",
        }
        for rel, raw in files.items():
            self._write_note(rel, raw)
        memory_store.add(self.ws, "work", "cross-os")

        arc = self.root / "cross-os.zip"
        created = archive.create(self.ws, arc)
        self.assertEqual(created["notes_count"], len(files) + 1)  # + .gitattributes

        # Raw zip entry names must never contain raw ':' or '\'
        with zipfile.ZipFile(arc, "r") as zf:
            names = zf.namelist()
            for n in names:
                self.assertNotIn(":", n)
                self.assertNotIn("\\", n)
            self.assertIn("files/work/a%3Ab.md", names)
            self.assertIn("files/work/a%5Cb.md", names)
            self.assertIn("files/work/a%255Cb.md", names)

        # Restore on Mac/Linux: exact original names preserved
        dest_posix = self.root / "restored-posix"
        res_posix = archive.restore(arc, dest_posix)
        self.assertEqual(res_posix["renamed"], [])
        for rel, raw in files.items():
            self.assertEqual((dest_posix / rel).read_bytes(), raw)

        # Restore with simulated Windows rules: invalid/colliding names safe-renamed and reported
        dest_win = self.root / "restored-win"
        with patch.object(archive, "_is_windows", return_value=True):
            res_win = archive.restore(arc, dest_win)
        self.assertEqual(res_win["notes_restored"], len(files) + 1)
        renamed_map = {r["old"]: r["new"] for r in res_win["renamed"]}
        for must_rename in ("What next?.md", "work/a:b.md", "work/a\\b.md", "work/CON.md", "work/note.", "work/trail ", 'work/a<b|c>d*e"f.md'):
            self.assertIn(must_rename, renamed_map)
        for rel, raw in files.items():
            target_rel = renamed_map.get(rel, rel)
            for part in target_rel.split("/"):
                self.assertFalse(any(c in '<>:"|?*\\' for c in part), target_rel)
                self.assertNotIn(part[-1], (" ", "."), target_rel)
                self.assertNotIn(part.split(".", 1)[0].rstrip(" ").lower(), archive._RESERVED, target_rel)
            self.assertEqual((dest_win / target_rel).read_bytes(), raw)

        # Direction 2: Windows (simulated) -> Mac/Linux
        arc_from_win = self.root / "from-win.zip"
        with self._fresh_app_home("win-origin-home"), patch.object(archive, "_is_windows", return_value=True):
            archive.create(dest_win, arc_from_win)
        dest_back_posix = self.root / "back-to-posix"
        res_back = archive.restore(arc_from_win, dest_back_posix)
        self.assertEqual(res_back["renamed"], [])
        self.assertEqual(res_back["notes_restored"], len(files) + 1)
        self.assertEqual((dest_back_posix / "work/a%5Cb.md").read_bytes(), b"literal-percent")

        # Case & Unicode collisions from a case-sensitive archive restored onto Windows/macOS
        coll_arc = self.root / "linux-collisions.zip"
        with zipfile.ZipFile(arc, "r") as zin:
            man = json.loads(zin.read("archive-manifest.json"))
        extra_files = {
            "work/Case.md": b"upper",
            "work/case.md": b"lower",
            "work/caf\u00e9.md": b"nfc",
            "work/cafe\u0301.md": b"nfd",
        }
        import hashlib
        for rel, raw in extra_files.items():
            man["notes"][rel] = {"sha256": hashlib.sha256(raw).hexdigest(), "size": len(raw)}
        _rewrite_zip(
            arc, coll_arc,
            lambda info, data: (info.filename, (json.dumps(man, sort_keys=True, indent=2) + "\n").encode("utf-8"))
            if info.filename == "archive-manifest.json" else (info.filename, data),
        )
        with zipfile.ZipFile(coll_arc, "a", compression=zipfile.ZIP_DEFLATED) as zf:
            for rel, raw in extra_files.items():
                zf.writestr(f"files/{archive._encode_rel(rel)}", raw)

        dest_coll = self.root / "restored-coll-win"
        with patch.object(archive, "_is_windows", return_value=True):
            res_coll = archive.restore(coll_arc, dest_coll)
        coll_renamed = {r["old"]: r["new"] for r in res_coll["renamed"]}
        self.assertTrue("work/case.md" in coll_renamed or "work/Case.md" in coll_renamed)
        self.assertEqual((dest_coll / coll_renamed.get("work/Case.md", "work/Case.md")).read_bytes(), b"upper")
        self.assertEqual((dest_coll / coll_renamed.get("work/case.md", "work/case.md")).read_bytes(), b"lower")

    # ---------------- Concurrent save, note edit, sync ----------------

    def test_note_edit_during_backup_raises_clear_error(self):
        note = self._write_note("work/live.md", "v1\n")
        arc = self.root / "during-edit.zip"
        with self.assertRaises(archive.WorkspaceChangedError):
            archive.create(self.ws, arc, step=lambda p: note.write_text("v2\n", encoding="utf-8") if p == "records_backed_up" else None)
        self.assertFalse(arc.exists())

    def test_direct_record_save_during_backup_raises_clear_error(self):
        self._write_note("work/a.md", "hello\n")
        arc = self.root / "during-save.zip"
        with self.assertRaises(archive.WorkspaceChangedError):
            archive.create(
                self.ws, arc,
                step=lambda p: self.store.save(self.store.make(dict(kind="add", memory=new_id(), scope="work", value="concurrent")))
                if p == "records_backed_up" else None,
            )
        self.assertFalse(arc.exists())

    def test_concurrent_memory_store_save_serializes_cleanly(self):
        self._write_note("work/a.md", "hello\n")
        memory_store.add(self.ws, "work", "before")
        arc = self.root / "concurrent-save.zip"
        started, errors = threading.Event(), []

        def background_save():
            started.wait(timeout=5)
            try:
                memory_store.add(self.ws, "work", "after")
            except Exception as exc:
                errors.append(exc)

        t = threading.Thread(target=background_save)
        t.start()
        archive.create(self.ws, arc, step=lambda p: (started.set(), time.sleep(0.05)) if p == "before_backup" else None)
        t.join(timeout=10)
        self.assertEqual(errors, [])
        restored = self.root / "concurrent-restored"
        archive.restore(arc, restored)
        with self._fresh_app_home("concurrent-home"):
            self.assertEqual({m["value"] for m in memory_store.recall(restored, {"work"})["memories"]}, {"before"})
        self.assertEqual({m["value"] for m in memory_store.recall(self.ws, {"work"})["memories"]}, {"before", "after"})

    def test_sync_in_progress_during_backup_raises_clear_error(self):
        self._write_note("work/a.md", "hello\n")
        (self.ws / ".git").mkdir()
        arc = self.root / "during-sync.zip"
        (self.ws / ".git" / "MERGE_HEAD").write_text("0" * 40 + "\n", encoding="utf-8")
        with self.assertRaises(archive.WorkspaceChangedError):
            archive.create(self.ws, arc)
        (self.ws / ".git" / "MERGE_HEAD").unlink()

        with self.assertRaises(archive.WorkspaceChangedError):
            archive.create(
                self.ws, arc,
                step=lambda p: (self.ws / ".git" / "index.lock").write_bytes(b"") if p == "records_backed_up" else None,
            )
        self.assertFalse(arc.exists())

    # ---------------- Crash at each step ----------------

    def test_crash_at_each_create_step(self):
        self._write_note("work/doc.md", "content\n")
        memory_store.add(self.ws, "work", "remember me")
        for phase in ("before_backup", "records_backed_up", "archive_written", "stability_checked", "verified", "before_rename"):
            with self.subTest(phase=phase):
                arc = self.root / f"crash-create-{phase}.zip"
                proc = self._child(
                    "import os, sys; from aikb_app import archive; "
                    "archive.create(sys.argv[1], sys.argv[2], step=lambda p: os._exit(41) if p == sys.argv[3] else None)",
                    str(self.ws), str(arc), phase,
                )
                self.assertEqual(proc.wait(timeout=15), 41)
                self.assertFalse(arc.exists())
                self.assertEqual(archive.create(self.ws, arc)["notes_count"], 2)
                self.assertTrue(archive.inspect(arc)["ok"])

    def test_crash_at_each_restore_step_and_retry(self):
        self._write_note("work/doc.md", "content\n")
        memory_store.add(self.ws, "work", "remember me")
        arc = self.root / "for-restore-crash.zip"
        archive.create(self.ws, arc)
        for phase in ("before_verify", "verified", "stage_created", "notes_extracted", "records_restored", "before_publish", "target_removed"):
            with self.subTest(phase=phase):
                target = self.root / f"crash-restore-{phase}"
                target.mkdir()
                proc = self._child(
                    "import os, sys; from aikb_app import archive; "
                    "archive.restore(sys.argv[1], sys.argv[2], step=lambda p: os._exit(41) if p == sys.argv[3] else None)",
                    str(arc), str(target), phase,
                )
                self.assertEqual(proc.wait(timeout=15), 41)
                if target.exists():
                    self.assertEqual(list(target.iterdir()), [])
                res = archive.restore(arc, target)
                self.assertEqual(res["notes_restored"], 2)
                self.assertEqual((target / "work" / "doc.md").read_text(encoding="utf-8"), "content\n")
                self.assertEqual([p for p in self.root.iterdir() if p.name.startswith(f".{target.name}.aikb-restore-")], [])

    # ---------------- Full disk ----------------

    def test_full_disk_during_create_and_restore(self):
        self._write_note("work/doc.md", "x" * 10_000)
        memory_store.add(self.ws, "work", "disk test")
        arc = self.root / "disk-full.zip"

        with patch.object(shutil, "disk_usage", return_value=shutil._ntuple_diskusage(1000, 1000, 0)):
            with self.assertRaises(OSError) as ctx:
                archive.create(self.ws, arc)
            self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertFalse(arc.exists())

        def fail_enospc(phase: str):
            if phase == "records_backed_up":
                raise OSError(errno.ENOSPC, "No space left on device")

        with self.assertRaises(OSError) as ctx:
            archive.create(self.ws, arc, step=fail_enospc)
        self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertFalse(arc.exists())

        archive.create(self.ws, arc)
        dest = self.root / "restore-full"
        with patch.object(shutil, "disk_usage", return_value=shutil._ntuple_diskusage(1000, 1000, 10)):
            with self.assertRaises(OSError) as ctx:
                archive.restore(arc, dest)
            self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertFalse(dest.exists())

        with self.assertRaises(OSError) as ctx:
            archive.restore(arc, dest, step=lambda p: (_ for _ in ()).throw(OSError(errno.ENOSPC, "No space")) if p == "notes_extracted" else None)
        self.assertEqual(ctx.exception.errno, errno.ENOSPC)
        self.assertFalse(dest.exists())

    # ---------------- Hostile archives ----------------

    def _base_archive(self) -> Path:
        self._write_note("work/ok.md", "ok\n")
        memory_store.add(self.ws, "work", "safe")
        base = self.root / "base.zip"
        archive.create(self.ws, base)
        return base

    def _assert_hostile_rejected(self, hostile: Path, expected_code: str):
        report = archive.inspect(hostile)
        self.assertFalse(report["ok"], f"expected inspect to fail for {hostile.name}")
        codes = {p["code"] for p in report["problems"]}
        self.assertIn(expected_code, codes, f"expected {expected_code} in {codes} ({report['problems']})")
        dest = self.root / f"out-{hostile.stem}"
        with self.assertRaises(archive.ArchiveError):
            archive.restore(hostile, dest, accept_damage=True)
        self.assertFalse(dest.exists())

    def test_hostile_archives_rejected(self):
        base = self._base_archive()

        for label, bad_name in (
            ("abs", "/etc/passwd"),
            ("dotdot", "files/../../escape.md"),
            ("drive", "C:/evil.md"),
            ("drive-rel", "files/D:evil.md"),
            ("backslash", "files/work\\..\\evil.md"),
            ("ads", "files/work/note.md:hidden"),
        ):
            p = self.root / f"hostile-{label}.zip"
            shutil.copy2(base, p)
            with zipfile.ZipFile(p, "a") as zf:
                zf.writestr(bad_name, b"evil")
            self._assert_hostile_rejected(p, "unsafe_path")

        # Null byte in manifest note path
        p_nul = self.root / "hostile-null.zip"
        def add_null_note(info, data):
            if info.filename == "archive-manifest.json":
                man = json.loads(data.decode("utf-8"))
                man["notes"]["work/bad\x00.md"] = {"sha256": "0" * 64, "size": 0}
                return (info.filename, (json.dumps(man, sort_keys=True, indent=2) + "\n").encode("utf-8"))
            return (info.filename, data)
        _rewrite_zip(base, p_nul, add_null_note)
        self._assert_hostile_rejected(p_nul, "unsafe_path")

        # Symlink & FIFO in zip
        for label, mode in (("symlink", 0o120777), ("fifo", 0o010644)):
            p = self.root / f"hostile-{label}.zip"
            shutil.copy2(base, p)
            with zipfile.ZipFile(p, "a") as zf:
                zi = zipfile.ZipInfo(f"files/work/{label}")
                zi.create_system = 3
                zi.external_attr = (mode << 16)
                zf.writestr(zi, b"")
            self._assert_hostile_rejected(p, "unsafe_link")

        # Exact file vs directory collision
        p = self.root / "hostile-file-dir.zip"
        shutil.copy2(base, p)
        with zipfile.ZipFile(p, "a") as zf:
            zf.writestr("files/work/ok.md/child.md", b"nested")
        self._assert_hostile_rejected(p, "path_collision")

        # Duplicate entry
        p = self.root / "hostile-dup.zip"
        shutil.copy2(base, p)
        with zipfile.ZipFile(p, "a") as zf:
            zf.writestr("files/work/ok.md", b"second copy")
        self._assert_hostile_rejected(p, "duplicate_entry")

        # Forbidden device-local grants
        p = self.root / "hostile-grants.zip"
        shutil.copy2(base, p)
        with zipfile.ZipFile(p, "a") as zf:
            zf.writestr("files/.aikb/grants.json", b'{"assistants":{}}')
        self._assert_hostile_rejected(p, "forbidden_file")

        # The same under spellings that some disks take for the real names
        for i, name in enumerate((".aikb/grant\u017f.json", "_record\u017f/x.md", ".aikb./grants.json", ".aikb /grants.json", "AIKB~1/grants.json",
                                  ".a\u200cikb/grants.json", ".git./config", "GIT~1/config", ".Git/config", "_records./x.md")):
            p = self.root / f"hostile-spelling-{i}.zip"
            shutil.copy2(base, p)
            with zipfile.ZipFile(p, "a") as zf:
                zf.writestr("files/" + name, b"{}")
            self._assert_hostile_rejected(p, "forbidden_file")

        with patch.object(archive, "ALL_RECORDS", 10):
            self._assert_hostile_rejected(base, "zip_bomb")

        # A listed note that the check misses still can't land on AIKB's own files
        p = self.root / "hostile-listed.zip"
        def list_it(info, data):
            if info.filename == "archive-manifest.json":
                man = json.loads(data)
                man["notes"][".aikb/grants.json"] = {"sha256": hashlib.sha256(b"{}").hexdigest(), "size": 2}
                return info.filename, (json.dumps(man, sort_keys=True, indent=2) + "\n").encode()
            return info.filename, data
        _rewrite_zip(base, p, list_it)
        with zipfile.ZipFile(p, "a") as zf:
            zf.writestr("files/.aikb/grants.json", b"{}")
        self._assert_hostile_rejected(p, "forbidden_file")
        with patch.object(archive.device_grants, "is_private", lambda path: False), self.assertRaisesRegex(archive.ArchiveError, "own files"):
            archive.restore(p, self.root / "out-listed", accept_damage=True)
        self.assertFalse((self.root / "out-listed").exists())

        # Files that would be held in memory
        for entry, limit in (("archive-manifest.json", "LARGEST_MANIFEST"), ("files/.aikb/workspace.json", "LARGEST_RECORD")):
            with patch.object(archive, limit, 10):
                self._assert_hostile_rejected(base, "zip_bomb")

        # Forged file_size header smaller than actual stream
        p_lie = self.root / "hostile-lie.zip"
        real_size = 16_384
        with zipfile.ZipFile(p_lie, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("archive-manifest.json", os.urandom(real_size))
        blob = bytearray(p_lie.read_bytes())
        target_le, small_le, pos = real_size.to_bytes(4, "little"), (10).to_bytes(4, "little"), 0
        while (idx := blob.find(target_le, pos)) != -1:
            blob[idx:idx + 4] = small_le
            pos = idx + 4
        p_lie.write_bytes(bytes(blob))
        self.assertFalse(archive.inspect(p_lie)["ok"])
        with self.assertRaises(archive.ArchiveError):
            archive.restore(p_lie, self.root / "out-lie", accept_damage=True)

        # Text nested far too deep is damage, not a crash
        deep = b"[" * 200_000
        p = self.root / "hostile-deep.zip"
        _rewrite_zip(base, p, lambda info, data: (info, deep if info.filename == "archive-manifest.json" else data))
        self._assert_hostile_rejected(p, "invalid_manifest")
        p = self.root / "hostile-deep-marker.zip"
        manifest = json.loads(zipfile.ZipFile(base).read("archive-manifest.json"))
        manifest["workspace_marker_sha256"] = hashlib.sha256(deep).hexdigest()
        swapped = {"files/.aikb/workspace.json": deep, "archive-manifest.json": json.dumps(manifest).encode()}
        _rewrite_zip(base, p, lambda info, data: (info, swapped.get(info.filename, data)))
        self._assert_hostile_rejected(p, "invalid_workspace_marker")

        # Not a zip file
        p = self.root / "hostile-notzip.zip"
        p.write_bytes(b"definitely not a zip file")
        self._assert_hostile_rejected(p, "not_a_zip")

        # Unlisted extra entry
        p = self.root / "hostile-extra.zip"
        shutil.copy2(base, p)
        with zipfile.ZipFile(p, "a") as zf:
            zf.writestr("files/work/sneaky.md", b"unlisted")
        self._assert_hostile_rejected(p, "extra_entry")

    # ---------------- Damage to one note and one record ----------------

    def test_damage_to_one_note(self):
        self._write_note("work/alpha.md", "alpha original\n")
        self._write_note("work/beta.md", "beta original\n")
        memory_store.add(self.ws, "work", "intact memory")
        orig = self.root / "orig-note.zip"
        archive.create(self.ws, orig)

        damaged = self.root / "damaged-note.zip"
        _rewrite_zip(
            orig, damaged,
            lambda info, data: (info.filename, b"alpha CORRUPTED\n" if info.filename == "files/work/alpha.md" else data),
        )
        report = archive.inspect(damaged)
        self.assertFalse(report["ok"])
        self.assertEqual(report["damaged_notes"], ["work/alpha.md"])

        dest_refuse = self.root / "dest-refuse-note"
        with self.assertRaises(archive.ArchiveDamage) as ctx:
            archive.restore(damaged, dest_refuse, accept_damage=False)
        self.assertEqual(ctx.exception.damaged_notes, ["work/alpha.md"])
        self.assertFalse(dest_refuse.exists())

        dest_accept = self.root / "dest-accept-note"
        res = archive.restore(damaged, dest_accept, accept_damage=True)
        self.assertEqual(res["skipped_notes"], ["work/alpha.md"])
        self.assertFalse((dest_accept / "work" / "alpha.md").exists())
        self.assertEqual((dest_accept / "work" / "beta.md").read_text(encoding="utf-8"), "beta original\n")
        with self._fresh_app_home("accept-note-home"):
            recalled = memory_store.recall(dest_accept, {"work"})
            self.assertTrue(recalled["complete"])
            self.assertEqual([m["value"] for m in recalled["memories"]], ["intact memory"])

    def test_damage_to_one_record(self):
        self._write_note("work/keep.md", "keep\n")
        memory_store.add(self.ws, "work", "memory one")
        memory_store.add(self.ws, "work", "memory two")
        orig = self.root / "orig-rec.zip"
        archive.create(self.ws, orig)

        with zipfile.ZipFile(orig, "r") as zf:
            rec_manifest = json.loads(zf.read("records/manifest.json"))
        target_row = next(r for r in rec_manifest["records"] if r["state"] == "active")
        target_entry = f"records/_records/{target_row['path']}"

        damaged = self.root / "damaged-rec.zip"
        _rewrite_zip(
            orig, damaged,
            lambda info, data: (info.filename, bytes(data[:-1] + bytes([data[-1] ^ 0xFF])))
            if info.filename == target_entry else (info.filename, data),
        )
        report = archive.inspect(damaged)
        self.assertFalse(report["ok"])
        self.assertEqual(report["damaged_records"], [target_row["id"]])

        dest_refuse = self.root / "dest-refuse-rec"
        with self.assertRaises(archive.ArchiveDamage) as ctx:
            archive.restore(damaged, dest_refuse, accept_damage=False)
        self.assertEqual(ctx.exception.damaged_records, [target_row["id"]])
        self.assertFalse(dest_refuse.exists())

        dest_accept = self.root / "dest-accept-rec"
        res = archive.restore(damaged, dest_accept, accept_damage=True)
        self.assertEqual(res["damaged_records"], [target_row["id"]])
        with self._fresh_app_home("accept-rec-home"):
            recalled = memory_store.recall(dest_accept, {"work"})
            self.assertFalse(recalled["complete"])
            self.assertIn("damaged_record", {r["code"] for r in recalled["reasons"]})
            self.assertEqual(len(recalled["memories"]), 1)

    # ---------------- Windows behaviors ----------------

    def test_windows_long_paths_and_brief_file_locks(self):
        if os.name == "nt":  # Python's own cleanup cannot remove paths this long
            self.addCleanup(shutil.rmtree, "\\\\?\\" + str(self.root), ignore_errors=True)
        deep = "/".join(["d" * 35 for _ in range(7)]) + "/long-note.md"
        self._write_note(deep, "deep note content\n")
        memory_store.add(self.ws, "work", "deep memory")

        with patch.object(os, "name", "nt"):
            self.assertTrue(str(archive._fs_path(Path("C:/" + "a" * 260 + "/note.md"))).startswith("\\\\?\\"))
            self.assertTrue(str(archive._fs_path(Path("\\\\server\\share\\folder\\note.md"))).startswith("\\\\?\\UNC\\"))

        arc = self.root / "win-lock.zip"
        real_open, calls = open, {"n": 0}

        def flaky_open(path, mode="r", *args, **kwargs):
            if "rb" in mode and str(path).endswith("long-note.md") and calls["n"] < 2:
                calls["n"] += 1
                raise PermissionError("file briefly held open")
            return real_open(path, mode, *args, **kwargs)

        with patch("builtins.open", side_effect=flaky_open):
            res = archive.create(self.ws, arc)
        self.assertEqual(calls["n"], 2)
        self.assertEqual(res["notes_count"], 2)

        dest = self.root / "win-restored"
        archive.restore(arc, dest)
        self.assertEqual(archive._fs_path(dest / deep).read_text(encoding="utf-8"), "deep note content\n")

    # ---------------- Scale & timing: 1,000 notes + 10,000 separate records ----------------

    def test_scale_1000_notes_and_10000_separate_records_timed(self):
        for i in range(1000):
            self._write_note(f"notes/bucket-{i // 100:02d}/note-{i:04d}.md", f"# Note {i}\nBody for note {i}.\n")

        # Create 10,000 memories in 10,000 separate record files
        rec_dir = self.ws / "_records"
        rec_files = {}
        for i in range(10_000):
            rec = self.store.make(dict(kind="add", memory=new_id(), scope="work", value=f"Memory #{i}"))
            item, raw = self.store._item(rec)
            rec_files[rec_dir / item.name] = raw
        ledger.write_files(rec_files)
        # Load all 10,000 records into Store's local state in one scan
        self.assertEqual(len(memory_store.recall(self.ws, {"work"})["memories"]), 10_000)

        arc = self.root / "scale-10k.aikb-archive"
        t0 = time.perf_counter()
        created = archive.create(self.ws, arc)
        t_create = time.perf_counter() - t0

        t1 = time.perf_counter()
        info = archive.inspect(arc)
        t_inspect = time.perf_counter() - t1

        dest = self.root / "scale-10k-restored"
        t2 = time.perf_counter()
        restored = archive.restore(arc, dest)
        t_restore = time.perf_counter() - t2

        self.assertEqual(created["notes_count"], 1001)  # 1,000 notes + .gitattributes
        self.assertEqual(created["records_count"], 10_000)
        self.assertTrue(info["ok"])
        self.assertEqual(info["notes_count"], 1001)
        self.assertEqual(info["records_count"], 10_000)
        self.assertEqual(restored["notes_restored"], 1001)
        self.assertEqual(restored["records_restored"], 10_000)
        self.assertEqual((dest / "notes/bucket-09/note-0999.md").read_text(encoding="utf-8"), "# Note 999\nBody for note 999.\n")

        with self._fresh_app_home("scale-10k-home"):
            recalled = memory_store.recall(dest, {"work"})
            self.assertTrue(recalled["complete"])
            self.assertEqual(len(recalled["memories"]), 10_000)

        print(
            f"\n[scale 1,000 notes + 10,000 separate records] "
            f"create={t_create:.3f}s inspect={t_inspect:.3f}s restore={t_restore:.3f}s "
            f"archive_size={arc.stat().st_size} bytes",
            flush=True,
        )


if __name__ == "__main__":
    unittest.main()
