"""Tests for converting a format 2 AIKB workspace into a new format 3 folder."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

APP = Path(__file__).resolve().parents[1]
if str(APP) not in sys.path:
    sys.path.insert(0, str(APP))

from aikb_app import archive, convert, legacy_markdown, memory_store, note_dates, platform_dirs
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1.service import AikbM1Service
from aikb_app.storage import ledger, records


def _snapshot_tree(root: Path) -> dict[str, tuple[str, int, bytes | str]]:
    """Capture every path, type, mtime_ns, and exact bytes/link target under `root`."""
    snap: dict[str, tuple[str, int, bytes | str]] = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames.sort()
        filenames.sort()
        dp = Path(dirpath)
        for name in dirnames + filenames:
            p = dp / name
            rel = p.relative_to(root).as_posix()
            st = os.lstat(p)
            if os.path.islink(p):
                snap[rel] = ("link", st.st_mtime_ns, os.readlink(p))
            elif p.is_dir():
                snap[rel] = ("dir", st.st_mtime_ns, b"")
            else:
                snap[rel] = ("file", st.st_mtime_ns, p.read_bytes())
    return snap


def _init_git_repo(ws: Path) -> None:
    subprocess.run(["git", "init", "-q"], cwd=str(ws), check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(ws), check=True)
    subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=str(ws), check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://example.invalid/test/aikb.git"], cwd=str(ws), check=True)
    subprocess.run(["git", "add", "-A"], cwd=str(ws), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "initial format 2"], cwd=str(ws), check=True)


def _apply_all(svc: AikbM1Service, preview: dict, decision: str = "accept") -> dict:
    assert preview.get("status") == "ok", preview
    decisions = {
        it["revision_key"]: decision
        for it in preview["items"]
        if it["approvable"]
    }
    res = svc.apply_preview(preview["preview_id"], decisions)
    assert res.get("status") == "ok", res
    return res


class ConvertWorkspaceTests(unittest.TestCase):
    def setUp(self):
        quiet = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "gc.auto", "GIT_CONFIG_VALUE_0": "0",
                 "GIT_CONFIG_KEY_1": "maintenance.auto", "GIT_CONFIG_VALUE_1": "false"}
        git_env = patch.dict(os.environ, quiet)  # Git's own housekeeping would change the old folder during a test
        git_env.start()
        self.addCleanup(git_env.stop)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.root = Path(td.name).resolve()
        env = patch.dict(os.environ, {"AIKB_APP_HOME": str(self.root / "app-home")})
        env.start()
        self.addCleanup(env.stop)

    def _build_rich_format2(self, name: str = "old-ws", *, with_git: bool = True, count_extra: int = 0) -> tuple[Path, Path]:
        """Build a format 2 workspace through the real app service."""
        ws = self.root / name
        staging = self.root / f"{name}-staging"
        svc = AikbM1Service(ws, staging)
        # Mark as migrated from 1.x so notes in root and custom folders are searchable in format 2 too.
        meta = json.loads((ws / ".aikb" / "workspace.json").read_text(encoding="utf-8"))
        meta["format_version"] = 2
        meta["migrated_from_format"] = 1
        (ws / ".aikb" / "workspace.json").write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")

        # 1. Typed memories (generic + specific topic + non-English)
        _apply_all(svc, svc.preview_typed("Prefer dark roast coffee", domain="personal"))
        _apply_all(svc, svc.preview_typed("vim", domain="personal", predicate="editor"))
        _apply_all(svc, svc.preview_sample(domain="personal"))  # cooking.units
        _apply_all(svc, svc.preview_typed("日本語のテストメモ — café résumé", domain="personal", predicate="language.note"))

        # 2. Pasted memories (generic item.N + Topic: value)
        _apply_all(
            svc,
            svc.preview_paste(
                "- Always run unit tests before shipping\n- Formatter: black with line length 100\n",
                domain="work",
            ),
        )

        # 3. Assistant-proposed memory
        svc.set_assistant_access("claude-code", mode="read-write", domains=["personal", "work"])
        prop = svc.assistant_save_preference(
            "claude-code",
            "Prefer concise status updates on Fridays",
            domain="work",
        )
        self.assertEqual(prop["status"], "ok", prop)
        _apply_all(svc, prop)

        # 4. Corrected memory
        corr_res = _apply_all(svc, svc.preview_typed("Drink green tea", domain="personal", predicate="beverage.choice"))
        claim_id = corr_res["accepted_claims"][0]["claim_id"]
        c = svc.correct_memory(claim_id, "Drink oolong tea")
        self.assertEqual(c["status"], "ok", c)

        # 5. Rejected memory
        _apply_all(svc, svc.preview_typed("Use tabs everywhere", domain="work", predicate="indent.style"), decision="reject")

        # 6. Undone memory
        undone_res = _apply_all(svc, svc.preview_typed("Temporary undone note", domain="personal", predicate="temp.note"))
        u = svc.undo_receipt(undone_res["receipt_id"])
        self.assertEqual(u["status"], "ok", u)

        # 7. Projects with dots and long names
        self.dot_project = "v2.0.api"
        self.long_project = "very-long-project-name-" + ("x" * 45)  # work/ + 68 chars > 64
        _apply_all(svc, svc.preview_typed("Use JSON:API responses", domain="work", project=self.dot_project, predicate="api.style"))
        _apply_all(svc, svc.preview_typed("Deploy on Tuesdays", domain="work", project=self.long_project, predicate="deploy.day"))

        # 8. Extra memories (e.g. to reach 250+)
        if count_extra > 0:
            lines = [f"- Bulk preference number {i} for batch testing" for i in range(1, count_extra + 1)]
            # Paste in batches of 50 with distinct predicates (via Topic: value) so slots don't collide
            for start in range(0, count_extra, 50):
                batch_lines = [f"- batch_{i}: Bulk preference number {i} for conversion" for i in range(start + 1, min(start + 50, count_extra) + 1)]
                _apply_all(svc, svc.preview_paste("\n".join(batch_lines), domain="work"))

        # 9. Notes in several folders (including non-English)
        (ws / "README.md").write_text("# Workspace Notes\nOverview of my personal knowledge base.\n", encoding="utf-8")
        (ws / "personal" / "journal.md").write_text("# Journal\nVisited Kyoto and drank matcha.\n", encoding="utf-8")
        (ws / "work" / "roadmap.md").write_text("# Roadmap\nLaunch record storage in Q4.\n", encoding="utf-8")
        (ws / "notes").mkdir(exist_ok=True)
        (ws / "notes" / "recipes.md").write_text("# Recipes\nCrème brûlée requires heavy cream.\n", encoding="utf-8")
        (ws / "projects" / "alpha").mkdir(parents=True, exist_ok=True)
        (ws / "projects" / "alpha" / "spec.md").write_text("# Alpha Spec\nZero database portable records.\n", encoding="utf-8")

        # 10. Existing .gitattributes
        (ws / ".gitattributes").write_text("*.md text eol=lf\n", encoding="utf-8")

        # 11. Hand-edited unparsed line in a managed memories.md
        pm = ws / "personal" / legacy_markdown.MANAGED_DIR / "memories.md"
        if not pm.exists():
            pm = ws / "personal" / "memories.md"
        pm.write_text(pm.read_text(encoding="utf-8") + "\nHand-edited stray note without claim marker\n", encoding="utf-8")

        if with_git:
            _init_git_repo(ws)
        return ws, staging

    def test_full_conversion_250_memories_and_old_unchanged(self):
        old_ws, _ = self._build_rich_format2("rich-250", with_git=True, count_extra=242)
        new_ws = self.root / "converted-250"
        before_snap = _snapshot_tree(old_ws)

        plan = convert.preview(old_ws, new_ws)
        self.assertEqual(before_snap, _snapshot_tree(old_ws), "preview() modified the old folder")

        # Check specific topics back in text, generic topics omitted
        texts = {m["text"] for m in plan["memories"]}
        self.assertIn("Prefer dark roast coffee", texts)
        self.assertIn("Editor: vim", texts)
        self.assertIn("Cooking units: Use metric measurements in recipes.", texts)
        self.assertIn("Language note: 日本語のテストメモ — café résumé", texts)
        self.assertIn("Always run unit tests before shipping", texts)
        self.assertIn("Formatter: black with line length 100", texts)
        self.assertIn("Prefer concise status updates on Fridays", texts)
        self.assertIn("Beverage choice: Drink oolong tea", texts)
        # Rejected and undone must NOT be present
        self.assertFalse(any("Use tabs everywhere" in t for t in texts))
        self.assertFalse(any("Temporary undone note" in t for t in texts))
        self.assertFalse(any("Drink green tea" in t for t in texts))
        # At least 250 memories total
        self.assertGreaterEqual(len(plan["memories"]), 250)

        # Check pasted/proposed flags
        by_text = {m["text"]: m for m in plan["memories"]}
        self.assertEqual(by_text["Editor: vim"]["topic"], "editor")
        self.assertNotIn("topic", by_text["Prefer dark roast coffee"])
        self.assertFalse(by_text["Prefer dark roast coffee"]["carries_candidate"])
        self.assertEqual(by_text["Prefer dark roast coffee"]["origin"], "typed")
        self.assertTrue(by_text["Always run unit tests before shipping"]["pasted"])
        self.assertTrue(by_text["Always run unit tests before shipping"]["carries_candidate"])
        self.assertTrue(by_text["Prefer concise status updates on Fridays"]["proposed"])
        self.assertTrue(by_text["Prefer concise status updates on Fridays"]["carries_candidate"])

        # Check renames_needed for dotted and long projects
        needed_scopes = {r["old_scope"]: r for r in plan["renames_needed"]}
        self.assertIn(f"work/{self.dot_project}", needed_scopes)
        self.assertIn(f"work/{self.long_project}", needed_scopes)

        # Check notes listed
        for expected_note in ("README.md", "personal/journal.md", "work/roadmap.md", "notes/recipes.md", "projects/alpha/spec.md"):
            self.assertIn(expected_note, plan["notes"])
        self.assertNotIn("personal/memories.md", plan["notes"])
        self.assertNotIn("work/memories.md", plan["notes"])

        # Check stays_behind categories
        kinds = {s["kind"] for s in plan["stays_behind"]}
        for k in ("managed_memories", "unparsed_lines", "earlier_versions", "rejections", "undone_decisions", "history_folder", "git_folder"):
            self.assertIn(k, kinds, f"missing {k} in stays_behind")

        # Convert with valid renames
        renames = {
            f"work/{self.dot_project}": "v2-0-api",
            f"work/{self.long_project}": "long-project-short",
        }
        res = convert.convert(old_ws, new_ws, renames, plan["confirmation"])
        self.assertEqual(before_snap, _snapshot_tree(old_ws), "convert() modified the old folder")

        # Verify new folder structure
        self.assertTrue(memory_store.is_format3(new_ws))
        self.assertFalse((new_ws / ".git").exists())
        self.assertFalse((new_ws / "_history").exists())
        self.assertFalse((new_ws / "personal" / "memories.md").exists())

        # .aikb/workspace.json has format_version 3 and legacy_markdown.is_migrated accepts 3
        new_meta = json.loads((new_ws / ".aikb" / "workspace.json").read_text(encoding="utf-8"))
        self.assertEqual(new_meta["format_version"], 3)
        self.assertTrue(legacy_markdown.is_migrated(new_meta))

        # .gitattributes preserves existing rule and appends record rule
        ga = (new_ws / ".gitattributes").read_text(encoding="utf-8")
        self.assertIn("*.md text eol=lf", ga)
        self.assertIn("*.aikb-record -text", ga)

        # Verify record files: at most 100 entries each, all share one operation ID
        rec_files = sorted((new_ws / "_records").glob(f"*{records.EXT}"))
        self.assertEqual(len(rec_files), 3)
        self.assertEqual(res["record_files"], 3)
        op_ids = set()
        parts = set()
        total_entries = 0
        candidates_by_val = {}
        for rf in rec_files:
            raw = rf.read_bytes()
            m = records.FORM.fullmatch(raw)
            self.assertIsNotNone(m)
            data = json.loads(m[2].decode("utf-8"))
            self.assertLessEqual(len(data["entries"]), 100)
            op_ids.add(data["operation"]["id"])
            parts.add((data["operation"]["part"], data["operation"]["of"]))
            total_entries += len(data["entries"])
            for e in data["entries"]:
                candidates_by_val[e["value"]] = "candidate" in e
        self.assertEqual(len(op_ids), 1)
        self.assertEqual(parts, {(1, 3), (2, 3), (3, 3)})
        self.assertEqual(total_entries, len(plan["memories"]))
        self.assertFalse(candidates_by_val["Prefer dark roast coffee"])
        self.assertTrue(candidates_by_val["Always run unit tests before shipping"])
        self.assertTrue(candidates_by_val["Prefer concise status updates on Fridays"])

        # Verify notes copied byte-for-byte
        for note in ("README.md", "personal/journal.md", "work/roadmap.md", "notes/recipes.md", "projects/alpha/spec.md"):
            self.assertEqual((new_ws / note).read_bytes(), (old_ws / note).read_bytes())

        # Verify recall in new folder returns all memories across scopes (including renamed projects)
        all_scopes = memory_store.known_scopes(new_ws)
        self.assertIn("work/v2-0-api", all_scopes)
        self.assertIn("work/long-project-short", all_scopes)
        recalled = memory_store.recall(new_ws, all_scopes)
        self.assertTrue(recalled["complete"])
        self.assertEqual(len(recalled["memories"]), len(plan["memories"]))
        # Nobody knows any more when these were written, only that it was before the move.
        self.assertTrue(recalled["memories"])
        for memory in recalled["memories"]:
            self.assertRegex(memory_store.saved_day(memory), r"^ \| saved before \d{4}-\d\d-\d\d$")

    def test_recall_and_note_search_match_old_workspace(self):
        old_ws, old_staging = self._build_rich_format2("search-old", with_git=False, count_extra=0)
        new_ws = self.root / "search-new"
        plan = convert.preview(old_ws, new_ws)
        renames = {
            f"work/{self.dot_project}": "v2-0-api",
            f"work/{self.long_project}": "long-project-short",
        }
        convert.convert(old_ws, new_ws, renames, plan["confirmation"])

        old_svc = AikbM1Service(old_ws, old_staging)
        new_svc = AikbM1Service(new_ws, self.root / "search-new-staging")
        domains = ["personal", "work", "notes", "projects", legacy_markdown.ROOT_SCOPE]
        old_svc.set_assistant_access("claude-code", mode="read-only", domains=domains)
        new_svc.set_assistant_access("claude-code", mode="read-only", domains=domains)

        # Memory queries
        for query, expected_sub in [
            ("dark roast coffee", "Prefer dark roast coffee"),
            ("vim", "vim"),
            ("metric recipes", "Use metric measurements in recipes."),
            ("日本語", "日本語のテストメモ"),
            ("oolong tea", "Drink oolong tea"),
            ("Fridays status", "Prefer concise status updates on Fridays"),
            ("JSON API", "Use JSON:API responses"),
        ]:
            old_res = old_svc.assistant_retrieve("claude-code", query)
            new_res = new_svc.assistant_retrieve("claude-code", query)
            self.assertEqual(old_res["status"], "ok")
            self.assertEqual(new_res["status"], "ok")
            self.assertTrue(new_res["complete"])
            self.assertTrue(any(expected_sub in m["value"] for m in old_res["matches"]), f"old missing {expected_sub}")
            self.assertTrue(any(expected_sub in m["value"] for m in new_res["matches"]), f"new missing {expected_sub}")

        # Note queries across folders
        for query, expected_file in [
            ("Kyoto matcha", "personal/journal.md"),
            ("Crème brûlée", "notes/recipes.md"),
            ("Zero database portable", "projects/alpha/spec.md"),
            ("Overview personal knowledge", "README.md"),
            ("Launch record storage", "work/roadmap.md"),
        ]:
            old_res = old_svc.assistant_retrieve("claude-code", query)
            new_res = new_svc.assistant_retrieve("claude-code", query)
            old_files = {m["target_file"] for m in old_res["matches"]}
            new_files = {m["target_file"] for m in new_res["matches"]}
            self.assertIn(expected_file, old_files, f"old note search missed {expected_file}")
            self.assertIn(expected_file, new_files, f"new note search missed {expected_file}")

    def test_secret_screening_stays_behind_and_never_shown_in_full(self):
        old_ws, _ = self._build_rich_format2("secret-old", with_git=False)
        # Inject a secret-bearing claim directly into the managed personal memories.md
        secret_val = "ghp_1234567890abcdefghijklmnopQRSTUV"
        claim_hex = hashlib.sha256(b"secret-claim").hexdigest()
        slot_hex = hashlib.sha256(b"secret-slot").hexdigest()
        pm = old_ws / "personal" / legacy_markdown.MANAGED_DIR / "memories.md"
        if not pm.exists():
            pm = old_ws / "personal" / "memories.md"
        pm.write_text(
            pm.read_text(encoding="utf-8")
            + f"- **github.token**: My token is {secret_val} "
            f"<!-- aikb:claim={claim_hex} slot={slot_hex} kind=fact subject=self corrected=false -->\n",
            encoding="utf-8",
        )
        new_ws = self.root / "secret-new"
        plan = convert.preview(old_ws, new_ws)
        plan_json = json.dumps(plan)
        self.assertNotIn(secret_val, plan_json, "secret leaked into preview!")
        blocked = [s for s in plan["stays_behind"] if s["kind"] == "blocked_memory"]
        self.assertEqual(len(blocked), 1)
        self.assertIn("github_pat", blocked[0]["reason"])

        renames = {
            f"work/{self.dot_project}": "v2-0-api",
            f"work/{self.long_project}": "long-project-short",
        }
        res = convert.convert(old_ws, new_ws, renames, plan["confirmation"])
        self.assertNotIn(secret_val, json.dumps(res))
        for rf in (new_ws / "_records").rglob("*"):
            if rf.is_file():
                self.assertNotIn(secret_val, rf.read_text(encoding="utf-8", errors="replace"))

    def test_an_aikb_whose_history_cannot_be_read_still_converts(self):
        ws, _ = self._build_rich_format2(with_git=True)
        new = self.root / "new-ws"
        plan = convert.preview(ws, new)
        with patch.object(note_dates, "_history", side_effect=OSError("a clone without its history")) as asked:
            convert.convert(ws, new, {f"work/{self.dot_project}": "a", f"work/{self.long_project}": "b"}, plan["confirmation"])
        self.assertTrue(asked.called)
        self.assertTrue((new / ".aikb/workspace.json").exists())

    def test_a_new_project_name_cannot_merge_two_projects(self):
        ws, _ = self._build_rich_format2(with_git=False)
        svc = AikbM1Service(ws, self.root / "more-staging")
        _apply_all(svc, svc.preview_typed("Use gRPC", domain="work", project="api", predicate="api.kind"))
        new = self.root / "new-ws"
        plan = convert.preview(ws, new)
        dotted, long = f"work/{self.dot_project}", f"work/{self.long_project}"
        self.assertEqual({r["old_scope"] for r in plan["renames_needed"]}, {dotted, long})
        for names in ({dotted: "api", long: "deploys"}, {dotted: "same", long: "same"}):
            with self.assertRaisesRegex(convert.ConvertError, "already used"):
                convert.convert(ws, new, names, plan["confirmation"])
            self.assertFalse(new.exists())
        done = convert.convert(ws, new, {dotted: "api-v2", long: "deploys"}, plan["confirmation"])
        self.assertEqual(done["renamed_projects"], {dotted: "work/api-v2", long: "work/deploys"})

    def test_refuses_when_old_folder_changed_since_preview(self):
        old_ws, _ = self._build_rich_format2("stale-old", with_git=False)
        new_ws = self.root / "stale-new"
        plan = convert.preview(old_ws, new_ws)
        renames = {
            f"work/{self.dot_project}": "v2-0-api",
            f"work/{self.long_project}": "long-project-short",
        }

        # Modify a note after preview
        (old_ws / "README.md").write_text("# Changed after preview\n", encoding="utf-8")
        after_edit_snap = _snapshot_tree(old_ws)
        with self.assertRaises(convert.WorkspaceChangedError):
            convert.convert(old_ws, new_ws, renames, plan["confirmation"])
        self.assertFalse(new_ws.exists())
        self.assertEqual(after_edit_snap, _snapshot_tree(old_ws))

        # Wrong token also refused
        fresh = convert.preview(old_ws, new_ws)
        with self.assertRaises(convert.WorkspaceChangedError):
            convert.convert(old_ws, new_ws, renames, "deadbeef")
        self.assertFalse(new_ws.exists())

        # Missing or invalid rename refused
        with self.assertRaises(convert.ConvertError):
            convert.convert(old_ws, new_ws, {}, fresh["confirmation"])
        with self.assertRaises(convert.ConvertError):
            convert.convert(old_ws, new_ws, {f"work/{self.dot_project}": "still.has.dot", f"work/{self.long_project}": "ok"}, fresh["confirmation"])
        self.assertFalse(new_ws.exists())

    def test_crash_at_each_step_leaves_nothing_and_old_unchanged(self):
        old_ws, _ = self._build_rich_format2("crash-old", with_git=True)
        before_snap = _snapshot_tree(old_ws)
        renames = {
            f"work/{self.dot_project}": "v2-0-api",
            f"work/{self.long_project}": "long-project-short",
        }
        phases = [
            "before_preview",
            "validated",
            "stage_created",
            "notes_copied",
            "records_written",
            "before_publish",
            "target_removed",
        ]
        for phase in phases:
            new_ws = self.root / f"crash-target-{phase}"
            if phase == "target_removed":
                new_ws.mkdir()  # ensure target_removed step fires
            plan = convert.preview(old_ws, new_ws)

            def fail_at(current: str, target_phase: str = phase) -> None:
                if current == target_phase:
                    raise RuntimeError(f"simulated crash at {current}")

            with self.assertRaisesRegex(RuntimeError, f"simulated crash at {phase}"):
                convert.convert(old_ws, new_ws, renames, plan["confirmation"], step=fail_at)

            # Either nothing at new_ws, or still the original empty dir (never partial contents)
            if new_ws.exists():
                self.assertEqual(list(new_ws.iterdir()), [], f"partial files left after crash at {phase}")
            # No leftover .partial staging directories
            partials = [p.name for p in self.root.iterdir() if p.name.endswith(".partial")]
            self.assertEqual(partials, [], f"leftover staging dir after crash at {phase}: {partials}")
            # Old folder completely untouched
            self.assertEqual(before_snap, _snapshot_tree(old_ws), f"old folder changed on crash at {phase}")

            # A retry after the crash succeeds cleanly
            res = convert.convert(old_ws, new_ws, renames, plan["confirmation"])
            self.assertTrue(memory_store.is_format3(new_ws))
            self.assertEqual(res["memories_imported"], len(plan["memories"]))
            self.assertEqual(before_snap, _snapshot_tree(old_ws))

    def test_window_bridge_and_ui_contract(self):
        old_ws, old_staging = self._build_rich_format2("win-old", with_git=False)
        before_snap = _snapshot_tree(old_ws)
        backend = Aikb2PreviewBackend(old_ws, old_staging, self.root / "win-state")
        bridge = Aikb2JsBridge(backend)

        # Cancel folder dialog
        backend.set_backup_dialogs(lambda kind, **kw: None)
        self.assertEqual(bridge.convert_preview()["status"], "cancelled")

        # Preview via dialog, then cancel
        target = self.root / "win-new"
        backend.set_backup_dialogs(lambda kind, **kw: str(target))
        prep = bridge.convert_preview()
        self.assertEqual(prep["status"], "ready", prep)
        self.assertEqual(bridge.convert_cancel(prep["convert_id"])["status"], "cancelled")
        self.assertEqual(bridge.convert_run(prep["convert_id"])["status"], "error")
        self.assertEqual(bridge.open_finished_folder()["status"], "error")

        # Preview and convert via bridge
        prep = bridge.convert_preview()
        self.assertEqual(prep["status"], "ready", prep)
        renames = {
            f"work/{self.dot_project}": "v2-0-api",
            f"work/{self.long_project}": "long-project-short",
        }
        done = bridge.convert_run(prep["convert_id"], renames)
        self.assertEqual(done["status"], "ok", done)
        self.assertEqual(bridge.open_finished_folder()["status"], "ok")
        self.assertEqual(platform_dirs.configured_workspace(), target.resolve())
        self.assertIn(str(old_ws), done["way_back"])
        self.assertIn("not changed", done["way_back"].lower())
        self.assertEqual(before_snap, _snapshot_tree(old_ws))

        # Format 3 workspace refuses convert_preview
        f3_backend = Aikb2PreviewBackend(target, self.root / "f3-staging", self.root / "f3-state")
        f3_bridge = Aikb2JsBridge(f3_backend)
        f3_backend.set_backup_dialogs(lambda kind, **kw: str(self.root / "unused"))
        self.assertEqual(f3_bridge.convert_preview()["status"], "error")

        # UI HTML and JS invariants
        html = (APP / "aikb_app" / "ui" / "index.html").read_text(encoding="utf-8")
        js = (APP / "aikb_app" / "ui" / "backup_window.js").read_text(encoding="utf-8")
        self.assertIn('id="convert-copy-card"', html)
        # The page shows the card when this field says 2.
        self.assertIn("(STATE.migration_inspect?.compatibility || {}).workspace_format !== 2", html)
        self.assertEqual(bridge.get_overview()["migration_inspect"]["compatibility"]["workspace_format"], 2)
        # Card is inside panel-sync
        sync_start = html.index('id="panel-sync"')
        support_start = html.index('id="panel-support"')
        card_pos = html.index('id="convert-copy-card"')
        self.assertTrue(sync_start < card_pos < support_start)
        # Dialog is outside tab panels (after </main>)
        self.assertGreater(html.index('id="record-dialog"'), html.index("</main>"))
        # No innerHTML/outerHTML/insertAdjacentHTML in backup_window.js
        self.assertIsNone(re.search(r"\b(innerHTML|outerHTML|insertAdjacentHTML)\b", js))

    def test_windows_retry_io_and_no_gitattributes_creation(self):
        old_ws, _ = self._build_rich_format2("win-io-old", with_git=False)
        (old_ws / ".gitattributes").unlink()
        new_ws = self.root / "win-io-new"
        plan = convert.preview(old_ws, new_ws)
        renames = {
            f"work/{self.dot_project}": "v2-0-api",
            f"work/{self.long_project}": "long-project-short",
        }
        # Simulate transient PermissionError during os.rename on Windows
        real_rename = os.rename
        calls = {"n": 0}

        def flaky_rename(src, dst):
            calls["n"] += 1
            if calls["n"] == 1:
                raise PermissionError("antivirus lock")
            return real_rename(src, dst)

        with patch("os.rename", side_effect=flaky_rename):
            res = convert.convert(old_ws, new_ws, renames, plan["confirmation"])
        self.assertEqual(res["memories_imported"], len(plan["memories"]))
        self.assertGreaterEqual(calls["n"], 2)
        self.assertEqual((new_ws / ".gitattributes").read_text(encoding="utf-8"), "*.aikb-record -text\n")

    def test_native_format2_memories_md_and_undo_operation(self):
        """A fresh (non-migrated) format 2 workspace stores memories in personal/memories.md."""
        old_ws = self.root / "native-old"
        staging = self.root / "native-staging"
        svc = AikbM1Service(old_ws, staging)
        _apply_all(svc, svc.preview_typed("Prefer light theme", domain="personal", predicate="ui.theme"))
        self.assertTrue((old_ws / "personal" / "memories.md").is_file())
        new_ws = self.root / "native-new"
        plan = convert.preview(old_ws, new_ws)
        self.assertEqual([m["text"] for m in plan["memories"]], ["Ui theme: Prefer light theme"])
        self.assertNotIn("personal/memories.md", plan["notes"])
        res = convert.convert(old_ws, new_ws, {}, plan["confirmation"])
        self.assertFalse((new_ws / "personal" / "memories.md").exists())
        # Verify the imported operation can be undone as one operation via ledger.Store.undo_entry
        store = memory_store._store(new_ws)
        retract = store.undo_entry(res["operation_id"])
        self.assertEqual(retract["kind"], "retract")
        self.assertEqual(retract["operation"], res["operation_id"])


if __name__ == "__main__":
    unittest.main()
