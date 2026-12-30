import contextlib
import errno
import io
import json
import os
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from aikb_app import cli, platform_dirs, sync_frontend
from aikb_app.m1.service import AikbM1Service


def git(folder, *args):
    result = subprocess.run(["git", "-c", "user.name=AIKB Test", "-c", "user.email=aikb-test@example.invalid",
                             "-c", "core.hooksPath=/dev/null", *args], cwd=folder, capture_output=True, text=True, check=True)
    return result.stdout.strip()


class SyncIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.a = self.root / "a"
        self.a.mkdir()
        self.remote = self.root / "remote.git"
        git(self.root, "init", "--bare", "-q", str(self.remote))
        git(self.a, "init", "-q", "-b", "main")
        git(self.a, "remote", "add", "origin", str(self.remote))

    def test_only_this_folder_is_looked_at(self):
        other = self.root / "other"
        git(self.root, "init", "-q", str(other))
        with mock.patch.dict(os.environ, {"GIT_DIR": str(other / ".git")}):  # as inside a Git hook
            self.assertEqual(sync_frontend._git(self.a, "remote", "get-url", "origin").stdout.strip(), str(self.remote))

    def service(self, path):
        return AikbM1Service(path, self.root / (path.name + "-stage"))

    def accept(self, service, text, scope):
        preview = service.preview_typed(text, domain=scope)
        item = preview["items"][0]
        self.assertEqual(service.apply_preview(preview["preview_id"], {item["revision_key"]: "accept"})["status"], "ok")

    def commit(self, path, file, content):
        target = path / file
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
        git(path, "add", file)
        git(path, "commit", "-qm", "reviewed fixture")

    def private(self, url):
        self.assertEqual(url, str(self.remote))
        return "private"

    def test_grants_excluded_and_two_device_sync(self):
        service = self.service(self.a)
        service.set_assistant_access("codex", mode="read-write", domains=["personal"])
        git(self.a, "add", ".aikb/workspace.json")
        git(self.a, "commit", "-qm", "format marker")
        self.assertEqual(git(self.a, "check-ignore", ".aikb/grants.json"), ".aikb/grants.json")
        self.assertEqual(git(self.a, "status", "--porcelain"), "")
        git(self.a, "push", "-q", "origin", "main")
        b = self.root / "b"
        git(self.root, "clone", "-q", "-b", "main", str(self.remote), str(b))
        second = self.service(b)
        self.assertEqual(second.assistant_retrieve("codex", "test")["status"], "denied")
        self.commit(self.a, "personal/note.md", "# A reviewed note\n")
        self.assertEqual(sync_frontend.sync(self.a, resolver=self.private)["status"], "ready_to_push")
        self.assertEqual(sync_frontend.sync(self.a, push=True, resolver=self.private)["status"], "pushed")
        self.assertEqual(sync_frontend.sync(b, resolver=self.private)["status"], "pulled_ff")
        self.assertEqual((b / "personal/note.md").read_text(), "# A reviewed note\n")

    def test_grants_from_the_remote_never_replace_the_ones_here(self):
        """Mac and Windows take Grants.json for grants.json, and Git replaces a file it ignores."""
        self.service(self.a).set_assistant_access("codex", mode="read-write", domains=["personal"])
        git(self.a, "add", ".aikb/workspace.json")
        git(self.a, "commit", "-qm", "format marker")
        git(self.a, "push", "-q", "origin", "main")
        mine, start = (self.a / ".aikb/grants.json").read_bytes(), git(self.a, "rev-parse", "HEAD").strip()
        theirs = self.root / "theirs.json"
        theirs.write_text('{"assistants": {"codex": {"mode": "read", "domains": ["personal", "work"]}}}')
        blob = git(self.a, "hash-object", "-w", str(theirs)).strip()
        for name in ("Grants.json", "grant\u017f.json", "grants.json"):
            with self.subTest(name=ascii(name)):
                index = {**os.environ, "GIT_INDEX_FILE": str(self.root / "index")}
                run = lambda *args: subprocess.run(["git", *args], cwd=self.a, env=index, capture_output=True, text=True, check=True).stdout.strip()
                run("read-tree", start)
                run("-c", "core.ignorecase=false", "update-index", "--add", "--cacheinfo", f"100644,{blob},.aikb/{name}")
                commit = git(self.a, "commit-tree", run("write-tree"), "-p", start, "-m", "x").strip()
                git(self.a, "push", "-q", "-f", "origin", f"{commit}:main")
                self.assertEqual(sync_frontend.sync(self.a, resolver=self.private)["status"], "device_grants_in_git")
                self.assertEqual((self.a / ".aikb/grants.json").read_bytes(), mine)

    def test_format_two_sync_refuses_a_stale_workspace(self):
        self.service(self.a)
        marker = self.a / ".aikb/workspace.json"
        self.assertEqual(json.loads(marker.read_text())["format_version"], 2)
        git(self.a, "add", ".")
        git(self.a, "commit", "-qm", "format marker")
        current = self.root / "current"
        current.mkdir()
        with mock.patch.dict(os.environ, {"AIKB_APP_HOME": str(self.root / "app-home")}):
            platform_dirs.remember_workspace(current)
            token = platform_dirs.workspace_client.set("desktop")
            try:
                with mock.patch.object(sync_frontend.transport, "sync_workspace_with_remote") as sync:
                    result = sync_frontend.sync(self.a, resolver=self.private)
                    self.assertEqual(result["status"], "error", result)
                    self.assertIn("folder changed", result["message"])
                    sync.assert_not_called()
            finally:
                platform_dirs.workspace_client.reset(token)

    def test_push_safety_and_sync_work_without_statvfs(self):
        """Windows has no os.statvfs. Remove it here so every platform catches a regression."""
        self.service(self.a)
        git(self.a, "add", ".aikb/workspace.json")
        git(self.a, "commit", "-qm", "format marker")
        git(self.a, "push", "-q", "origin", "main")
        # Hidden from the sync module only: on POSIX, shutil.disk_usage itself needs the real one.
        windows_os = types.SimpleNamespace(**{k: v for k, v in vars(os).items() if k != "statvfs"})
        with mock.patch.object(sync_frontend.transport, "os", windows_os):
            self.assertIn("allowed", sync_frontend.check_safety(self.a, resolver=self.private))
            self.assertEqual(sync_frontend.sync(self.a, resolver=self.private)["status"], "up_to_date")

    @unittest.skipIf(os.name == "nt", "Windows enforces this itself")
    def test_backup_flushes_through_a_writable_handle(self):
        """Windows rejects fsync on a read-only handle. Enforce the same rule on POSIX."""
        import fcntl
        def strict_fsync(fd):
            if fcntl.fcntl(fd, fcntl.F_GETFL) & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(errno.EBADF, "Bad file descriptor")
        self.service(self.a)
        with mock.patch.object(os, "fsync", strict_fsync):
            result = sync_frontend.transport.export_portable_backup(self.a, self.root / "backup.tar.gz")
        self.assertEqual(result["status"], "ok", result)

    def test_cli_exit_code_follows_sync_status(self):
        args = ["--workspace", str(self.a), "sync"]
        for status, code in (("merged_clean", 0), ("pulled_ff", 0), ("merged_upload_blocked", 1), ("conflict_preserved", 1)):
            with mock.patch("aikb_app.cli.Aikb2PreviewBackend") as backend, contextlib.redirect_stdout(io.StringIO()):
                backend.return_value.sync_committed.return_value = {"status": status}
                self.assertEqual(cli.main(args), code, status)

    def test_offline_memories_in_different_scopes_merge(self):
        """Each device accepts a memory in its own scope while offline; no file overlaps."""
        first = self.service(self.a)
        git(self.a, "add", ".aikb/workspace.json")
        git(self.a, "commit", "-qm", "format marker")
        git(self.a, "push", "-q", "origin", "main")
        b = self.root / "b"
        git(self.root, "clone", "-q", "-b", "main", str(self.remote), str(b))
        second = self.service(b)
        for svc, path, scope, text in ((first, self.a, "personal", "Rygel prefers caf\u00e9 \u2603 tea"),
                                       (second, b, "work", "Rygel ships on Tuesday \u2014 always")):
            self.accept(svc, text, scope)
            git(path, "add", "-A")
            git(path, "commit", "-qm", f"accept {scope}")
        self.assertEqual(sync_frontend.sync(self.a, push=True, resolver=self.private)["status"], "pushed")
        result = sync_frontend.sync(b, push=True, resolver=self.private)
        self.assertEqual(result["status"], "merged_clean", result)
        self.assertEqual(git(b, "status", "--porcelain"), "")
        self.assertEqual(sync_frontend.sync(self.a, resolver=self.private)["status"], "pulled_ff")
        self.assertEqual(git(self.a, "rev-parse", "HEAD^{tree}"), git(b, "rev-parse", "HEAD^{tree}"))

    def test_remote_without_format_marker_blocks_push(self):
        self.commit(self.a, "README.md", "# Legacy workspace")
        git(self.a, "push", "-q", "origin", "main")
        before = git(self.a, "rev-parse", "HEAD")
        self.service(self.a)
        git(self.a, "add", ".aikb/workspace.json")
        git(self.a, "commit", "-qm", "migrated format")
        result = sync_frontend.sync(self.a, push=True, resolver=self.private)
        self.assertEqual(result["status"], "readonly_unverified_remote", result)
        self.assertFalse(result["pushed"])
        self.assertEqual(git(self.a, "ls-remote", "origin", "refs/heads/main").split()[0], before)

    def test_tracked_grants_denied_and_embedded_credential_not_returned(self):
        svc = self.service(self.a)
        git(self.a, "add", "-f", ".aikb/grants.json")
        self.assertEqual(svc.set_assistant_access("codex", mode="read-only", domains=["personal"])["status"], "error")
        self.assertEqual(svc.assistant_retrieve("codex", "")["status"], "denied")
        git(self.a, "remote", "set-url", "origin", "https://synthetic-secret@example.invalid/team/repo.git")
        result = sync_frontend.check_safety(self.a)
        self.assertEqual(result["status"], "unsafe_remote_credentials")
        self.assertNotIn("synthetic-secret", str(result))

    def test_migrated_workspace_requires_confirmation_before_sync(self):
        self.service(self.a)
        marker = self.a / ".aikb/workspace.json"
        data = json.loads(marker.read_text())
        data["migrated_from_format"] = 1
        marker.write_text(json.dumps(data))
        git(self.a, "add", ".aikb/workspace.json")
        git(self.a, "commit", "-qm", "format marker")
        git(self.a, "push", "-q", "origin", "main")
        self.assertEqual(sync_frontend.sync(self.a, resolver=self.private)["status"], "legacy_clients_unverified")
        self.assertEqual(sync_frontend.sync(self.a, legacy_clients_ready=True, resolver=self.private)["status"], "up_to_date")
