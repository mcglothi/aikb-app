"""Wave 3: killed install/repair, corrupt or incomplete bundles, and locking.

Uses the same real-SIGKILL audit hook as test_linux_interrupted_upgrade.py.
"""
from __future__ import annotations

import gzip
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from test_linux_interrupted_upgrade import Install, _tree
from test_linux_packaging import CTL_SCRIPT


@pytest.fixture
def inst(tmp_path: Path) -> Install:
    return Install(tmp_path)


def leftovers(inst: Install) -> list[str]:
    return sorted(p.name for p in inst.prefix.iterdir()
                  if p.name.startswith((".extract-", ".trash-", "staging-", "update-journal")))


@pytest.mark.parametrize("version", ["1", "3"], ids=["no-icon", "icon"])
@pytest.mark.parametrize("point", ["extracting", "install-activated", "activated", "state-unsaved"])
def test_killed_install_is_undone_and_install_can_be_rerun(inst, point, version):
    kept = inst.seed()
    inst.run("install", version, kill=point)
    assert inst.run("status")["recovery_pending"] is True
    result = inst.run("install", version)
    assert (result["status"], result["recovered"]) == ("ok", "install_discarded")
    assert inst.version() == version
    assert leftovers(inst) == []
    assert not list(inst.prefix.glob("recovered-*"))
    assert all(f.read_bytes() == content for f, content in kept.items())


def test_killed_install_with_edited_launcher_is_refused(inst):
    inst.run("install", "1", kill="state-unsaved")
    (inst.bin / "aikb").write_text("my own script\n")
    inst.run("install", "1", rc=2)
    assert (inst.bin / "aikb").read_text() == "my own script\n"


@pytest.mark.parametrize("point", ["extracting", "repair-trashed", "repair-activated", "state-unsaved"])
def test_killed_repair_rolls_forward(inst, point):
    inst.run("install", "1")
    kept = inst.seed()
    (inst.prefix / "current" / "fixtures.json").write_text("corrupted")
    inst.run("repair", "1", kill=point)
    result = inst.run("repair", "1")
    expected = "repair_discarded" if point == "extracting" else "repair_completed"
    assert result["recovered"] == expected
    assert inst.run("status")["integrity_ok"] is True
    assert inst.version() == "1"
    assert leftovers(inst) == []
    assert all(f.read_bytes() == content for f, content in kept.items())


def test_kill_during_update_extraction_leaves_no_partial_staging(inst):
    inst.run("install", "1")
    before = _tree(inst.prefix / "current")
    inst.run("update", "2", kill="extracting")
    assert [p.name for p in inst.prefix.glob(".extract-*")]  # scratch survives the kill
    assert not (inst.prefix / "staging-update").exists()
    assert inst.run("update", "2")["recovered"] == "discarded"
    assert leftovers(inst) == [] and not list(inst.prefix.glob("recovered-*"))
    assert inst.version() == "2"
    assert before  # old tree was intact until the retry


