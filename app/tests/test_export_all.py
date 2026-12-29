"""Leaving with everything: notes byte for byte, memories as text and JSON."""
import json
import os
from pathlib import Path
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from aikb_app import archive, export_all, memory_store as ms, new_workspace, platform_dirs as pd
from aikb_app.app import Aikb2JsBridge
from aikb_app.backend import Aikb2PreviewBackend
from aikb_app.storage.records import candidate
import test_connect_window
import test_upgrade_window
import test_window


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        env = patch.dict(os.environ, {"AIKB_APP_HOME": str(self.base / "app")})
        env.start()
        self.addCleanup(env.stop)
        self.root, self.out = self.base / "aikb", self.base / "out é"
        self.root.mkdir()
        self.out.mkdir()
        new_workspace.create(self.root)
        for scope, text in (("personal", "Tea, not coffee"), ("work/apollo", "We chose Rust.\nBecause of the memory rules é"), ("personal", "Gone soon")):
            ms.add(self.root, scope, text)
        by = {m["value"]: m["memory_id"] for m in ms.recall(self.root, ms.known_scopes(self.root))["memories"]}
        ms.replace(self.root, by["Tea, not coffee"], "Green tea")
        ms.delete(self.root, by["Gone soon"])
        (self.root / "notes/deep").mkdir(parents=True, exist_ok=True)
        (self.root / "notes/deep/é.md").write_bytes(b"# Why\r\nbecause\xff\n")


