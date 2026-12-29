"""Comprehensive automated tests for all 15 fixture cases and pass gates."""

from __future__ import annotations

from pathlib import Path
import json
import pytest

from src.backend import AikbBackend, GUIDANCE_LEVELS, PROVIDERS, ASSISTANTS
from src.bridge import AikbBridge, detect_rendering_engine


@pytest.fixture()
def backend(tmp_path: Path) -> AikbBackend:
    return AikbBackend(sandbox_root=tmp_path / "sandbox")


@pytest.fixture()
def bridge(backend: AikbBackend) -> AikbBridge:
    return AikbBridge(backend=backend, initial_case="fresh")


# ------------------------------------------------------------------
# Security, validation, and pass-gate tests
# ------------------------------------------------------------------
def test_rejects_invalid_operation_and_case(backend: AikbBackend) -> None:
    res = backend.handle({"operation": "exec_shell", "case_id": "fresh"})
    assert res["status"] == "error"

    res2 = backend.handle({"operation": "inspect", "case_id": "not-a-case"})
    assert res2["status"] == "error"


def test_rejects_path_traversal_outside_sandbox(backend: AikbBackend) -> None:
    res = backend.preview("fresh", {"flow": "fresh", "folder": "../../etc/passwd"})
    assert res["status"] == "error"
    assert "outside the isolated sandbox" in res["display_message"]

    res_abs = backend.preview("fresh", {"flow": "fresh", "folder": "/tmp/escape"})
    assert res_abs["status"] == "error"


def test_stale_and_missing_preview_id_rejected(backend: AikbBackend) -> None:
    choices = {"flow": "fresh", "storage": "local", "guidance_level": 0}
    # Missing preview_id
    r_missing = backend.apply("fresh", choices, preview_id=None)
    assert r_missing["status"] == "error"
    assert "Missing preview_id" in r_missing["display_message"]

    # Generate preview 1, then supersede with preview 2
    p1 = backend.preview("fresh", choices)
    p2 = backend.preview("fresh", choices)
    assert p1["preview_id"] != p2["preview_id"]

    # Using stale p1 must fail
    r_stale = backend.apply("fresh", choices, preview_id=p1["preview_id"])
    assert r_stale["status"] == "error"
    assert "Stale" in r_stale["display_message"]

    # Mutating choices after p2 must fail
    mutated = dict(choices, guidance_level=3)
    r_mutated = backend.apply("fresh", mutated, preview_id=p2["preview_id"])
    assert r_mutated["status"] == "error"

    # Valid p2 succeeds once, then replay fails
    r_ok = backend.apply("fresh", choices, preview_id=p2["preview_id"])
    assert r_ok["status"] == "ok"
    r_replay = backend.apply("fresh", choices, preview_id=p2["preview_id"])
    assert r_replay["status"] == "error"


def test_all_four_guidance_levels_share_outcomes(tmp_path: Path) -> None:
    for level in range(len(GUIDANCE_LEVELS)):
        b = AikbBackend(sandbox_root=tmp_path / f"gl-{level}")
        choices = {"flow": "fresh", "storage": "local", "guidance_level": level}
        p = b.preview("fresh", choices)
        assert p["status"] == "ok"
        a = b.apply("fresh", choices, p["preview_id"])
        assert a["status"] == "ok"
        v = b.verify("fresh", choices)
        assert v["status"] == "ok"
        assert v["data"]["checks"]["knowledge_files"] is True


def test_bridge_exposes_only_approved_operations(bridge: AikbBridge) -> None:
    public_methods = {m for m in dir(bridge) if not m.startswith("_")}
    assert public_methods == {"inspect", "preview", "apply", "verify", "restore", "get_runtime_info"}
    info = bridge.get_runtime_info()
    assert "engine" in info and info["engine"]["gui"]
    assert len(info["allowed_cases"]) == 15


# ------------------------------------------------------------------
# All 15 fixture cases
# ------------------------------------------------------------------
def test_case_01_fresh_twice_yields_single_workspace(backend: AikbBackend) -> None:
    ins = backend.inspect("fresh")
    assert ins["data"]["route"] == "welcome"
    choices = {"flow": "fresh", "storage": "local", "assistants": []}
    p1 = backend.preview("fresh", choices)
    a1 = backend.apply("fresh", choices, p1["preview_id"])
    assert a1["status"] == "ok"
    ws_id_1 = a1["data"]["workspace_id"]
    target = Path(a1["data"]["target_folder"])
    assert (target / "personal/welcome.md").exists()

    # Run local setup a second time -> same workspace ID, no overwrite/duplicate
    p2 = backend.preview("fresh", choices)
    a2 = backend.apply("fresh", choices, p2["preview_id"])
    assert a2["status"] == "ok"
    assert a2["data"]["workspace_id"] == ws_id_1
    assert a2["data"]["reused_existing"] is True


