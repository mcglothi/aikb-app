"""Exercise preserved readers against synthetic files, without touching their state."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app.storage.ledger import Store
from aikb_app.storage.records import new_id

HERE = Path(__file__).resolve().parent


def module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    result = importlib.util.module_from_spec(spec)
    sys.modules[name] = result
    spec.loader.exec_module(result)
    return result


class Scanners(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.root = self.base / "workspace"
        (self.root / "personal").mkdir(parents=True)
        (self.root / "personal" / "note.md").write_bytes(
            b"# Note\n\nscannerneedle synthetic positive control for the Markdown reader.\n")
        s = Store.create(self.root, self.base / "state")
        s.save(s.make({"kind": "add", "memory": new_id(), "scope": "personal", "value": "scannerneedle recordonly"}))

    def test_common_markdown_scanners(self):
        import glob
        self.assertEqual(list(self.root.rglob("*.md")), [self.root / "personal" / "note.md"])
        self.assertEqual(glob.glob(str(self.root / "**" / "*.md"), recursive=True),
                         [str(self.root / "personal" / "note.md")])
        if shutil.which("rg"):
            result = subprocess.check_output(["rg", "--files", "-g", "*.md"], cwd=self.root, text=True)
            self.assertEqual([Path(p).as_posix() for p in result.splitlines()], ["personal/note.md"])

    def test_desktop_legacy_reader(self):
        # Load the shipped screening and reader modules in an isolated
        # process; disable bytecode writes to application directories.
        script = '''
import sys
from pathlib import Path
app, root = map(Path, sys.argv[1:])
sys.path.insert(0, str(app))
from aikb_app import legacy_markdown as legacy
meta = {"format_version": 2, "migrated_from_format": 1}
results = legacy.search(root, meta, "scannerneedle", [], domains={"personal", "work", "legacy-root"},
                                   domain=None, project=None, projects=None)
assert [r["target_file"] for r in results] == ["personal/note.md"], results
[record] = (root / "_records").glob("*.aikb-record")
assert not legacy.is_legacy_note(root, record, {"_records", "personal", "work", "legacy-root"})
misplaced = root / "personal/hidden.aikb-record"
misplaced.write_bytes(record.read_bytes())
assert not legacy.is_legacy_note(root, misplaced, {"personal"})
assert [r["target_file"] for r in legacy.search(root, meta, "scannerneedle", [], domains={"personal"},
    domain=None, project=None, projects=None)] == ["personal/note.md"]
'''
        subprocess.run([sys.executable, "-B", "-c", script, str(HERE.parent), str(self.root)], check=True, cwd=HERE)

    def test_aikb_1x_search_indexer(self):
        # Use copied indexer and synthetic DB. Replace only embeddings and
        # unrelated telemetry refresh; no model or real AIKB content required.
        aikb = os.environ.get("AIKB_ROOT")
        if not aikb:
            self.skipTest("set AIKB_ROOT to a readable 1.x source checkout")
        source = Path(aikb) / "_tools" / "aikb-search" / "indexer.py"
        if not source.is_file():
            self.skipTest("1.x indexer source unavailable")
        tool = self.root / "_tools" / "aikb-search"
        tool.mkdir(parents=True)
        shutil.copyfile(source, tool / "indexer.py")
        shutil.copyfile(source.with_name("usage_stats.py"), tool / "usage_stats.py")
        interpreter = os.environ.get("AIKB_SEARCH_PYTHON", sys.executable)
        deps = subprocess.run([interpreter, "-B", "-c", "import numpy, yaml"], capture_output=True)
        if deps.returncode:
            self.skipTest("set AIKB_SEARCH_PYTHON to Python with numpy and PyYAML")
        script = '''
import sys, sqlite3, types
from pathlib import Path
import numpy as np
from test_scanners import module
indexer = module("indexer", Path(sys.argv[1]))
indexer.embed = lambda texts: [np.zeros(384, dtype=np.float32) for _ in texts]
usage = module("usage_stats", Path(sys.argv[1]).with_name("usage_stats.py"))
usage.refresh_usage_stats = usage.refresh_feedback_stats = lambda conn: None
sys.modules["usage_stats"] = usage
indexer.build_index(force=True, verbose=False)
with sqlite3.connect(indexer.DB_PATH) as db:
    paths = {p for p, in db.execute("SELECT file_path FROM chunks")}
    assert "personal/note.md" in {p.replace(chr(92), "/") for p in paths}, paths
    assert not any("aikb-record" in p for p in paths), paths
'''
        subprocess.run([interpreter, "-B", "-c", script, str(tool / "indexer.py")], check=True, cwd=HERE)

    def test_aikb_1x_canonical_search(self):
        aikb = os.environ.get("AIKB_ROOT")
        if not aikb:
            self.skipTest("set AIKB_ROOT to a readable 1.x source checkout")
        source = Path(aikb) / "_tools" / "memory-pipeline"
        if not (source / "memory_search.py").is_file():
            self.skipTest("1.x canonical search source unavailable")
        # Copy the real source and its small dependency outside the fixture root.
        tool = self.base / "memory-search"
        tool.mkdir()
        for name in ("memory_search.py", "noise_filters.py"):
            shutil.copyfile(source / name, tool / name)
        script = '''
import sys
from pathlib import Path
from test_scanners import module
source, root = map(Path, sys.argv[1:])
sys.path.insert(0, str(source))
search = module("memory_search", source / "memory_search.py")
paths = {Path(r.path).as_posix() for r in search.iter_canonical(root)}
assert paths == {"personal/note.md"}, paths
'''
        subprocess.run([sys.executable, "-B", "-c", script, str(tool), str(self.root)], check=True, cwd=HERE)