class Export(Base):
    def test_everything_is_there(self):
        before = sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob("*") if ".git" not in p.parts)
        done = export_all.write(self.root, self.out)
        folder = Path(done["folder"])
        self.assertEqual((folder / "notes/notes/deep/é.md").read_bytes(), b"# Why\r\nbecause\xff\n")
        data = json.loads((folder / "memories.json").read_text(encoding="utf-8"))
        rows = {m["text"]: m for m in data["memories"]}
        self.assertEqual(set(rows), {"Green tea", "We chose Rust.\nBecause of the memory rules é"})
        self.assertEqual([v["text"] for v in rows["Green tea"]["versions"]], ["Tea, not coffee", "Green tea"])
        self.assertTrue(all(v["at"] for m in rows.values() for v in m["versions"]))
        self.assertIn("- Green tea", (folder / "memories/personal.md").read_text(encoding="utf-8"))
        self.assertIn("- We chose Rust.\n  Because", (folder / "memories/work-apollo.md").read_text(encoding="utf-8"))
        everything = b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())
        self.assertNotIn(b"Gone soon", everything)
        self.assertFalse(any(p.name in (".git", ".aikb", "_records") for p in folder.rglob("*")))
        self.assertEqual((done["memories"], done["missing"], done["left_out"]), (2, [], []))
        self.assertEqual(before, sorted((str(p), p.stat().st_mtime_ns) for p in self.root.rglob("*") if ".git" not in p.parts))

    def test_twice_and_names_that_look_alike(self):
        ms.add(self.root, "work-apollo", "one")
        ms.add(self.root, "con", "two")
        first, second = (Path(export_all.write(self.root, self.out)["folder"]) for _ in "ab")
        self.assertNotEqual(first, second)
        names = [p.name.lower() for p in (first / "memories").iterdir()]
        self.assertEqual(sorted(names), ["con-.md", "personal.md", "work-apollo 2.md", "work-apollo.md"])
        text = "".join(p.read_text(encoding="utf-8") for p in (first / "memories").iterdir())
        self.assertIn("- one", text)
        self.assertIn("- two", text)

    def test_nothing_is_left_when_it_fails(self):
        def fail(phase):
            raise OSError("no")
        with self.assertRaises(OSError):
            export_all.write(self.root, self.out, step=fail)
        self.assertEqual(list(self.out.iterdir()), [])

    def test_not_inside_the_folder_and_not_without_space(self):
        with self.assertRaisesRegex(archive.ArchiveError, "outside"):
            export_all.write(self.root, self.root / "notes")
        with patch.object(export_all.shutil, "disk_usage", return_value=type("U", (), {"free": 10})), self.assertRaisesRegex(archive.ArchiveError, "space"):
            export_all.write(self.root, self.out)

    def test_what_is_missing_is_said(self):
        (self.root / "_records" / ("a" * 26 + ".aikb-record")).write_bytes(b"corrupted\n")
        (self.root / "locked.md").write_text("x")
        real = open
        with patch("builtins.open", lambda f, *a, **k: (_ for _ in ()).throw(PermissionError()) if str(f).endswith("locked.md") and "aikb-export" not in str(f) else real(f, *a, **k)):
            done = export_all.write(self.root, self.out)
        self.assertEqual((done["memories"], done["missing"], [one["path"] for one in done["left_out"]]), (2, [ms.WORDS["damaged_record"]], ["locked.md"]))
        said = (Path(done["folder"]) / "START-HERE.md").read_text(encoding="utf-8")
        self.assertIn(ms.WORDS["damaged_record"], said)
        self.assertIn("locked.md", said)
        self.assertNotIn("undecided", json.dumps(json.loads((Path(done["folder"]) / "memories.json").read_text(encoding="utf-8"))))

    @unittest.skipIf(os.name == "nt" or getattr(os, "geteuid", lambda: 1)() == 0, "permissions work differently")
    def test_a_folder_that_cannot_be_read_does_not_make_memories_undecided(self):
        sub = self.root / "_records/sub"
        sub.mkdir()
        sub.chmod(0)
        self.addCleanup(sub.chmod, 0o700)
        done = export_all.write(self.root, self.out)
        self.assertTrue(done["missing"])
        data = json.loads((Path(done["folder"]) / "memories.json").read_text(encoding="utf-8"))
        self.assertEqual([m.get("undecided") for m in data["memories"]], [None, None])

    def test_a_rejected_memory_stays_out(self):
        ms.add(self.root, "personal", "Not this one")
        with ms._open(self.root, save=True) as store:
            store.save(store.make(dict(kind="reject", candidate=candidate(ms._workspace_id(self.root), "personal", "Not this one"))))
        done = export_all.write(self.root, self.out)
        self.assertEqual((done["memories"], done["missing"]), (2, [ms.WORDS["rejected"]]))
        self.assertNotIn(b"Not this one", b"".join(p.read_bytes() for p in Path(done["folder"]).rglob("*") if p.is_file()))

    def test_two_versions_are_both_there(self):
        other = self.base / "other"
        shutil.copytree(self.root, other)
        green = next(m for m in ms.recall(self.root, {"personal"})["memories"])["memory_id"]
        ms.replace(self.root, green, "White tea")
        ms.replace(other, green, "Black tea")
        for file in (other / "_records").glob("*"):
            if file.is_file() and not (self.root / "_records" / file.name).exists():
                shutil.copy2(file, self.root / "_records")
        done = export_all.write(self.root, self.out)
        rows = json.loads((Path(done["folder"]) / "memories.json").read_text(encoding="utf-8"))["memories"]
        one = next(m for m in rows if m["id"] == green)
        self.assertTrue(one["undecided"])
        self.assertTrue("White tea" in one["text"] and "Black tea" in one["text"], one)
        self.assertEqual(done["missing"], [])

    @unittest.skipIf(os.name == "nt", "links need a setting there")
    def test_a_link_is_named_not_followed(self):
        (self.base / "secret").write_text("outside")
        (self.root / "link.md").symlink_to(self.base / "secret")
        done = export_all.write(self.root, self.out)
        self.assertEqual([one["path"] for one in done["left_out"]], ["link.md"])
        self.assertFalse(any(b"outside" in p.read_bytes() for p in Path(done["folder"]).rglob("*") if p.is_file() and p.name != "START-HERE.md"))


@unittest.skipUnless(test_window._find_chrome(), "no browser")
class Screen(test_upgrade_window.Browser, Base):
    until, see = test_connect_window.Connect.until, test_connect_window.Connect.see

    def test_export_from_the_window(self):
        back = Aikb2PreviewBackend(self.root, pd.staging_dir(), pd.state_dir())
        self.addCleanup(lambda: hasattr(back.m1, "note_warmup") and back.m1.note_warmup.close())
        back.set_backup_dialogs(lambda kind, **_: str(self.out) if kind == "folder" else None)
        self.browse(Aikb2JsBridge(back), "window.html")
        self.until("Boolean(window.__aikbPreviewReady && document.querySelector('#menu button.mi'))")
        self.cdp.eval("[...document.querySelectorAll('#menu button.mi')].find(b => b.textContent.includes('Sync')).click()")
        self.until("Boolean(document.getElementById('export-run'))")
        with patch.object(export_all, "reveal") as shown:
            self.cdp.eval("document.getElementById('export-run').click()")
            self.see("2 memories", "export-result")
            self.cdp.eval("document.getElementById('export-result').scrollIntoView({block: 'center'})")
            self.picture("export")
            self.cdp.eval("document.getElementById('export-show').click()")
            for _ in range(50):
                if shown.called:
                    break
                import time
                time.sleep(0.1)
        self.assertTrue(shown.called)


if __name__ == "__main__":
    unittest.main()