def test_case_02_attach_private_preserves_workspace_and_history(backend: AikbBackend) -> None:
    choices = {
        "flow": "attach",
        "source_type": "remote",
        "provider": "Forgejo",
        "host": "https://forgejo.example.invalid",
        "repo": "morgan/knowledge",
        "assistants": ["Gemini CLI"],
    }
    p = backend.preview("attach", choices)
    assert p["status"] == "ok"
    a = backend.apply("attach", choices, p["preview_id"])
    assert a["status"] == "ok"
    assert a["data"]["workspace_id"] == "demo-42"
    assert a["data"]["machine"]["secrets_transferred"] is False
    assert a["data"]["machine"]["historical_imports_rerun"] is False
    assert a["data"]["machine"]["machine_id"] != "legacy-machine-01"

    target = Path(a["data"]["target_folder"])
    assert (target / "personal/profile.md").read_text(encoding="utf-8") == "# Morgan\n\nI prefer concise answers.\n"
    assert "Rejected revision demo-r7." in (target / "_history/imports/decisions/review-32.md").read_text(encoding="utf-8")
    v = backend.verify("attach", choices)
    assert v["status"] == "ok"


def test_case_03_folder_open_in_place(backend: AikbBackend) -> None:
    ins = backend.inspect("folder")
    orig_path = Path(ins["data"]["default_folder"])
    orig_profile = (orig_path / "personal/profile.md").read_bytes()

    choices = {"flow": "attach", "source_type": "folder"}
    p = backend.preview("folder", choices)
    assert p["status"] == "ok"
    a = backend.apply("folder", choices, p["preview_id"])
    assert a["status"] == "ok"
    assert Path(a["data"]["target_folder"]) == orig_path
    assert (orig_path / "personal/profile.md").read_bytes() == orig_profile


def test_case_04_backup_restore_into_empty_sandbox(backend: AikbBackend) -> None:
    ins = backend.inspect("backup")
    assert ins["data"]["backup_archive"] is not None
    choices = {"flow": "attach", "source_type": "backup"}
    p = backend.preview("backup", choices)
    assert p["status"] == "ok"
    a = backend.apply("backup", choices, p["preview_id"])
    assert a["status"] == "ok"
    v = backend.verify("backup", choices)
    assert v["status"] == "ok"
    assert v["data"]["checks"]["history_preserved"] is True
    assert v["data"]["checks"]["custom_setting_preserved"] is True


def test_case_05_unsafe_public_blocks_upload(backend: AikbBackend) -> None:
    choices = {"flow": "attach", "source_type": "remote", "provider": "Forgejo"}
    p = backend.preview("unsafe", choices)
    assert p["status"] == "blocked"
    assert p["data"]["remote_check"]["visibility"] == "public"
    a = backend.apply("unsafe", choices, p["preview_id"])
    assert a["status"] == "blocked"
    assert a["data"]["can_stay_local"] is True


def test_case_06_unknown_blocks_auto_upload(backend: AikbBackend) -> None:
    choices = {"flow": "fresh", "storage": "remote", "provider": "Other Git server"}
    p = backend.preview("unknown", choices)
    assert p["status"] == "blocked"
    assert p["data"]["remote_check"]["visibility"] == "unknown"
    a = backend.apply("unknown", choices, p["preview_id"])
    assert a["status"] == "blocked"


def test_case_07_offline_unreachable_preserves_choices(backend: AikbBackend) -> None:
    choices = {"flow": "attach", "source_type": "remote", "provider": "Forgejo", "assistants": ["Codex"]}
    p = backend.preview("offline", choices)
    assert p["status"] == "blocked"
    assert p["data"]["remote_check"]["reachable"] is False
    a = backend.apply("offline", choices, p["preview_id"])
    assert a["status"] == "blocked"
    assert "NOT restored" in " ".join(a["warnings"])


def test_case_08_upgrade_preserves_data_and_does_not_repeat(backend: AikbBackend) -> None:
    ins = backend.inspect("upgrade")
    assert ins["data"]["route"] == "upgrade_detect"
    choices = {"flow": "upgrade"}
    p = backend.preview("upgrade", choices)
    assert p["status"] == "ok"
    a = backend.apply("upgrade", choices, p["preview_id"])
    assert a["status"] == "ok"
    assert a["data"]["workspace"]["format_version"] == 2
    assert a["data"]["workspace"]["custom_setting"] == "keep-me"
    assert a["data"]["workspace"]["hook"] == "user-managed"

    v = backend.verify("upgrade", choices)
    assert v["status"] == "ok"
    assert all(v["data"]["checks"].values())

    # Re-inspecting after upgrade opens normally (current), does not repeat migration
    ins2 = backend.inspect("upgrade")
    assert ins2["data"]["route"] == "current"


