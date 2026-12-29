"""Connecting a new AIKB to a repository. GitHub is simulated; the repositories are local."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import github_setup as gs, memory_store as ms, new_workspace, record_sync, remote_privacy as rp, sync_frontend
from test_record_sync import git


class Setup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        config = self.base / "gitconfig"
        # every github.com/me/NAME is a local folder
        config.write_text(f'[url "{self.base.as_posix()}/hub/"]\n\tinsteadOf = https://github.com/me/\n\tinsteadOf = https://github.com/acme/\n')
        (self.base / "hub").mkdir()
        self.saved = self.base / "sign-ins"
        self.save("me:good", "work:other")
        with config.open("a") as more:
            more.write(f'[credential]\n\thelper = store --file \\"{self.saved.as_posix()}\\"\n')
        self.asked, self.names, self.private, self.group = [], [], "private", None
        for one in (patch.dict(os.environ, {"AIKB_APP_HOME": str(self.base / "app"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": str(config)}),
                    patch.object(gs, "_ask", self.github), patch.object(rp, "_tokens", lambda *a: ["old", "good", "other"]), patch.object(rp, "_tool", lambda name: None),
                    patch.object(rp, "look", lambda *a: (self.private, self.group)),
                    patch.object(sync_frontend.transport, "resolve_effective_push_urls", lambda root, remote: ["https://github.com/me/kb"]),
                    patch.object(sync_frontend.transport, "_detect_cloud_sync_for_repo", return_value=(None, False))):
            one.start()
            self.addCleanup(one.stop)
        self.addCleanup(ms._stores.clear)
        self.a = self.new("a")

    def save(self, *pairs):
        self.saved.write_bytes("".join(f"https://{pair}@github.com\n" for pair in pairs).encode())  # Git reads \r as part of the name

    def new(self, name):
        (self.base / name).mkdir()
        new_workspace.create(self.base / name)
        return self.base / name

    def repository(self, name, fill=None):
        git(self.base / "hub", "init", "-q", "--bare", "-b", "main", name + ".git")
        if fill:
            git(self.base, "clone", "-q", self.base / "hub" / (name + ".git"), "fill-" + name)
            at = self.base / ("fill-" + name)
            (at / fill).parent.mkdir(parents=True, exist_ok=True)
            (at / fill).write_text("x")
            git(at, "add", "-A")
            git(at, "commit", "-qm", "x")
            git(at, "push", "-q", "origin", "HEAD:main")

    def github(self, path, token, data=None):
        self.asked.append((path, token, data))
        if token not in ("good", "other"):
            return 401, {}
        if path == "/user":
            return 200, {"login": "me" if token == "good" else "work"}
        if data["name"] in self.names:
            return 422, {"errors": [{"message": "name already exists on this account"}]}
        self.repository(data["name"])
        return 201, {"name": data["name"]}

    def remote(self):
        return git(self.a, "remote").strip()

    def test_create_uploads_everything_so_far(self):
        ms.add(self.a, "personal", "Tea")
        self.assertEqual(gs.account(self.a), {"status": "ok", "logins": ["me", "work"]})
        done = gs.create(self.a, "aikb", "me")
        self.assertEqual((done["status"], done["connected"]), ("synced", True), done)
        self.assertEqual([one for one in self.asked if one[2]][0], ("/user/repos", "good", {"name": "aikb", "private": True, "auto_init": False, "description": "My AIKB"}))
        git(self.base, "clone", "-q", self.base / "hub/aikb.git", "b")
        self.assertEqual([m["value"] for m in ms.recall(self.base / "b", ["personal"])["memories"]], ["Tea"])
        self.assertEqual(gs.create(self.a, "again", "me")["status"], "has_remote")

    def test_uploads_as_the_account_that_was_chosen(self):
        self.save("work:other", "me:good")  # left alone, Git would use the first one
        self.assertEqual(gs.create(self.a, "aikb", "me")["status"], "synced")
        self.assertEqual(sync_frontend._credential(self.a, "https://github.com/me/aikb.git"), "good")
        self.assertEqual(sync_frontend._credential(self.new("other"), "https://github.com/me/aikb.git"), "other")  # other folders are untouched

    def test_nothing_is_created_when_git_uses_another_account(self):
        self.save("work:other")
        found = gs.create(self.a, "aikb", "me")
        self.assertEqual(found["status"], "other_account")
        self.assertIn("me", found["message"])
        self.assertFalse([one for one in self.asked if one[0] == "/user/repos"])
        self.assertEqual(git(self.a, "config", "--local", "--list").count("credential"), 0)

    def test_git_that_was_never_told_about_gh(self):
        self.save()
        tool = self.base / "gh"
        tool.write_text('#!/bin/sh\ncase "$1 $2" in\n"auth token") echo good;;\n"auth git-credential") [ "$3" = get ] && printf "username=me\\npassword=good\\n";;\nesac\n')
        tool.chmod(0o755)
        with patch.object(rp, "_tool", lambda name: str(tool)):
            self.assertEqual(gs.create(self.a, "aikb", "me")["status"], "synced")
            self.assertEqual(sync_frontend._credential(self.a, "https://github.com/me/aikb.git"), "good")
    if os.name == "nt":
        test_git_that_was_never_told_about_gh = unittest.skip("the stand-in for gh is a shell script")(test_git_that_was_never_told_about_gh)

    def test_an_aikb_from_before_git_was_installed(self):
        root = self.base / "early"
        root.mkdir()
        with patch.object(new_workspace.filelock, "git_executable", return_value=None):
            new_workspace.create(root)
            self.assertEqual(gs.create(root, "early", "me")["status"], "no_git")
        ms.add(root, "personal", "Tea")
        self.assertEqual(gs.create(root, "early", "me")["status"], "synced")
        (self.base / "a/inner").mkdir()
        ms.create_workspace(self.base / "a/inner")
        self.assertEqual(gs.create(self.base / "a/inner", "inner", "me")["status"], "nested")

    def test_create_refusals_leave_the_folder_alone(self):
        self.names = ["aikb"]
        for name, login, status in (("aikb", "me", "name_taken"), ("../x", "me", "bad_name"), ("", "me", "bad_name"), (None, "me", "bad_name"),
                                    ("kb", "someone-else", "sign_in")):
            self.assertEqual(gs.create(self.a, name, login)["status"], status)
        for code, status in ((403, "not_allowed"), (0, "offline"), (503, "offline")):
            with patch.object(gs, "_ask", lambda path, token, data=None, c=code: (200, {"login": "me"}) if path == "/user" else (c, {})):
                self.assertEqual(gs.create(self.a, "kb", "me")["status"], status)
        with patch.object(rp, "_tokens", lambda *a: []):
            self.assertEqual(gs.create(self.a, "kb", "me")["status"], "sign_in")
        self.assertEqual(self.remote(), "")

    def test_what_is_in_the_repository_decides(self):
        other = self.new("other")
        self.repository("other")
        self.assertEqual(gs.connect(other, "https://github.com/me/other.git")["status"], "synced")
        self.repository("code", "main.c")
        self.repository("old", "_index.md")
        self.repository("empty")
        for name, status in (("other", "other_aikb"), ("code", "other_files"), ("old", "old_aikb"), ("missing", "unreachable")):
            with self.subTest(name):
                self.assertEqual(gs.connect(self.a, f"https://github.com/me/{name}.git")["status"], status)
                self.assertEqual(self.remote(), "")
                self.assertFalse((self.a / ".git/FETCH_HEAD").exists())
        self.assertEqual(gs.connect(self.a, "https://github.com/me/empty.git")["status"], "synced")
        git(self.a, "remote", "remove", "origin")
        self.assertEqual(gs.connect(self.a, "https://github.com/me/empty.git")["status"], "synced")  # the same AIKB again

    def test_only_a_private_repository(self):
        self.repository("kb")
        for self.private in ("public", "internal", "unknown", "sso"):
            self.assertEqual(gs.connect(self.a, "https://github.com/me/kb.git")["status"], "not_private")
            self.assertEqual((self.remote(), git(self.base / "hub/kb.git", "for-each-ref")), ("", ""))
        self.private, self.group = "private", "acme"
        for shared_with in (None, "rivals"):
            found = gs.connect(self.a, "https://github.com/acme/kb.git", "me", shared_with)
            self.assertEqual((found["status"], found["organization"], found.get("connected")), ("organization", "acme", None))
            self.assertEqual((self.remote(), git(self.base / "hub/kb.git", "for-each-ref")), ("", ""))
            self.assertNotIn("credential", git(self.a, "config", "--local", "--list"))
        self.assertEqual(gs.connect(self.a, "https://github.com/acme/kb.git", "me", "acme")["status"], "synced")

    def test_a_yes_for_a_repository_that_is_refused_is_forgotten(self):
        self.repository("kb", "readme.txt")
        self.group = "acme"
        self.assertEqual(gs.connect(self.a, "https://github.com/acme/kb.git", "me", "acme")["status"], "other_files")
        self.assertFalse(sync_frontend.platform_dirs.load_config().get("shared_repositories"))
        self.assertEqual(self.remote(), "")

    def test_a_refused_first_commit_is_explained(self):
        root = self.base / "b"
        root.mkdir()
        with patch.object(new_workspace.filelock, "git_executable", lambda *a, **k: None):
            new_workspace.create(root)
        with patch.object(record_sync, "_commit", side_effect=record_sync.Stop("commit_refused")):
            done = gs.connect(root, "https://github.com/me/kb.git", "me")
        self.assertEqual((done["status"], done["message"]), ("commit_refused", record_sync.WORDS["commit_refused"]))

    def test_no_branch_is_said_before_anything_is_created(self):
        git(self.a, "checkout", "-q", "--detach")
        for found in (gs.create(self.a, "aikb", "me"), gs.connect(self.a, "https://github.com/me/kb.git", "me")):
            self.assertEqual(found["status"], "no_branch")
        self.assertFalse([one for one in self.asked if one[2]])

    def test_upload_that_fails_after_creating_can_be_tried_again(self):
        with patch.object(gs, "_inside", side_effect=gs.Stop("offline")):
            found = gs.create(self.a, "aikb", "me")
        self.assertIn("me/aikb is on GitHub, and it is empty", found["message"])
        self.assertEqual(self.remote(), "")
        self.assertEqual(gs.connect(self.a, "https://github.com/me/aikb.git", "me")["status"], "synced")

    def test_an_error_page_that_breaks_off(self):
        class Broken(gs.error.HTTPError):
            def read(self, *a):
                raise gs.HTTPException("cut")
        self.doCleanups()  # the real _ask
        with patch.object(gs.request, "build_opener") as opener:
            opener.return_value.open.side_effect = Broken("https://api.github.com/user", 502, "Bad Gateway", None, None)
            self.assertEqual(gs._ask("/user", "t"), (502, {}))

    def test_addresses(self):
        for url in ("", None, "/srv/kb.git", "https://name:secret@github.com/me/kb", "--upload-pack=x", "https://github.com/me"):
            self.assertEqual(gs.connect(self.a, url)["status"], "not_an_address")
        self.assertEqual(self.remote(), "")


if __name__ == "__main__":
    unittest.main()
