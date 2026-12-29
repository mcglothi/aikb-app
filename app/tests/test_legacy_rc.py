import tempfile
import unittest
from pathlib import Path

from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.m1.mcp_adapter import AikbM1McpAdapter
from aikb_app.m1.service import AikbM1Service
from aikb_app.m3.sync_and_restore import export_portable_backup, restore_portable_backup


class LegacyRetrievalTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.ws = self.root / "workspace"
        self.write("_index.md", "# Index\nCanonical index marker\n")
        self.write("_state.yaml", "version: 1\n")
        self.write("projects/alpha.md", "# Alpha\n## Current State\nThe cedar workshop uses a copper hinge.\n")
        self.write("projects/beta.md", "# Beta\nThe cedar workshop uses a steel hinge.\n")
        self.write("personal/memories.md", "# My notes\r\nCedar personal note\r\n")
        self.write("_runtime/secret.md", "# Secret\nPrivate runtime cedar marker\n")
        self.write("projects/.private/note.md", "# Hidden\nCedar hidden marker\n")
        self.write("outside.md", "# Outside\nCedar root marker\n")
        self.backend = Aikb2PreviewBackend(self.ws, self.root / "stage", self.root / "state")

    def write(self, path, text):
        file = self.ws / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(text.encode())

    def upgrade(self):
        preview = self.backend.preview_migration()
        self.assertEqual(preview["status"], "ok", preview)
        result = self.backend.apply_migration(preview["preview_id"])
        self.assertIn(result["status"], ("ok", "conflict"), result)
        return self.backend.m1

    def test_explicit_scope_and_project_permissions_across_mcp(self):
        self.assertEqual(self.backend.assistant_retrieve("codex", "cedar")["status"], "denied")
        svc = self.upgrade()
        domains = svc.available_domains()
        self.assertIn("projects", domains)
        self.assertNotIn("_runtime", domains)
        self.assertEqual(svc.set_assistant_access("codex", mode="read-only", domains=["_runtime"])["status"], "error")
        self.assertEqual(svc.set_assistant_access("codex", mode="read-only", domains=["projects"], projects=["alpha"])["status"], "ok")
        response = svc.assistant_retrieve("codex", "cedar", domain="projects")
        self.assertEqual([m["target_file"] for m in response["matches"]], ["projects/alpha.md"])
        adapter = AikbM1McpAdapter(self.ws, self.root / "stage", "codex")
        text, error = adapter.aikb_search(query="cedar", domain="projects")
        self.assertFalse(error, text)
        self.assertIn("copper hinge", text)
        self.assertNotIn("steel hinge", text)
        self.assertEqual(svc.assistant_retrieve("codex", "cedar", domain="personal")["status"], "denied")
        svc.disconnect_assistant("codex")
        self.assertEqual(svc.assistant_retrieve("codex", "cedar")["status"], "denied")

    def test_legacy_files_survive_new_memory_approval_and_undo(self):
        svc = self.upgrade()
        original = (self.ws / "personal/memories.md").read_bytes()
        preview = svc.preview_typed("I prefer the blue toolkit", domain="personal")
        result = svc.apply_preview(preview["preview_id"], {preview["items"][0]["revision_key"]: "accept"})
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual((self.ws / "personal/memories.md").read_bytes(), original)
        self.assertTrue((self.ws / "personal/.aikb-memories/memories.md").is_file())
        svc.set_assistant_access("codex", mode="read-only", domains=["personal"])
        self.assertEqual(len(svc.assistant_retrieve("codex", "blue toolkit")["matches"]), 1)
        self.assertEqual(len(svc.assistant_retrieve("codex", "cedar personal")["matches"]), 1)
        svc.undo_receipt(result["receipt_id"])
        self.assertEqual(svc.assistant_retrieve("codex", "blue toolkit")["matches"], [])
        self.assertEqual((self.ws / "personal/memories.md").read_bytes(), original)

    def test_portable_backup_preserves_legacy_notes_and_reauthorizes(self):
        svc = self.upgrade()
        svc.set_assistant_access("codex", mode="read-only", domains=["projects"])
        archive = self.root / "portable.tar.gz"
        exported = export_portable_backup(self.ws, archive)
        self.assertEqual(exported["status"], "ok", exported)
        restored = self.root / "restored"
        staging = self.root / "restored-stage"
        response = restore_portable_backup(archive, restored, staging)
        self.assertEqual(response["status"], "ok", response)
        self.assertEqual((restored / "projects/alpha.md").read_bytes(), (self.ws / "projects/alpha.md").read_bytes())
        self.assertFalse((restored / "_runtime/secret.md").exists())
        self.assertFalse((restored / "projects/.private/note.md").exists())
        reopened = AikbM1Service(restored, staging)
        self.assertEqual(reopened.assistant_retrieve("codex", "cedar")["status"], "denied")
        reopened.set_assistant_access("codex", mode="read-only", domains=["projects"])
        self.assertEqual(len(reopened.assistant_retrieve("codex", "copper hinge")["matches"]), 1)

    def test_symlink_and_hidden_notes_excluded(self):
        svc = self.upgrade()
        external = self.root / "external.md"
        external.write_text("# External\nCedar external marker\n")
        try:
            (self.ws / "projects/link.md").symlink_to(external)
        except OSError:
            self.skipTest("symlink unavailable on this host")
        svc.set_assistant_access("codex", mode="read-only", domains=["projects"])
        result = svc.assistant_retrieve("codex", "cedar")
        self.assertEqual({entry["target_file"] for entry in result["matches"]}, {"projects/alpha.md", "projects/beta.md"})

    def test_ordinary_new_workspace_does_not_search_unapproved_markdown(self):
        svc = AikbM1Service(self.root / "new", self.root / "new-stage")
        note = svc.workspace_dir / "personal" / "unapproved.md"
        note.parent.mkdir()
        note.write_text("# Unapproved\nCedar unapproved marker\n")
        svc.set_assistant_access("codex", mode="read-only", domains=["personal"])
        self.assertEqual(svc.assistant_retrieve("codex", "cedar")["matches"], [])