def test_case_09_interrupted_recovery_and_byte_comparison(backend: AikbBackend) -> None:
    backend.inspect("interrupted")
    choices = {"flow": "upgrade"}
    p = backend.preview("interrupted", choices)
    a = backend.apply("interrupted", choices, p["preview_id"])
    assert a["status"] == "interrupted"
    assert a["data"]["can_restore"] is True
    assert a["data"]["can_resume"] is True

    # Simulate restart -> inspect sees interrupted journal
    ins_after = backend.inspect("interrupted")
    assert ins_after["status"] == "interrupted"
    assert ins_after["data"]["route"] == "interrupted_recovery"

    # Restore previous version and verify byte-for-byte match
    r_choices = {"flow": "restore"}
    p_res = backend.preview("interrupted", r_choices)
    assert p_res["status"] == "ok"
    restored = backend.restore("interrupted", r_choices, p_res["preview_id"])
    assert restored["status"] == "ok"
    assert restored["data"]["bytes_identical"] is True
    assert restored["data"]["workspace"]["format_version"] == 1
    assert restored["data"]["recovery_ms"] >= 0


def test_case_10_dirty_preserves_local_edits_and_reports_conflict(backend: AikbBackend) -> None:
    ins = backend.inspect("dirty")
    assert any("Local edits" in w for w in ins["warnings"])
    choices = {"flow": "upgrade"}
    p = backend.preview("dirty", choices)
    a = backend.apply("dirty", choices, p["preview_id"])
    assert a["status"] == "conflict"
    target = Path(a["data"]["target_folder"])
    edited = (target / ".aikb/managed/core-rules.md").read_text(encoding="utf-8")
    assert "User local edit: keep custom workflow rule" in edited
    assert Path(a["data"]["conflict_file"]).exists()


def test_case_11_no_space_blocks_without_writes(backend: AikbBackend) -> None:
    ins = backend.inspect("no-space")
    ws_dir = Path(ins["data"]["default_folder"])
    before_meta = (ws_dir / ".aikb/workspace.json").read_text(encoding="utf-8")

    choices = {"flow": "upgrade"}
    p = backend.preview("no-space", choices)
    assert p["status"] == "blocked"
    a = backend.apply("no-space", choices, p["preview_id"])
    assert a["status"] == "blocked"
    assert a["data"]["writes_performed"] == 0
    assert (ws_dir / ".aikb/workspace.json").read_text(encoding="utf-8") == before_meta


def test_case_12_current_opens_normally_no_duplicate_hooks(backend: AikbBackend) -> None:
    ins = backend.inspect("current")
    assert ins["data"]["route"] == "current"
    v = backend.verify("current")
    assert v["status"] == "ok"
    assert v["data"]["checks"]["no_duplicate_hooks"] is True


def test_case_13_future_format_3_is_readonly(backend: AikbBackend) -> None:
    ins = backend.inspect("future")
    assert ins["status"] == "readonly"
    assert ins["data"]["route"] == "future_readonly"
    p = backend.preview("future", {"flow": "upgrade"})
    assert p["status"] == "readonly"
    assert p["preview_id"] is None
    a = backend.apply("future", {"flow": "upgrade"}, "fake-id")
    assert a["status"] == "readonly"


def test_case_14_multiple_requires_explicit_selection(backend: AikbBackend) -> None:
    ins = backend.inspect("multiple")
    assert ins["data"]["route"] == "multiple"
    assert len(ins["data"]["installations"]) == 2

    # Without explicit selection, preview blocks
    p_none = backend.preview("multiple", {"flow": "upgrade"})
    assert p_none["status"] == "blocked"

    # With explicit selection of legacy install, preview succeeds
    legacy_path = ins["data"]["installations"][0]["path"]
    p_sel = backend.preview("multiple", {"flow": "upgrade", "selected_install": legacy_path})
    assert p_sel["status"] == "ok"


def test_case_15_legacy_attach_previews_migration_before_sync(backend: AikbBackend) -> None:
    choices = {"flow": "attach", "source_type": "remote", "provider": "Forgejo"}
    p = backend.preview("legacy-attach", choices)
    assert p["status"] == "ok"
    assert p["data"]["requires_legacy_migration"] is True
    a = backend.apply("legacy-attach", choices, p["preview_id"])
    assert a["status"] == "ok"
    assert a["data"]["requires_legacy_migration"] is True
    assert a["data"]["sync_enabled"] is False
