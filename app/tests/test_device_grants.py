"""The access list never goes into a commit, and asking Git about it is not paid for at every call."""
import os
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from aikb_app import device_grants, filelock


@unittest.skipUnless(filelock.git_executable(), "needs Git")
class Remembered(unittest.TestCase):
    def setUp(self):
        plain = mock.patch.dict(os.environ)  # this computer may have Git set up in an unusual way
        plain.start()
        self.addCleanup(plain.stop)
        for name in [n for n in os.environ if n.upper().startswith("GIT_")]:
            del os.environ[name]
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve() / "AIKB"
        (self.root / ".aikb").mkdir(parents=True)
        (self.root / device_grants.GRANTS).write_text("{}")
        self.git("init", "-q")
        (self.root / "note.md").write_text("tea\n")
        self.git("add", "note.md")
        self.assertIsNone(device_grants.ensure_local_exclusion(self.root))
        self.settle()

    def git(self, *args):
        subprocess.run([filelock.git_executable(), *args], cwd=self.root, check=True, capture_output=True)

    def settle(self):
        """As if Git wrote its index an hour ago."""
        old = time.time() - 3600
        os.utime(self.root / ".git" / "index", (old, old))

    def asked(self):
        """The answer, and whether Git was asked for it."""
        with mock.patch.object(device_grants, "_ask_git", wraps=device_grants._ask_git) as ask:
            return device_grants.git_problem(self.root), ask.call_count

    def test_the_message_says_what_to_do_and_that_works(self):
        (self.root / ".gitignore").write_text("*.log\n!.aikb/*.json\n")
        problem = device_grants.ensure_local_exclusion(self.root)
        self.assertEqual(problem, device_grants.NOT_IGNORED)
        self.assertIn("Add the line /.aikb/grants.json at the end", problem)
        with (self.root / ".gitignore").open("a") as f:
            f.write("/.aikb/grants.json\n")
        self.assertIsNone(device_grants.ensure_local_exclusion(self.root))

    def test_asked_once(self):
        self.assertEqual(self.asked(), (None, 1))
        self.assertEqual([self.asked() for _ in range(3)], [(None, 0)] * 3)

    def test_every_change_that_matters_is_noticed(self):
        changes = {
            "tracked": lambda: self.git("add", "-f", device_grants.GRANTS),
            "tracked under other capitals": lambda: self.git("update-index", "--add", "--cacheinfo", "100644," + self.blob() + ",.aikb/Grants.json"),
            "tracked under another spelling": lambda: self.git("update-index", "--add", "--cacheinfo", "100644," + self.blob() + ",.aikb/grant\u017f.json"),
            "let in by .gitignore": lambda: (self.root / ".gitignore").write_text("!/.aikb/grants.json\n"),
            "let in beside the file": lambda: (self.root / ".aikb" / ".gitignore").write_text("!grants.json\n"),
            "our line removed": lambda: (self.root / ".git" / "info" / "exclude").write_text("# none\n"),
        }
        undo = {
            "tracked": lambda: self.git("rm", "-q", "--cached", device_grants.GRANTS),
            "tracked under other capitals": lambda: self.git("update-index", "--force-remove", ".aikb/Grants.json"),
            "tracked under another spelling": lambda: self.git("update-index", "--force-remove", ".aikb/grant\u017f.json"),
            "let in by .gitignore": lambda: (self.root / ".gitignore").unlink(),
            "let in beside the file": lambda: (self.root / ".aikb" / ".gitignore").unlink(),
            "our line removed": lambda: (self.root / ".git" / "info" / "exclude").write_text(device_grants.EXCLUSION + "\n"),
        }
        for name, change in changes.items():
            with self.subTest(name):
                self.settle()
                self.asked()
                self.assertEqual(self.asked(), (None, 0))
                change()
                self.settle()  # so that the change itself must be seen, not how new it is
                self.assertTrue(self.asked()[0], "noticed at once")
                self.assertTrue(self.asked()[0], "a problem is never remembered as clean")
                undo[name]()
                self.assertIsNone(self.asked()[0])

    def blob(self):
        out = subprocess.run([filelock.git_executable(), "hash-object", "-w", "note.md"], cwd=self.root, check=True, capture_output=True)
        return out.stdout.decode().strip()

    def test_an_index_written_a_moment_ago_is_not_trusted(self):
        self.git("add", "note.md")
        os.utime(self.root / ".git" / "index")
        self.assertEqual([self.asked()[1] for _ in range(3)], [1, 1, 1])

    def test_a_clean_answer_lasts_a_minute(self):
        self.asked()
        key, when = device_grants._CLEAN[self.root]
        for age, times in ((30, 0), (61, 1)):
            device_grants._CLEAN[self.root] = (key, time.monotonic() - age)
            self.assertEqual(self.asked()[1], times, age)
        device_grants._CLEAN[self.root] = (key, time.monotonic() + 500)  # the clock was set back
        self.assertEqual(self.asked()[1], 1)

    def test_a_fresh_answer_is_always_asked_for(self):
        self.asked()
        with mock.patch.object(device_grants, "_ask_git", return_value="no") as ask:
            self.assertEqual(device_grants.git_problem(self.root, fresh=True), "no")
        self.assertEqual(ask.call_count, 1)
        self.assertEqual(self.asked()[1], 1, "what was known before no longer counts")

    def test_only_the_plain_case_is_remembered(self):
        """Otherwise something not looked at here could change the answer."""
        def add(rel, text):
            def change(root):
                path = root / rel
                path.write_text((path.read_text() if path.exists() else "") + text)
            return change
        def own_list(root):
            (root / ".git" / "info" / "exclude").write_text("")
            (root / "mine").write_text("grants.json\n")
            add(".git/config", "[core]\n\texcludesFile = " + (root / "mine").as_posix() + "\n")(root)
        cases = {
            "another index": ({"GIT_INDEX_FILE": "INDEX"}, lambda root: None),
            "settings in the environment": ({"GIT_CONFIG_COUNT": "0"}, lambda root: None),
            "hidden by the person's own list": ({}, own_list),
            "something let back in": ({}, add(".gitignore", "!/.aikb/OTHER.json\n")),
            "settings from another file": ({}, add(".git/config", "[include]\n\tpath = other\n")),
            "settings for this folder": ({}, add(".git/config.worktree", "")),
            "another top folder": ({}, lambda root: add(".git/config", "[core]\n\tworktree = " + root.as_posix() + "\n")(root)),
        }
        for name, (env, change) in cases.items():
            with self.subTest(name):
                self.setUp()
                change(self.root)
                env = {k: str(self.root / ".git" / "index") if v == "INDEX" else v for k, v in env.items()}
                with mock.patch.dict(os.environ, env):
                    self.assertEqual([self.asked() for _ in range(2)], [(None, 1)] * 2)

    def test_changed_while_git_was_answering(self):
        real = device_grants._ask_git
        def slow(git, root):
            answer = real(git, root)
            self.git("add", "-f", device_grants.GRANTS)
            self.settle()
            return answer
        with mock.patch.object(device_grants, "_ask_git", slow):
            device_grants.git_problem(self.root)
        self.assertTrue(device_grants.git_problem(self.root))

    def test_a_link_is_asked_about_every_time(self):
        ignore = self.root / ".git" / "info" / "exclude"
        ignore.rename(self.root / "elsewhere")
        try:
            ignore.symlink_to(self.root / "elsewhere")
        except OSError:
            self.skipTest("no links here")
        old = time.time() - 3600
        if os.utime in os.supports_follow_symlinks:
            os.utime(ignore, (old, old), follow_symlinks=False)
        self.assertEqual([self.asked()[1] for _ in range(2)], [1, 1])

    def test_git_failing_is_a_problem(self):
        self.asked()
        self.git("config", "core.repositoryformatversion", "99")
        self.assertTrue(self.asked()[0])


if __name__ == "__main__":
    unittest.main()
