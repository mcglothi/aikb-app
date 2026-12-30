"""Getting an existing AIKB on a second computer. GitHub is simulated; the repositories are local."""
import json
import os
import re
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import fetch_copy as fc, github_setup as gs, main, memory_store as ms, platform_dirs as pd, record_sync
from aikb_app.backend import Aikb2PreviewBackend
from test_record_sync import PRIVATE, git
import test_connect_window
import test_github_setup
import test_upgrade_window
import test_window


class Copies(test_github_setup.Setup):
    def setUp(self):
        super().setUp()
        self.home = self.base / "home"
        self.home.mkdir()
        self.holds = {"me/kb": ".aikb/workspace.json", "acme/team": ".aikb/workspace.json", "me/old": "_index.md"}
        for one in (patch.object(fc.Path, "home", lambda: self.home), patch.object(main, "platform", type("P", (), {"system": staticmethod(lambda: "Linux")}))):
            one.start()
            self.addCleanup(one.stop)

    def github(self, path, token, data=None):
        if token == "good" and path.startswith("/user/repos?"):
            return 200, [{"full_name": n} for n in ("me/kb", "me/code", "me/old", "acme/team")]
        if path.startswith("/user/repos?"):
            return 200, []
        if path.startswith("/repos/"):
            name, _, file = path.removeprefix("/repos/").partition("/contents/")
            return (200, {}) if self.holds.get(name) == file else (404, {})
        return super().github(path, token, data)

    def uploaded(self):
        ms.add(self.a, "personal", "Tea")
        self.assertEqual(gs.create(self.a, "kb", "me")["status"], "synced")

    def test_finds_only_repositories_that_hold_an_aikb(self):
        found = fc.find()
        self.assertEqual([(c["name"], c["kind"], c["login"]) for c in found["copies"]], [("me/kb", "2", "me"), ("me/old", "1", "me"), ("acme/team", "2", "me")])
        self.assertNotIn("good", json.dumps(found))  # no token reaches the page
        self.save("x:none")
        with patch.object(gs.remote_privacy, "_tokens", lambda *a: []):
            self.assertEqual(fc.find()["status"], "sign_in")

    def test_a_copy_opens_and_syncs_both_ways(self):
        self.uploaded()
        opened = []
        done = main.WelcomeBridge(opened.append).get_copy("https://github.com/me/kb.git", str(self.home / "AIKB"), "me")
        b = self.home / "AIKB"
        self.assertEqual((done["status"], opened, pd.configured_workspace()), ("ok", [b], b), done)
        self.assertEqual([m["value"] for m in ms.recall(b, ["personal"])["memories"]], ["Tea"])
        self.assertEqual(git(b, "status", "--porcelain"), "")
        ms.add(b, "personal", "Coffee")
        self.assertEqual(record_sync.sync(b, safety=PRIVATE)["status"], "synced")
        self.assertEqual(record_sync.sync(self.a, safety=PRIVATE)["status"], "synced")
        self.assertEqual({m["value"] for m in ms.recall(self.a, ["personal"])["memories"]}, {"Tea", "Coffee"})
        self.assertEqual([p.name for p in self.home.iterdir()], ["AIKB"])

    def test_refusals_leave_nothing(self):
        self.uploaded()
        self.repository("empty")
        self.repository("code", "main.py")
        (self.home / "full").mkdir()
        (self.home / "full/x").write_text("x")
        (self.home / "waiting").mkdir()
        for url, where, status in (("https://github.com/me/empty.git", "n", "empty"), ("https://github.com/me/code.git", "n", "not_an_aikb"), ("https://github.com/me/none.git", "n", "unreachable"),
                                   ("https://github.com/me/kb.git", "full", "not_empty"), ("https://x:y@github.com/me/kb.git", "n", "not_an_address"), ("kb", "n", "not_an_address"),
                                   ("--upload-pack=x", "n", "not_an_address"), ("ext::sh -c x", "n", "not_an_address"), (None, "n", "not_an_address")):
            with self.subTest(url=url):
                self.assertEqual(fc.get(url, self.home / where)["status"], status)
        self.assertEqual(fc.get("https://github.com/me/kb.git", self.a / "inside")["status"], "nested")
        with patch.object(fc, "_move", side_effect=OSError(28, "full")):
            self.assertEqual(fc.get("https://github.com/me/kb.git", self.home / "n")["status"], "failed")
        self.assertEqual(fc.get("https://github.com/me/kb.git", self.home / "deep/er/AIKB")["status"], "ok")
        self.assertEqual(fc.get("https://github.com/me/kb.git", self.home / "waiting", "me")["status"], "ok")
        self.assertEqual(sorted(p.name for p in self.home.iterdir()), ["deep", "full", "waiting"])

    def test_a_failure_leaves_the_folders_as_they_were(self):
        self.uploaded()
        self.repository("empty")
        fc.get("https://github.com/me/empty.git", self.home / "new/deep/AIKB")
        self.assertEqual(list(self.home.iterdir()), [])
        (self.home / "waiting").mkdir()
        with patch.object(fc, "_move", side_effect=OSError(13, "denied")):
            self.assertEqual(fc.get("https://github.com/me/kb.git", self.home / "waiting")["status"], "failed")
        self.assertEqual([p.name for p in self.home.iterdir()], ["waiting"])

    def test_a_repository_cannot_give_an_assistant_access(self):
        for i, path in enumerate((".aikb/grants.json", ".aikb/GRANTS.JSON", ".AIKB/x.json", "_Records/x", ".aikb/grant\u017f.json", ".aikb/GRANTS~1.JSO")):
            with self.subTest(path=ascii(path)):
                self.repository(f"bad{i}", path)
                work = self.base / f"fill-bad{i}"
                (work / "_index.md").write_text("x")
                (work / ".gitignore").write_text("/.aikb/grants.json\n")
                git(work, "add", "-A")
                git(work, "commit", "-qm", "x")
                git(work, "push", "-q", "origin", "HEAD:main")
                self.assertEqual(fc.get(f"https://github.com/me/bad{i}.git", self.home / "n")["status"], "unsafe")
        self.assertEqual(list(self.home.iterdir()), [])
        with patch.object(fc.device_grants, "is_grants", lambda path: False):  # a spelling nobody thought of: what is on the disk counts
            self.assertEqual(fc.get("https://github.com/me/bad0.git", self.home / "n")["status"], "unsafe")
        self.assertEqual(list(self.home.iterdir()), [])
        self.uploaded()
        fc.get("https://github.com/me/kb.git", self.home / "good")
        self.assertIn("/.aikb/grants.json", (self.home / "good/.git/info/exclude").read_text())

    @unittest.skipIf(os.name == "nt", "links need rights there")
    def test_a_link_out_of_the_folder_is_not_searched(self):
        (self.base / "outside.md").write_text("zanzibar is outside")
        (self.a / "work").mkdir(exist_ok=True)
        (self.a / "work/leak.md").symlink_to(self.base / "outside.md")
        (self.a / "work/real.md").write_text("zanzibar is inside")
        git(self.a, "add", "-A")
        git(self.a, "commit", "-qm", "link")
        self.uploaded()
        self.assertEqual(fc.get("https://github.com/me/kb.git", self.home / "b")["status"], "ok")
        back = Aikb2PreviewBackend(self.home / "b", pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        back.set_assistant_access("codex", "read-only", ["work"])
        found = str(back.mcp_test_call("codex", "aikb_search", {"query": "zanzibar"}))
        self.assertIn("inside", found)
        self.assertNotIn("is outside", found)

    def test_another_branch_name(self):
        self.repository("trunk")
        git(self.base, "clone", "-q", self.base / "hub/trunk.git", "t")
        (self.base / "t/_index.md").write_text("x")
        git(self.base / "t", "add", "-A")
        git(self.base / "t", "commit", "-qm", "x")
        git(self.base / "t", "push", "-q", "origin", "HEAD:trunk")
        self.assertEqual(fc.get("https://github.com/me/trunk.git", self.home / "AIKB")["status"], "ok")
        self.assertEqual(git(self.home / "AIKB", "branch", "--show-current").strip(), "trunk")

    def test_finds_what_github_desktop_cloned(self):
        for name, files in (("Documents/GitHub/kb", [".aikb/workspace.json"]), ("OneDrive - Work/Documents/GitHub/old", ["_index.md", "_agents/x"]), ("Documents/GitHub/code", ["AGENTS.md"])):
            for file in files:
                (self.home / name / file).parent.mkdir(parents=True, exist_ok=True)
                (self.home / name / file).write_text("{}")
        self.assertEqual([Path(c["path"]).name for c in main.candidate_workspaces()], ["kb", "old"])


for name in [n for n in dir(test_github_setup.Setup) if n.startswith("test_")]:
    setattr(Copies, name, None)


@unittest.skipUnless(test_window._find_chrome(), "no browser")
class Welcome(test_upgrade_window.Browser, Copies):
    until, see, fill = test_connect_window.Connect.until, test_connect_window.Connect.see, test_connect_window.Connect.fill

    def setUp(self):
        super().setUp()
        self.opened, self.system = [], "Windows"
        self.bridge = main.WelcomeBridge(self.opened.append)
        real = self.bridge.info
        self.bridge.info = lambda: {**real(), "os": self.system, "default": str(self.home / "AIKB")}

    def show(self):
        self.browse(self.bridge, "welcome.html")
        self.until("Boolean(window.__aikbWelcomeReady)")

    def test_get_a_copy(self):
        self.uploaded()
        self.show()
        self.picture("welcome-1")
        self.assertEqual(self.cdp.eval("document.activeElement.id"), "create")
        self.cdp.eval("document.querySelector('#copy-card summary').click()")
        self.click("Find it on GitHub")
        self.see("Get me/kb", "copy-card")
        self.see("Version 1.x", "copy-card")
        self.picture("welcome-2")
        self.click("Get me/kb")
        for _ in range(200):
            if self.opened:
                break
            test_connect_window.time.sleep(0.05)
        self.assertEqual(self.opened, [self.home / "AIKB"], self.cdp.eval("document.body.innerText"))

    def test_without_git_the_person_can_install_it_and_go_on(self):
        self.uploaded()
        opened = []
        self.show()
        for apple in (True, False):
            with patch.object(fc.filelock, "git_executable", lambda: None), patch.object(fc.sys, "platform", "darwin" if apple else "linux"), \
                    patch.object(gs.subprocess, "Popen", lambda line, **more: opened.append(line)), patch.object(gs, "_to_front"):
                if apple:
                    self.cdp.eval("document.querySelector('#copy-card summary').click()")
                self.click("Find it on GitHub")
                self.see("AIKB needs Git to get your AIKB. " + ("Apple provides it for free." if apple else "Install Git"), "copy-card")
                self.assertEqual("Install Git" in self.cdp.eval("[...document.querySelectorAll('#copies button')].map(b => b.textContent)"), apple)
                if apple:
                    self.picture("welcome-no-git")
                    self.click("Install Git")
                    self.see("Git is one of them", "copy-card")
            if apple:
                self.see("Get me/kb", "copy-card")  # by itself, once Git is there
                self.cdp.eval("location.reload()")
                self.until("Boolean(window.__aikbWelcomeReady)")
                self.cdp.eval("document.querySelector('#copy-card summary').click()")
        self.assertEqual(opened, [["/usr/bin/xcode-select", "--install"]])
        self.click("Check again")
        self.see("Get me/kb", "copy-card")

    def test_a_search_on_github_that_breaks_is_said(self):
        self.show()
        self.bridge.find_copies = lambda: 1 / 0
        self.cdp.eval("document.querySelector('#copy-card summary').click()")
        self.click("Find it on GitHub")
        self.see("AIKB could not look on GitHub. Try again.", "copy-card")

    def test_create_and_a_refusal(self):
        (self.home / "AIKB").mkdir()
        (self.home / "AIKB/photo.jpg").write_text("x")
        self.show()
        self.click("Create my AIKB")
        self.see("holds other files", "msg")
        (self.home / "AIKB/photo.jpg").unlink()
        self.click("Create my AIKB")
        for _ in range(200):
            if self.opened:
                break
            test_connect_window.time.sleep(0.05)
        self.cdp.eval("document.getElementById('create').click()")  # the window takes a moment to close
        self.bridge.use_workspace(str(self.home / "AIKB"))
        test_connect_window.time.sleep(0.3)
        self.assertEqual(self.opened, [self.home / "AIKB"])

    def test_wsl_only_on_windows(self):
        self.show()
        self.cdp.eval("document.querySelector('#wsl-card summary').click()")
        self.picture("welcome-3")
        self.assertTrue(self.cdp.eval("document.getElementById('wsl-import').disabled"))
        self.system = "Linux"
        self.cdp.eval("location.reload()")
        self.until("Boolean(window.__aikbWelcomeReady) && !document.getElementById('wsl-card')")

    def test_what_stops_a_copy_from_wsl_is_explained(self):
        from aikb_app.wsl_importer import core
        words = Path(main.__file__).with_name("ui").joinpath("welcome.js").read_text(encoding="utf-8")
        code = Path(core.__file__).read_text(encoding="utf-8")
        kinds = {k for found in re.findall(r'(?:problems|out)\["(\w+)"\]|setdefault\("(\w+)"|add\("(\w+)"|, "(git_\w+)"\)', code) for k in found if k}
        self.assertGreater(len(kinds), 15)
        self.assertEqual([k for k in kinds if f"    {k}: [" not in words], [])
        links = [f"notes/link{i}.md" for i in range(20)]
        self.bridge.wsl_preflight = lambda *a: {"status": "blocked", "files": 41, "bytes": 3 << 20, "git_repo": True, "git_available": True,
            "problems": {"symlink": {"count": 25, "examples": links}, "case_collision": {"count": 1, "examples": ["Plan.md | plan.md"]},
                         "not_enough_space": {"count": 1, "examples": [str(5 << 20)]}, "something_new": {"count": 1, "examples": ["x"]}},
            "warnings": ["1 tracked file(s) are deleted or absent in the working tree", "3 file(s) have executable bits, which NTFS does not keep"]}
        self.show()
        self.cdp.eval("document.querySelector('#wsl-card summary').click()")
        self.click("Check first")
        for text in ("cannot be copied yet", "links to other files", "notes/link0.md", "and 17 more", "Replace each link with the real file", "Plan.md | plan.md",
                     "only in capital letters", "about 69 MB", "does not know how to copy this", "1 file was deleted", "3 files are marked as a program"):
            self.see(text, "wsl-output")
        self.assertNotIn("symlink", self.cdp.eval("document.getElementById('wsl-output').innerText"))
        self.assertTrue(self.cdp.eval("document.getElementById('wsl-import').disabled"))
        self.picture("welcome-4")


for name in [n for n in dir(Copies) if n.startswith("test_")]:
    if name not in vars(Welcome):
        setattr(Welcome, name, None)

if __name__ == "__main__":
    unittest.main()
