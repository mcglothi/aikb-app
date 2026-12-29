"""Tests for window-only format 3 backup, check, and restore actions."""
from __future__ import annotations

import contextlib
import datetime as dt
import errno
import inspect
import io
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

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from aikb_app import archive, memory_store, platform_dirs
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1 import mcp_adapter


def _rewrite_zip(src: Path, dst: Path, transform) -> None:
    with zipfile.ZipFile(src, "r") as zin, zipfile.ZipFile(dst, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            out = transform(info, data)
            if out is not None:
                zout.writestr(out[0], out[1])


class BackupWindowTests(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(self._remove, td)
        self.root = Path(td.name).resolve()
        env = patch.dict(os.environ, {"AIKB_APP_HOME": str(self.root / "app-home")})
        env.start()
        self.addCleanup(env.stop)

        self.ws = self.root / "workspace"
        memory_store.create_workspace(self.ws)
        (self.ws / "personal").mkdir(exist_ok=True)
        (self.ws / "personal" / "notes.md").write_text("# Personal\n- tea\n", encoding="utf-8")
        (self.ws / "work").mkdir(exist_ok=True)
        (self.ws / "work" / "plan.md").write_text("# Plan\n- ship\n", encoding="utf-8")
        memory_store.add(self.ws, "personal", "Prefer tea in the morning")
        memory_store.add(self.ws, "work", "Keep backups private")

        self.backend = Aikb2PreviewBackend(self.ws, self.root / "staging", self.root / "state")
        self.bridge = Aikb2JsBridge(self.backend)

    def _remove(self, td):
        """Windows can hold a file for a moment after it was written. A file that stays held is a real fault."""
        deadline = time.monotonic() + 10
        while True:
            try:
                return td.cleanup()
            except PermissionError as error:
                if os.name != "nt" or time.monotonic() > deadline:
                    raise AssertionError(f"{error.filename} is still held; threads: {[t.name for t in threading.enumerate()]}") from error
                time.sleep(0.1)

    def _set_dialogs(self, *responses):
        queue = list(responses)
        calls = []

        def fake(kind, *, save_filename="", file_types=()):
            calls.append({"kind": kind, "save_filename": save_filename, "file_types": file_types})
            if not queue:
                return None
            return queue.pop(0)

        self.backend.set_backup_dialogs(fake)
        return calls

    def _make_backup(self, name: str = "sample.zip") -> Path:
        dest = self.root / name
        self._set_dialogs(str(dest))
        res = self.bridge.backup_create()
        self.assertEqual(res["status"], "ok", res)
        return dest

    def test_cancel_dialogs(self):
        self._set_dialogs(None)
        self.assertEqual(self.bridge.backup_create()["status"], "cancelled")

        self._set_dialogs(None)
        self.assertEqual(self.bridge.backup_check()["status"], "cancelled")

        self._set_dialogs(None)
        self.assertEqual(self.bridge.backup_restore_prepare()["status"], "cancelled")

        backup = self._make_backup("cancel-second.zip")
        self._set_dialogs(str(backup), None)
        self.assertEqual(self.bridge.backup_restore_prepare()["status"], "cancelled")

        target = self.root / "cancelled-restore"
        target.mkdir()
        self._set_dialogs(str(backup), str(target))
        prep = self.bridge.backup_restore_prepare()
        self.assertEqual(prep["status"], "ready")
        self.assertEqual(self.bridge.backup_restore_cancel(prep["restore_id"])["status"], "cancelled")
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(self.bridge.backup_restore_run(prep["restore_id"])["status"], "error")

    def test_backup_check_and_restore_success(self):
        outside = self.root / "outside.txt"
        outside.write_text("outside", encoding="utf-8")
        os.symlink(outside, self.ws / "shortcut.md")

        dest = self.root / "ok-backup.zip"
        calls = self._set_dialogs(str(dest))
        created = self.bridge.backup_create()
        self.assertEqual(created["status"], "ok")
        self.assertTrue(created["complete"])
        self.assertTrue(created["verified"])
        self.assertEqual(created["archive_path"], str(dest))
        self.assertEqual(created["notes_count"], 3)
        self.assertEqual(created["records_count"], 2)
        self.assertEqual(len(created["left_out"]), 1)
        self.assertEqual(created["left_out"][0]["path"], "shortcut.md")
        self.assertIn("link", created["left_out"][0]["reason_text"].lower())
        expected_name = f"AIKB-backup-{dt.date.today().isoformat()}.zip"
        self.assertEqual(calls[0]["save_filename"], expected_name)

        before_files = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*"))
        self._set_dialogs(str(dest))
        checked = self.bridge.backup_check()
        after_files = sorted(p.relative_to(self.root).as_posix() for p in self.root.rglob("*"))
        self.assertEqual(before_files, after_files, "backup_check must write nothing")
        self.assertEqual(checked["status"], "ok")
        self.assertTrue(checked["intact"])
        self.assertTrue(checked["complete"])
        self.assertTrue(checked["created_at"])
        self.assertEqual(checked["notes_count"], 3)
        self.assertEqual(checked["records_count"], 2)

        target = self.root / "restored-ws"
        target.mkdir()
        self._set_dialogs(str(dest), str(target))
        prep = self.bridge.backup_restore_prepare()
        self.assertEqual(prep["status"], "ready")
        self.assertEqual(prep["notes_count"], 3)
        self.assertEqual(prep["records_count"], 2)

        restored = self.bridge.backup_restore_run(prep["restore_id"])
        self.assertEqual(restored["status"], "ok", restored)
        self.assertEqual(restored["destination"], str(target))
        self.assertEqual(restored["notes_restored"], 3)
        self.assertEqual(restored["records_restored"], 2)
        self.assertEqual(restored["skipped_notes"], [])
        self.assertEqual(restored["damaged_records"], [])
        self.assertEqual(self.bridge.open_finished_folder()["status"], "ok")
        self.assertEqual(platform_dirs.configured_workspace(), target.resolve())
        self.assertEqual((target / "personal" / "notes.md").read_text(encoding="utf-8"), "# Personal\n- tea\n")

    def test_incomplete_backup_never_looks_like_success(self):
        real_scan = archive._scan_workspace

        def scan_with_unreadable(ws):
            files, left_out, _ = real_scan(ws)
            left_out.append({"path": "personal/locked.md", "reason": "unreadable"})
            return files, left_out, False

        dest = self.root / "incomplete.zip"
        self._set_dialogs(str(dest))
        with patch.object(archive, "_scan_workspace", side_effect=scan_with_unreadable):
            res = self.bridge.backup_create()
        self.assertEqual(res["status"], "incomplete")
        self.assertNotEqual(res["status"], "ok")
        self.assertFalse(res["complete"])
        self.assertTrue(res["verified"])
        unreadable = [i for i in res["left_out"] if i["path"] == "personal/locked.md"]
        self.assertEqual(len(unreadable), 1)
        self.assertIn("permission", unreadable[0]["reason_text"].lower())

        self._set_dialogs(str(dest))
        checked = self.bridge.backup_check()
        self.assertEqual(checked["status"], "incomplete")
        self.assertTrue(checked["intact"])
        self.assertFalse(checked["complete"])

    def test_damaged_backup_without_and_with_consent(self):
        good = self._make_backup("good.zip")
        damaged = self.root / "damaged.zip"
        _rewrite_zip(
            good,
            damaged,
            lambda info, data: (
                info.filename,
                b"CORRUPTED" if info.filename == "files/personal/notes.md" else data,
            ),
        )

        self._set_dialogs(str(damaged))
        checked = self.bridge.backup_check()
        self.assertEqual(checked["status"], "damaged")
        self.assertFalse(checked["intact"])
        self.assertTrue(checked["can_restore"])
        self.assertEqual(checked["damaged_notes"], ["personal/notes.md"])

        target = self.root / "damaged-restore"
        target.mkdir()
        self._set_dialogs(str(damaged), str(target))
        prep = self.bridge.backup_restore_prepare()
        self.assertEqual(prep["status"], "damaged")
        self.assertEqual(prep["damaged_notes"], ["personal/notes.md"])

        # Without consent: refuses and writes nothing.
        refused = self.bridge.backup_restore_run(prep["restore_id"], accept_damage=False)
        self.assertEqual(refused["status"], "damage_confirmation_required")
        self.assertEqual(refused["damaged_notes"], ["personal/notes.md"])
        self.assertEqual(list(target.iterdir()), [])

        # With explicit consent: restores the intact files and reports skipped items.
        accepted = self.bridge.backup_restore_run(prep["restore_id"], accept_damage=True)
        self.assertEqual(accepted["status"], "ok", accepted)
        self.assertEqual(accepted["notes_restored"], 2)
        self.assertEqual(accepted["skipped_notes"], ["personal/notes.md"])
        self.assertTrue((target / "work" / "plan.md").is_file())
        self.assertFalse((target / "personal" / "notes.md").exists())

    def test_target_not_empty_refused(self):
        backup = self._make_backup("nonempty.zip")
        target = self.root / "occupied"
        target.mkdir()
        (target / "existing.txt").write_text("keep me", encoding="utf-8")

        self._set_dialogs(str(backup), str(target))
        res = self.bridge.backup_restore_prepare()
        self.assertEqual(res["status"], "error")
        self.assertIn("not empty", res["message"].lower())
        self.assertEqual((target / "existing.txt").read_text(encoding="utf-8"), "keep me")

    def test_target_inside_or_over_workspace_refused(self):
        backup = self._make_backup("ws-guard.zip")
        nested = self.ws / "empty-subdir"
        nested.mkdir()

        for bad_target in (self.ws, nested, self.ws.parent):
            self._set_dialogs(str(backup), str(bad_target))
            res = self.bridge.backup_restore_prepare()
            self.assertEqual(res["status"], "error", bad_target)
            self.assertIn("does not restore over", res["message"].lower())

        # Saving a backup inside the open workspace is also refused.
        self._set_dialogs(str(self.ws / "backup.zip"))
        res = self.bridge.backup_create()
        self.assertEqual(res["status"], "error")
        self.assertIn("outside", res["message"].lower())

    def test_disk_full_create_and_restore(self):
        dest = self.root / "disk-full.zip"
        self._set_dialogs(str(dest))
        with patch.object(archive.shutil, "disk_usage", return_value=shutil._ntuple_diskusage(100, 100, 0)):
            res = self.bridge.backup_create()
        self.assertEqual(res["status"], "error")
        self.assertIn("disk space", res["message"].lower())
        self.assertFalse(dest.exists())

        good = self._make_backup("for-disk-full-restore.zip")
        target = self.root / "disk-full-target"
        target.mkdir()
        self._set_dialogs(str(good), str(target))
        prep = self.bridge.backup_restore_prepare()
        self.assertEqual(prep["status"], "ready")
        with patch.object(archive, "restore", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            res = self.bridge.backup_restore_run(prep["restore_id"])
        self.assertEqual(res["status"], "error")
        self.assertIn("disk space", res["message"].lower())
        self.assertEqual(list(target.iterdir()), [])

    def test_closing_midway_leaves_no_partial_backup_under_final_name(self):
        dest = self.root / "aborted-backup.zip"
        self._set_dialogs(str(dest))

        def close_before_rename(phase: str) -> None:
            if phase == "before_rename":
                self.backend.cancel_backup_work()

        self.backend._backup_state()["step_hook"] = close_before_rename
        res = self.bridge.backup_create()
        self.assertEqual(res["status"], "error")
        self.assertFalse(dest.exists(), "no partial backup may exist under the final name")
        leftovers = [p for p in self.root.iterdir() if p.name.startswith(f".{dest.name}.")]
        self.assertEqual(leftovers, [], "temporary backup files must be cleaned up")

    def test_paths_never_accepted_from_page_and_not_in_mcp_or_cli(self):
        for name in ("backup_create", "backup_check", "backup_restore_prepare"):
            sig = inspect.signature(getattr(self.bridge, name))
            self.assertEqual(list(sig.parameters), [], f"{name} must not accept path arguments")

        # MCP connector exposes no backup or restore tools.
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        ]
        r = subprocess.run(
            [sys.executable, "-B", "-m", "aikb_app.main", "mcp", "--assistant", "claude-code", "--workspace", str(self.ws)],
            input="\n".join(json.dumps(m) for m in msgs) + "\n",
            capture_output=True,
            text=True,
            cwd=APP,
            env={**os.environ, "PYTHONPATH": str(APP), "AIKB_APP_HOME": str(self.root / "app-home")},
            timeout=30,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        replies = [json.loads(line) for line in r.stdout.splitlines() if line.strip()]
        tool_names = [t["name"] for t in next(m for m in replies if m.get("id") == 2)["result"]["tools"]]
        self.assertTrue(tool_names)
        for tool in tool_names:
            self.assertNotIn("backup", tool.lower())
            self.assertNotIn("restore", tool.lower())
            self.assertNotIn("archive", tool.lower())
        self.assertFalse(any("backup" in attr or "restore" in attr for attr in dir(mcp_adapter.AikbM1McpAdapter)))

        # CLI does not expose format 3 backup/restore window actions.
        from aikb_app import cli
        for sub in ("backup_create", "backup_check", "backup_restore", "restore"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                cli.parse_args([sub])

    def test_a_lost_workspace_can_be_restored_from_its_backup(self):
        backup, target = self._make_backup(), self.root / "restored"
        target.mkdir()
        self.ws.rename(self.root / "lost")
        self._set_dialogs(str(backup), str(backup), str(target))
        self.assertEqual(self.bridge.backup_check()["status"], "ok")
        ready = self.bridge.backup_restore_prepare()
        self.assertEqual(ready["status"], "ready", ready)
        self.assertEqual(self.bridge.backup_restore_run(ready["restore_id"])["status"], "ok")
        self.assertEqual(len(memory_store.recall(target, {"personal", "work"})["memories"]), 2)
        self.assertEqual(self.bridge.backup_create()["status"], "error")

    def test_format2_workspace_rejected_by_format3_backup_actions(self):
        ws2 = self.root / "ws-format2"
        ws2.mkdir()
        b2 = Aikb2PreviewBackend(ws2, self.root / "stage2", self.root / "state2")
        bridge2 = Aikb2JsBridge(b2)
        b2.set_backup_dialogs(lambda *a, **kw: str(self.root / "unused.zip"))
        self.assertEqual(bridge2.backup_create()["status"], "error")
        self.assertEqual(bridge2.backup_check()["status"], "error")
        self.assertEqual(bridge2.backup_restore_prepare()["status"], "error")

    def test_the_confirmation_is_not_inside_a_tab_that_may_be_hidden(self):
        page = (APP / "aikb_app/ui/index.html").read_text(encoding="utf-8")
        self.assertGreater(page.index('id="record-dialog"'), page.index("</main>"))
        self.assertIn("[hidden] { display: none !important; }", page)

    def test_ui_files_privacy_notice_and_text_content_only(self):
        ui = APP / "aikb_app" / "ui"
        js = (ui / "backup_window.js").read_text(encoding="utf-8")
        html = (ui / "index.html").read_text(encoding="utf-8")
        self.assertNotIn("innerHTML", js)
        self.assertNotIn("outerHTML", js)
        self.assertNotIn("insertAdjacentHTML", js)
        self.assertIn("Backups hold your notes and memories in readable form. Keep them somewhere private.", html)
        self.assertIn('<script src="backup_window.js"></script>', html)


if __name__ == "__main__":
    unittest.main()