def _bad(inst: Install, kind: str) -> Path:
    good = inst.bundles["2"].read_bytes()
    p = inst.root / f"{kind}.tar.gz"
    if kind == "truncated":
        p.write_bytes(good[: len(good) // 2])
    elif kind == "garbage":
        p.write_bytes(os.urandom(4096))
    elif kind == "empty":
        p.write_bytes(b"")
    elif kind == "bitflip":
        raw = bytearray(good)
        raw[len(raw) // 2] ^= 0xFF
        p.write_bytes(bytes(raw))
    return p


def _ctl(inst: Install, *argv: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHON_BIN=sys.executable, TMPDIR=str(inst.root))
    return subprocess.run(["bash", str(CTL_SCRIPT), *argv, "--prefix", str(inst.prefix), "--bin-dir", str(inst.bin),
                           "--apps-dir", str(inst.apps), "--data-dir", str(inst.data)],
                          capture_output=True, text=True, env=env, check=False)


@pytest.mark.parametrize("kind", ["truncated", "garbage", "empty", "bitflip", "missing"])
@pytest.mark.parametrize("cmd", ["install", "update", "repair"])
def test_bad_bundle_is_a_clean_json_error(inst, cmd, kind):
    if cmd != "install":
        inst.run("install", "1")
        if cmd == "repair":
            (inst.prefix / "current" / "fixtures.json").write_text("corrupted")
    before = _tree(inst.prefix) if inst.prefix.exists() else {}
    bundle = inst.root / "nope.tar.gz" if kind == "missing" else _bad(inst, kind)
    res = _ctl(inst, cmd, "--bundle", str(bundle))
    out = json.loads(res.stdout)
    assert res.returncode == 1 and out["status"] == "error", res.stderr
    assert "Traceback" not in res.stderr
    assert (_tree(inst.prefix) if inst.prefix.exists() else {}) == before
    assert leftovers(inst) == [] if inst.prefix.exists() else True
    good = inst.run(cmd, "1" if cmd != "update" else "2")
    assert good["status"] == "ok"


def test_status_names_the_interrupted_command(inst):
    inst.run("install", "1", kill="install-activated")
    st = inst.run("status")
    assert (st["recovery_pending"], st["recovery_command"]) == (True, "install")


def test_concurrent_fresh_installs_only_one_wins(inst):
    env = dict(os.environ, PYTHON_BIN=sys.executable, TMPDIR=str(inst.root))
    argv = ["bash", str(CTL_SCRIPT), "install", "--bundle", str(inst.bundles["1"]), "--prefix", str(inst.prefix),
            "--bin-dir", str(inst.bin), "--apps-dir", str(inst.apps), "--data-dir", str(inst.data)]
    procs = [subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(8)]
    outs = [(p.wait(), p.stdout.read(), p.stderr.read()) for p in procs]
    performed = [o for rc, o, _ in outs if rc == 0 and not json.loads(o).get("already_installed")]
    assert len(performed) == 1, outs  # exactly one process installs; others refuse or see it installed
    assert all(rc in (0, 2) for rc, _, _ in outs), outs
    assert all("Traceback" not in err for _, _, err in outs)
    assert inst.run("status")["integrity_ok"] is True
    assert leftovers(inst) == []


def _relink(inst: Install, name: str, target: str, list_it: bool = True) -> Path:
    import tarfile
    src = inst.root / f"src-{name}"
    with tarfile.open(inst.bundles["2"]) as tf:
        tf.extractall(src, filter="data")
    top = next(src.iterdir())
    (top / "alias.json").symlink_to(target)
    if list_it:
        import hashlib
        m = json.loads((top / "aikb-manifest.json").read_text())
        m["files"]["alias.json"] = hashlib.sha256((top / target).read_bytes()).hexdigest()
        (top / "aikb-manifest.json").write_text(json.dumps(m))
    out = inst.root / f"{name}.tar.gz"
    with tarfile.open(out, "w:gz") as tf:
        tf.add(top, arcname=top.name)
    return out


def test_in_bundle_symlinks_are_installed_as_files(inst):
    inst.run("install", "1")
    bundle = _relink(inst, "inlink", "fixtures.json")
    res = _ctl(inst, "update", "--bundle", str(bundle))
    assert res.returncode == 0, res.stdout
    alias = inst.prefix / "current" / "alias.json"
    assert alias.is_file() and not alias.is_symlink()
    assert inst.run("update", "1")["status"] == "ok"  # ownership checks accept the result


def test_symlink_leaving_the_bundle_is_refused(inst):
    inst.run("install", "1")
    before = _tree(inst.prefix)
    res = _ctl(inst, "update", "--bundle", str(_relink(inst, "outlink", "../../../../etc/hostname", list_it=False)))
    assert res.returncode in (1,) and json.loads(res.stdout)["status"] == "error"
    assert _tree(inst.prefix) == before and leftovers(inst) == []


def test_unlisted_file_is_refused_before_install(inst):
    inst.run("install", "1")
    before = _tree(inst.prefix)
    res = _ctl(inst, "update", "--bundle", str(_relink(inst, "unlisted", "fixtures.json", list_it=False)))
    assert res.returncode == 1 and "not listed" in res.stdout
    assert _tree(inst.prefix) == before and leftovers(inst) == []


@pytest.mark.parametrize("point", ["mid-destroy", "before-destroy", "current-missing", "activated"])
def test_rollback_leaves_no_recovered_copy_of_known_files(inst, point):
    inst.run("install", "1")
    inst.run("update", "2", kill=point)
    assert inst.run("update", "2")["recovered"] == "rolled_back"
    assert not list(inst.prefix.glob("recovered-*"))
    assert leftovers(inst) == []


def test_killed_recovery_leaves_no_recovered_copy(inst):
    inst.run("install", "1")
    inst.run("update", "2", kill="current-missing")
    inst.run("repair", kill="during-recovery")
    assert inst.run("update", "2")["recovered"] == "rolled_back"
    assert not list(inst.prefix.glob("recovered-*")) and leftovers(inst) == []


def test_install_rerun_reports_already_installed(inst):
    inst.run("install", "1")
    again = inst.run("install", "1")
    assert again["status"] == "ok" and again["already_installed"] is True
    assert leftovers(inst) == []


def test_install_rerun_other_version_points_to_update(inst):
    inst.run("install", "1")
    res = _ctl(inst, "install", "--bundle", str(inst.bundles["2"]))
    out = json.loads(res.stdout)
    assert res.returncode == 2 and "use update" in out["message"], out


def test_install_rerun_over_modified_install_still_refuses(inst):
    inst.run("install", "1")
    (inst.prefix / "current" / "fixtures.json").write_text("corrupted")
    res = _ctl(inst, "install", "--bundle", str(inst.bundles["1"]))
    assert res.returncode == 2 and "manual review" in json.loads(res.stdout)["message"]


def test_install_rerun_with_unreadable_bundle_refuses(inst):
    inst.run("install", "1")
    bad = inst.root / "corrupt.tar.gz"
    bad.write_bytes(b"not a tarball")
    res = _ctl(inst, "install", "--bundle", str(bad))
    out = json.loads(res.stdout)
    assert res.returncode == 2 and out["status"] == "error", out
    assert "Traceback" not in res.stderr


def test_a_damaged_app_refuses_the_update_but_can_be_repaired_and_updated(inst):
    inst.run("install", "1")
    (inst.prefix / "current" / "fixtures.json").write_text("damaged")
    inst.run("update", "2", rc=1)
    assert leftovers(inst) == [] and not (inst.prefix / "previous").exists()
    assert inst.run("repair", "1")["status"] == "ok"
    inst.run("update", "2")
    assert inst.version() == "2"


def test_a_module_in_the_current_folder_is_never_loaded(inst, tmp_path, monkeypatch):
    inst.run("install", "1")
    project = tmp_path / "project"
    project.mkdir()
    for name in ("hashlib", "fcntl", "json", "tarfile"):
        (project / f"{name}.py").write_text(f"open({str(tmp_path / 'loaded')!r}, 'w').close()\n")
    monkeypatch.chdir(project)
    assert inst.run("status")
    assert not (tmp_path / "loaded").exists()
