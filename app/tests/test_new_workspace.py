"""Choosing a folder on the first screen."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import memory_store as ms, new_workspace, platform_dirs as pd, record_sync
from aikb_app.app import _ui_path
from aikb_app.main import WelcomeBridge
from test_record_sync import PRIVATE, git


class NewWorkspace(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        env = patch.dict(os.environ, {"AIKB_APP_HOME": str(self.base / "app"), "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(ms._stores.clear)
        self.opened = []

    def choose(self, path, create=False):
        return WelcomeBridge(self.opened.append).use_workspace(str(path), create)

    def works(self, root):
        self.assertEqual(_ui_path(root).name, "window.html")
        self.assertEqual(json.loads((root / ".aikb/workspace.json").read_text())["format_version"], 3)
        ms.add(root, "personal", "Tea")
        self.assertEqual([m["value"] for m in ms.recall(root, ["personal"])["memories"]], ["Tea"])

    def test_new_folder_is_ready_and_connects_to_a_repository_later(self):
        a = self.base / "AIKB"
        self.assertEqual(self.choose(a, create=True)["status"], "ok")
        self.assertEqual((self.opened, pd.configured_workspace()), ([a], a))
        self.assertEqual(git(a, "status", "--porcelain"), "")
        self.assertEqual(git(a, "rev-list", "--count", "HEAD").strip(), "1")
        self.works(a)
        git(self.base, "init", "-q", "--bare", "-b", "main", "remote.git")
        git(a, "remote", "add", "origin", str(self.base / "remote.git"))
        self.assertEqual(record_sync.sync(a, safety=PRIVATE)["status"], "synced")
        git(self.base, "clone", "-q", "remote.git", "b")
        self.assertEqual([m["value"] for m in ms.recall(self.base / "b", ["personal"])["memories"]], ["Tea"])
        self.assertEqual(self.choose(self.base / "b")["status"], "ok")  # the second computer

    def test_empty_folder_and_a_try_that_was_cut_short(self):
        for name in ("empty", "cut"):
            root = self.base / name
            root.mkdir()
            (root / ".DS_Store").write_bytes(b"x")
            if name == "cut":
                git(root, "init", "-q", "-b", "main")
            self.assertEqual(self.choose(root)["status"], "ok")
            self.works(root)

    def test_a_refused_first_commit_still_gives_a_whole_aikb(self):
        root = self.base / "signed"
        root.mkdir()
        rules = {"GIT_CONFIG_COUNT": "2", "GIT_CONFIG_KEY_0": "commit.gpgsign", "GIT_CONFIG_VALUE_0": "true",
                 "GIT_CONFIG_KEY_1": "gpg.program", "GIT_CONFIG_VALUE_1": str(self.base / "no-such-gpg")}
        with patch.dict(os.environ, rules):
            self.assertIsNone(new_workspace.prepare(root))
        self.assertIsNotNone(new_workspace.first_steps.look(root))
        ms.add(root, "personal", "Tea")
        self.assertEqual(ms.recall(root, {"personal"})["memories"][0]["value"], "Tea")

    def test_a_folder_with_other_files_is_left_alone(self):
        root = self.base / "documents"
        root.mkdir()
        (root / "letter.txt").write_text("dear")
        found = self.choose(root)
        self.assertEqual((found["status"], found["message"]), ("error", new_workspace.WORDS["other_files"]))
        self.assertEqual([p.name for p in root.iterdir()], ["letter.txt"])
        self.assertEqual((self.opened, pd.configured_workspace()), ([], None))

    def test_a_folder_inside_another_repository_is_left_alone(self):
        git(self.base, "init", "-q", "outer")
        (self.base / "outer/sub").mkdir()
        for _ in range(2):
            self.assertEqual(self.choose(self.base / "outer/sub")["message"], new_workspace.WORDS["nested"])
            self.assertEqual(list((self.base / "outer/sub").iterdir()), [])

    def test_1x_folder_opens_the_upgrade_and_changes_nothing(self):
        root = self.base / "old"
        (root / "_agents").mkdir(parents=True)
        for name in ("AGENTS.md", "_index.md", "_state.yaml"):
            (root / name).write_text("x")
        git(root, "init", "-q", "-b", "main")
        git(root, "add", "-A")
        git(root, "commit", "-qm", "1.x")
        self.assertEqual(self.choose(root)["status"], "ok")
        self.assertEqual(_ui_path(root).name, "upgrade.html")
        self.assertEqual(git(root, "status", "--porcelain"), "")

    def test_without_git(self):
        with patch.object(new_workspace.filelock, "git_executable", return_value=None):
            self.assertEqual(self.choose(self.base / "AIKB", create=True)["status"], "ok")
        self.assertFalse((self.base / "AIKB/.git").exists())
        self.works(self.base / "AIKB")


if __name__ == "__main__":
    unittest.main()
