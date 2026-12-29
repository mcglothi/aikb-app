"""Real SIGKILL during `update`, then recovery on the next invocation.

The kill is injected from a throwaway sitecustomize.py (Python audit hook), so the
lifecycle script runs unmodified and dies with an uncatchable signal.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from test_linux_packaging import CTL_SCRIPT, _make_synthetic_bundle

HOOK = """
import os, signal, sys
_point = os.environ.get("AIKB_TEST_KILL")
_seen = []

_destroying = []

def _hook(event, args):
    a = [str(x) for x in args]
    if (event == "shutil.rmtree" and a and a[0].endswith("/current")) or (_destroying and event == "os.remove"):
        _destroying.append(1)  # the hook runs before the call: kill on the 2nd unlink
    hit = {
        "partial-previous": event == "shutil.copyfile" and "/previous/" in a[1],
        "before-destroy": event == "shutil.rmtree" and a[0].endswith("/current"),
        "current-missing": event == "os.rename" and a[0].endswith("/staging-update"),
        "activated": event == "open" and a[0].endswith("/aikb") and "w" in a[1],
        "state-unsaved": event == "open" and "install-state.json" in a[0] and ("w" in a[1] or "x" in a[1]),
        "committed": event == "os.remove" and a[0].endswith("/update-journal.json"),
        "during-recovery": event == "os.rename" and a[0].endswith("/staging-recover"),
        "extracting": event == "open" and "/.extract-" in a[0] and "w" in a[1],
        "mid-destroy": event == "os.remove" and len(_destroying) > 2,
        "install-activated": event == "os.rename" and a[0].endswith("/staging-install"),
        "repair-trashed": event == "os.rename" and "/.trash-" in a[1],
        "repair-activated": event == "os.rename" and a[0].endswith("/staging-repair"),
    }.get(_point, False) if a else False
    if hit:
        _seen.append(1)
        if len(_seen) == (2 if _point == "partial-previous" else 1):
            os.kill(os.getpid(), signal.SIGKILL)

if _point:
    sys.addaudithook(_hook)
"""


def _tree(path: Path) -> dict:
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob("*")) if p.is_file()}


class Install:
    def __init__(self, root: Path):
        self.root = root
        self.prefix, self.bin, self.apps, self.data = (root / n for n in ("app", "bin", "apps", "data"))
        (root / "hook").mkdir()
        (root / "hook" / "sitecustomize.py").write_text(HOOK)
        self.bundles = {v: _make_synthetic_bundle(root / f"{v}.tar.gz", v, icon=v == "3") for v in ("1", "2", "3")}

    def run(self, cmd: str, version: str | None = None, kill: str | None = None, rc: int = 0) -> dict:
        env = dict(os.environ, PYTHON_BIN=sys.executable, TMPDIR=str(self.root))
        if kill:
            env.update(AIKB_TEST_KILL=kill, PYTHONPATH=str(self.root / "hook"))
        args = ["bash", str(CTL_SCRIPT), cmd, "--prefix", str(self.prefix), "--bin-dir", str(self.bin),
                "--apps-dir", str(self.apps), "--data-dir", str(self.data)]
        if version:
            args += ["--bundle", str(self.bundles[version])]
        res = subprocess.run(args, capture_output=True, text=True, env=env, check=False)
        expected = -signal.SIGKILL if kill else rc
        assert res.returncode == expected, f"rc={res.returncode}\n{res.stdout}\n{res.stderr}"
        return {} if kill else json.loads(res.stdout)

    def version(self) -> str:
        return subprocess.run([str(self.bin / "aikb"), "--version"], capture_output=True,
                              text=True, check=True).stdout.strip()

    def state(self) -> dict:
        return json.loads((self.prefix / "install-state.json").read_text())

    def seed(self) -> dict:
        """User data plus unrelated neighbours that must never change."""
        files = [self.data / "personal" / "welcome.md", self.prefix / "notes.md",
                 self.bin / "other-tool", self.apps / "other.desktop"]
        for f in files:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(f"keep {f.name}\n")
        return {f: f.read_bytes() for f in files}

    def assert_clean(self) -> None:
        for name in ("update-journal.json", "staging-update", "staging-recover"):
            assert not (self.prefix / name).exists(), name


@pytest.fixture
def inst(tmp_path: Path) -> Install:
    return Install(tmp_path)


@pytest.mark.parametrize("earlier_upgrade", [False, True], ids=["first-upgrade", "later-upgrade"])
@pytest.mark.parametrize(
    "point", ["partial-previous", "before-destroy", "current-missing", "activated", "state-unsaved"])
def test_sigkill_recovers_previous_version_and_retry_succeeds(inst, point, earlier_upgrade):
    inst.run("install", "1")
    old = "1"
    if earlier_upgrade:
        inst.run("update", "2")
        old = "2"
    kept = inst.seed()
    before = _tree(inst.prefix / "current")

    inst.run("update", "3", kill=point)
    recovered = inst.run("repair")

    assert recovered["recovered"] == ("discarded" if point == "partial-previous" else "rolled_back")
    assert _tree(inst.prefix / "current") == before
    assert inst.version() == old
    assert inst.state()["app_version"] == old
    inst.assert_clean()

    assert inst.run("update", "3")["status"] == "ok"
    assert inst.version() == "3"
    assert all(f.read_bytes() == content for f, content in kept.items())


@pytest.mark.parametrize("old, new", [("1", "3"), ("3", "2")], ids=["icon-is-new", "icon-is-gone"])
def test_recovery_killed_before_it_wrote_the_desktop_entry(inst, old, new):
    inst.run("install", old)
    inst.run("update", new, kill="state-unsaved")
    inst.run("repair", kill="activated")  # the old version is back, the desktop entry is still the new one's
    assert inst.run("repair")["recovered"] == "rolled_back"
    assert inst.version() == old
    assert ("Icon=" in next(inst.apps.glob("*.desktop")).read_text()) == (old == "3")
    inst.assert_clean()


def test_retry_is_the_next_invocation(inst):
    inst.run("install", "1")
    inst.run("update", "3", kill="current-missing")
    result = inst.run("update", "3")
    assert (result["status"], result["recovered"]) == ("ok", "rolled_back")
    assert inst.version() == "3"


def test_kill_after_commit_does_not_roll_back(inst):
    inst.run("install", "1")
    inst.run("update", "2", kill="committed")
    assert inst.run("status")["recovery_pending"] is True
    assert inst.run("repair")["recovered"] == "completed"
    assert inst.version() == "2"
    assert inst.state()["rolled_back"] is False
    inst.assert_clean()


def test_completed_upgrade_stays_completed(inst):
    inst.run("install", "1")
    inst.run("update", "2")
    assert "recovered" not in inst.run("repair")
    assert inst.version() == "2"
    inst.assert_clean()


def test_sigkill_during_recovery_is_recoverable(inst):
    inst.run("install", "1")
    inst.run("update", "2", kill="current-missing")
    inst.run("repair", kill="during-recovery")
    assert inst.run("repair")["recovered"] == "rolled_back"
    assert inst.version() == "1"
    inst.assert_clean()


def test_unverified_previous_version_is_refused(inst):
    inst.run("install", "1")
    inst.run("update", "2", kill="current-missing")
    (inst.prefix / "previous" / "fixtures.json").write_text("tampered")
    before = _tree(inst.prefix)
    assert inst.run("repair", rc=2)["status"] == "error"
    assert _tree(inst.prefix) == before


def test_files_added_after_the_crash_are_kept(inst):
    inst.run("install", "1")
    inst.run("update", "2", kill="activated")
    (inst.prefix / "current" / "memo").write_text("mine")
    inst.run("repair")
    assert [p.read_text() for p in inst.prefix.rglob("memo")] == ["mine"]
    assert inst.version() == "1"


def test_launcher_edited_after_the_crash_is_not_overwritten(inst):
    inst.run("install", "1")
    inst.run("update", "2", kill="current-missing")
    (inst.bin / "aikb").write_text("my own script\n")
    inst.run("repair", rc=2)
    assert (inst.bin / "aikb").read_text() == "my own script\n"


def test_running_update_is_not_treated_as_interrupted(inst):
    inst.run("install", "1")
    inst.run("update", "2", kill="current-missing")
    fd = os.open(inst.prefix, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        before = _tree(inst.prefix)
        assert "running" in inst.run("repair", rc=2)["message"]
        assert _tree(inst.prefix) == before
    finally:
        os.close(fd)


def test_staging_without_journal_still_requires_review(inst):
    inst.run("install", "1")
    (inst.prefix / "staging-update").mkdir()
    (inst.prefix / "staging-update" / "memo").write_text("mine")
    inst.run("update", "2", rc=2)
    assert (inst.prefix / "staging-update" / "memo").read_text() == "mine"
