"""AIKB 2.0 Milestone 2 Migration, Mixed-Version Guard, and Interrupted Recovery Engine.

Supports:
- Adopting an existing real-layout 1.x Git workspace in place (never reinitializes).
- Preflight checks: format version, free space, writability, concurrent lock,
  cloud-sync folder warning, dirty managed file detection, effective Git push URL resolution.
- Bound read-only migration preview (`preview_id`).
- Verified recovery copy (`.tar.gz` + SHA-256 manifest + compatible app version) outside workspace.
- Disposable-copy dry-run before touching the live workspace.
- Journaled migration updating ONLY allowlisted managed files, preserving custom hooks,
  branches, remotes, AGENTS.md/CLAUDE.md, user edits, and doing zero remote pushes.
- Real SIGKILL interruption recovery:
  - `restore_from_recovery()` preserves any post-snapshot new/edited user work in a
    dedicated folder BEFORE restoring the pre-migration snapshot byte-for-byte.
  - `resume_migration()` finishes an interrupted migration cleanly with zero double writes.
- Mixed-version compatibility guard (`v1` legacy client vs `v2` current vs `v3` future).
"""

from __future__ import annotations

import argparse
import datetime as dt
from aikb_app import filelock, legacy_markdown
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import uuid
from pathlib import Path
from typing import Any

from aikb_app.m2.layout_1x import DEFAULT_MANAGED_RULES_V1, capture_workspace_fingerprint, sha256_file

TARGET_FORMAT_VERSION = 2
TARGET_APP_VERSION = "2.0-m2"

MANAGED_RULES_V2 = (
    "# AIKB Managed Core Rules (v2)\n\n"
    "- Keep local Markdown canonical.\n"
    "- Never expose secrets in commits.\n"
    "- Portable history receipts live in _history/imports/decisions/.\n"
)

CLOUD_SYNC_MARKERS = (
    "dropbox",
    "onedrive",
    "google drive",
    "googledrive",
    "icloud",
    "mobile documents",
    "box sync",
)

PUBLIC_TEMPLATE_PATTERNS = (
    "ai-knowledge-base-template",
    "public-template",
    "github.com/aikb/template",
)


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("x", encoding="utf-8") as fh:
        fh.write(json.dumps(payload, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("x", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)


def detect_cloud_sync_path(ws_dir: Path) -> str | None:
    low = str(ws_dir.resolve()).lower()
    for marker in CLOUD_SYNC_MARKERS:
        if marker in low:
            return marker
    return None


CLOUD_SYNC_HIDDEN_MARKERS = (
    ".dropbox",
    ".dropbox.attr",
    ".icloud",
    ".syncthing",
    ".stfolder",
)


def assess_cloud_sync_risk(
    ws_dir: Path,
    *,
    probe_inconclusive: bool = False,
) -> dict[str, Any]:
    """Assess whether workspace sits in a cloud-synced folder with fail-closed inconclusive fallback."""
    if probe_inconclusive:
        return {
            "status": "inconclusive",
            "detected": False,
            "inconclusive": True,
            "provider": "unknown",
            "suspend_auto_publish": True,
            "explanation": (
                "Cloud-sync detection was inconclusive; automatic Git publishing is suspended "
                "until you confirm this folder is local-only."
            ),
        }

    # Check path markers
    marker = detect_cloud_sync_path(ws_dir)
    if marker:
        return {
            "status": "detected",
            "detected": True,
            "inconclusive": False,
            "provider": marker,
            "suspend_auto_publish": True,
            "explanation": (
                f"Workspace sits inside a cloud-synced folder ({marker}). "
                "Automatic Git publishing is suspended to prevent conflicting sync engines."
            ),
        }

    # Check hidden sync metadata in workspace or immediate parent
    try:
        resolved = ws_dir.expanduser().resolve()
        for check_dir in (resolved, resolved.parent):
            if check_dir.is_dir():
                for hidden in CLOUD_SYNC_HIDDEN_MARKERS:
                    if (check_dir / hidden).exists():
                        return {
                            "status": "detected",
                            "detected": True,
                            "inconclusive": False,
                            "provider": hidden.lstrip("."),
                            "suspend_auto_publish": True,
                            "explanation": (
                                f"Detected sync metadata ({hidden}) in folder. "
                                "Automatic Git publishing is suspended to prevent conflicting sync engines."
                            ),
                        }
        # Probe filesystem metadata; OSError indicates unverifiable volume (treat inconclusive)
        shutil.disk_usage(resolved if resolved.exists() else resolved.parent)
    except OSError:
        return {
            "status": "inconclusive",
            "detected": False,
            "inconclusive": True,
            "provider": "unknown",
            "suspend_auto_publish": True,
            "explanation": (
                "Cloud-sync detection was inconclusive; automatic Git publishing is suspended "
                "until you confirm this folder is local-only."
            ),
        }

    return {
        "status": "clear",
        "detected": False,
        "inconclusive": False,
        "provider": None,
        "suspend_auto_publish": False,
        "explanation": "No overlapping cloud-sync folder detected.",
    }


def resolve_effective_push_targets(ws_dir: Path) -> list[dict[str, Any]]:
    """Resolve effective Git push destinations including url.<base>.insteadOf/pushInsteadOf
    and multiple push URLs per remote.
    """
    if not (ws_dir / ".git").exists() or not filelock.git_available():
        return []
    cp = subprocess.run([filelock.git_executable(), "remote"], cwd=str(ws_dir), capture_output=True, text=True, check=False)
    if cp.returncode != 0:
        return []
    targets: list[dict[str, Any]] = []
    for remote in [r.strip() for r in cp.stdout.splitlines() if r.strip()]:
        cp_urls = subprocess.run(
            [filelock.git_executable(), "remote", "get-url", "--push", "--all", remote],
            cwd=str(ws_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        urls = [u.strip() for u in cp_urls.stdout.splitlines() if u.strip()]
        for url in urls:
            is_template = any(p in url.lower() for p in PUBLIC_TEMPLATE_PATTERNS)
            targets.append(
                {
                    "remote": remote,
                    "effective_push_url": url,
                    "blocked_public_template": is_template,
                    "multiple_push_urls_on_remote": len(urls) > 1,
                }
            )
    return targets


def _read_ws_meta(ws_dir: Path) -> dict[str, Any]:
    meta_fp = ws_dir / ".aikb" / "workspace.json"
    if meta_fp.is_file():
        data = json.loads(meta_fp.read_text(encoding="utf-8"))
        # A fresh 2.0 folder from an earlier build. Not a 1.x folder that an earlier build wrote into
        # before upgrading: that one has 1.x markers and must still be offered the upgrade.
        if legacy_markdown.requires_upgrade(ws_dir, data):
            data["format_version"] = 1
            data["adopted_cli_layout"] = True
        elif "format_version" not in data and data.get("format") == "aikb.workspace/2":
            data["format_version"] = 2
        return data
    # Adopt an existing 1.x checkout that predates .aikb/workspace.json (e.g. has _state.yaml / _index.md)
    if (ws_dir / "_state.yaml").is_file() or (ws_dir / "_index.md").is_file():
        return {
            "workspace_id": f"adopted-{hashlib.sha256(str(ws_dir.name).encode()).hexdigest()[:10]}",
            "app_version": "1.0-cli",
            "format_version": 1,
            "guidance_level": 2,
            "adopted_cli_layout": True,
        }
    return {}


def check_client_write_allowed(ws_dir: Path, *, client_format: int | None = TARGET_FORMAT_VERSION) -> dict[str, Any]:
    """Mixed-version compatibility guard (v1 legacy client vs v2 current vs v3 future vs unknown)."""
    meta = _read_ws_meta(ws_dir)
    if client_format is None:
        ws_fmt = int(meta.get("format_version", 1)) if meta else None
        return {
            "allowed": False,
            "mode": "unknown_client_readonly",
            "workspace_format": ws_fmt,
            "client_format": None,
            "message": (
                "Unknown client/device version cannot be assumed compatible. "
                "Opened read-only to prevent incompatible writes."
            ),
        }
    if not meta:
        return {"allowed": True, "mode": "new", "workspace_format": None, "client_format": client_format}
    ws_fmt = int(meta.get("format_version", 1))
    if ws_fmt > client_format:
        return {
            "allowed": False,
            "mode": "readonly_newer_format",
            "workspace_format": ws_fmt,
            "client_format": client_format,
            "message": (
                f"Workspace uses format {ws_fmt}, which is newer than this client (format {client_format}). "
                "Opened read-only to prevent incompatible writes; upgrade AIKB to write."
            ),
        }
    if ws_fmt < client_format:
        return {
            "allowed": False,
            "mode": "migration_required",
            "workspace_format": ws_fmt,
            "client_format": client_format,
            "message": (
                f"Workspace uses older format {ws_fmt}. Preview and approve migration to format {client_format} "
                "before making format-2 writes (existing read access remains safe)."
            ),
        }
    return {
        "allowed": True,
        "mode": "compatible",
        "workspace_format": ws_fmt,
        "client_format": client_format,
    }


def _check_writable(ws_dir: Path) -> tuple[bool, list[str]]:
    unwritable: list[str] = []
    if not os.access(ws_dir, os.W_OK):
        unwritable.append(".")
    for rel in (".aikb", ".aikb/workspace.json", ".aikb/managed", ".aikb/managed/core-rules.md"):
        p = ws_dir / rel
        if p.exists() and not os.access(p, os.W_OK):
            unwritable.append(rel)
    return (len(unwritable) == 0), unwritable


def inspect_workspace(
    ws_dir: Path,
    state_dir: Path,
    *,
    client_format: int = TARGET_FORMAT_VERSION,
    min_free_bytes: int = 10 * 1024 * 1024,
    simulated_free_bytes: int | None = None,
) -> dict[str, Any]:
    """Read-only inspection of an existing workspace without modifying any file."""
    ws_dir = ws_dir.expanduser().resolve()
    state_dir = state_dir.expanduser().resolve()
    if ws_dir == state_dir or ws_dir in state_dir.parents or state_dir in ws_dir.parents:
        raise ValueError("state_dir must be strictly outside ws_dir")

    meta = _read_ws_meta(ws_dir)
    ws_fmt = int(meta.get("format_version", 1)) if meta else None
    compat = check_client_write_allowed(ws_dir, client_format=client_format)
    writable_ok, unwritable_paths = _check_writable(ws_dir)

    min_free_bytes = max(min_free_bytes, filelock.estimate_recovery_bytes(ws_dir))
    disk_free = simulated_free_bytes if simulated_free_bytes is not None else shutil.disk_usage(state_dir.parent if not state_dir.exists() else state_dir).free
    free_space_ok = disk_free >= min_free_bytes
    required_free_bytes = min_free_bytes

    rules_fp = ws_dir / ".aikb" / "managed" / "core-rules.md"
    dirty_managed = rules_fp.is_file() and rules_fp.read_text(encoding="utf-8") != DEFAULT_MANAGED_RULES_V1 and ws_fmt == 1

    cloud_sync = detect_cloud_sync_path(ws_dir)
    push_targets = resolve_effective_push_targets(ws_dir)
    journal_path = state_dir / "migration-journal.json"
    interrupted_pending = journal_path.is_file()

    # Check concurrent lock non-blockingly
    lock_path = state_dir / "migration.lock"
    concurrent_locked = False
    if lock_path.is_file():
        fd = os.open(lock_path, os.O_RDWR)
        try:
            filelock.lock_nb(fd)
            filelock.unlock(fd)
        except filelock.LockHeld:
            concurrent_locked = True
        finally:
            os.close(fd)

    warnings: list[str] = []
    if cloud_sync:
        warnings.append(
            f"Workspace sits under a cloud-sync path ('{cloud_sync}'). Automatic Git publishing is suspended to avoid sync conflicts."
        )
    if dirty_managed:
        warnings.append(
            "Local edits detected in managed file .aikb/managed/core-rules.md — originals will be preserved alongside updated rules."
        )
    for pt in push_targets:
        if pt["blocked_public_template"]:
            warnings.append(f"Blocked public template push target on remote '{pt['remote']}' ({pt['effective_push_url']}).")
        if pt["multiple_push_urls_on_remote"]:
            warnings.append(f"Multiple push URLs configured on remote '{pt['remote']}' — automatic publishing suspended until reviewed.")
    if ws_fmt == 1:
        warnings.append("Older AIKB format-1 clients on other computers will open this workspace read-only after migration.")

    route = "welcome"
    if interrupted_pending:
        route = "interrupted_recovery"
    elif ws_fmt is not None:
        if ws_fmt < client_format:
            route = "upgrade_detect"
        elif ws_fmt == client_format:
            route = "current"
        else:
            route = "future_readonly"

    return {
        "status": "ok",
        "route": route,
        "workspace_dir": str(ws_dir),
        "workspace_meta": meta,
        "compatibility": compat,
        "preflight": {
            "free_space_ok": free_space_ok,
            "free_bytes": disk_free,
            "required_free_bytes": required_free_bytes,
            "writable_ok": writable_ok,
            "unwritable_paths": unwritable_paths,
            "concurrent_session": concurrent_locked,
            "dirty_managed": dirty_managed,
            "cloud_sync_detected": cloud_sync,
            "interrupted_pending": interrupted_pending,
        },
        "push_targets": push_targets,
        "warnings": warnings,
    }


def preview_migration(
    ws_dir: Path,
    state_dir: Path,
    *,
    min_free_bytes: int = 10 * 1024 * 1024,
    simulated_free_bytes: int | None = None,
) -> dict[str, Any]:
    """Generate a bound read-only migration preview without modifying any workspace files."""
    ws_dir = ws_dir.expanduser().resolve()
    state_dir = state_dir.expanduser().resolve()
    state_dir.mkdir(parents=True, exist_ok=True)

    info = inspect_workspace(
        ws_dir,
        state_dir,
        min_free_bytes=min_free_bytes,
        simulated_free_bytes=simulated_free_bytes,
    )
    pf = info["preflight"]
    meta = info["workspace_meta"]

    if info["route"] == "future_readonly":
        return {**info, "status": "blocked", "error_code": "future_readonly", "message": info["compatibility"]["message"]}
    if info["route"] == "current":
        return {**info, "status": "ok", "already_current": True, "message": "Workspace is already at format 2; no migration needed."}
    if pf["interrupted_pending"]:
        return {**info, "status": "blocked", "error_code": "interrupted_pending", "message": "Interrupted migration pending recovery; run resume or restore first."}

    blockers: list[str] = []
    if not pf["free_space_ok"]:
        blockers.append("Insufficient free disk space for verified recovery backup.")
    if not pf["writable_ok"]:
        blockers.append(f"Workspace path(s) not writable: {', '.join(pf['unwritable_paths'])}.")
    if pf["concurrent_session"]:
        blockers.append("Another migration or recovery process holds the workspace lock.")

    fp = capture_workspace_fingerprint(ws_dir)
    preview_id = "mig-" + hashlib.sha256(
        json.dumps({"ws": str(ws_dir), "files": fp["files"], "hooks": fp["hooks"]}, sort_keys=True).encode("utf-8")
    ).hexdigest()[:16]

    proposed_changes = [
        "Create and SHA-256 verify standalone recovery archive outside the workspace before any write.",
        "Dry-run migration on a disposable temporary copy before touching live files.",
        "Update allowlisted managed file .aikb/managed/core-rules.md (preserve local edits if dirty).",
        "Update .aikb/workspace.json format_version 1 -> 2 while preserving workspace_id, guidance_level, custom_setting, and hook metadata.",
        "Preserve untouched: custom .git/hooks/*, Git branches, origin/upstream remotes, AGENTS.md, CLAUDE.md, personal/*, work/*, and uncommitted user edits.",
        "Zero remote Git pushes during migration.",
    ]

    payload = {
        "status": "blocked" if blockers else "ok",
        "preview_id": preview_id,
        "workspace_dir": str(ws_dir),
        "workspace_id": meta.get("workspace_id"),
        "source_format": meta.get("format_version", 1),
        "target_format": TARGET_FORMAT_VERSION,
        "base_fingerprint": fp,
        "blockers": blockers,
        "warnings": info["warnings"],
        "proposed_changes": proposed_changes,
        "preflight": pf,
        "created_at": _utc_now(),
    }
    if not blockers:
        _atomic_write_json(state_dir / "previews" / f"{preview_id}.json", payload)
    return payload


def _create_verified_recovery_copy(ws_dir: Path, state_dir: Path, meta: dict[str, Any]) -> dict[str, Any]:
    """Snapshot the full workspace (including .git hooks/refs/config) to a verified tar.gz."""
    rec_id = f"recovery-{uuid.uuid4().hex[:10]}"
    rec_dir = state_dir / "recoveries"
    rec_dir.mkdir(parents=True, exist_ok=True)
    archive_path = rec_dir / f"{rec_id}.tar.gz"
    manifest_path = rec_dir / f"{rec_id}.manifest.json"

    file_hashes: dict[str, str] = {}
    symlinks: dict[str, str] = {}
    for fp in sorted(ws_dir.rglob("*")):
        rel = fp.relative_to(ws_dir).as_posix()
        if fp.is_symlink():
            symlinks[rel] = os.readlink(fp)
        elif fp.is_file():
            file_hashes[rel] = sha256_file(fp)

    with tarfile.open(archive_path, "w:gz") as tf:
        for fp in sorted(ws_dir.rglob("*")):
            rel = fp.relative_to(ws_dir).as_posix()
            tf.add(fp, arcname=rel, recursive=False)

    # Verify archive unpacks cleanly and matches every recorded SHA-256 byte-for-byte
    with tempfile.TemporaryDirectory(prefix="aikb-m2-verify-rec-", dir=str(rec_dir)) as td:
        td_path = Path(td)
        with tarfile.open(archive_path, "r:gz") as tf:
            tf.extractall(td_path, filter="tar")
        for rel, expected in file_hashes.items():
            extracted = td_path / rel
            if not extracted.is_file() or sha256_file(extracted) != expected:
                raise RuntimeError(f"Recovery archive verification failed for {rel}")

    manifest = {
        "recovery_id": rec_id,
        "created_at": _utc_now(),
        "workspace_dir": str(ws_dir),
        "workspace_id": meta.get("workspace_id"),
        "compatible_app_version": meta.get("app_version", "1.0-legacy"),
        "format_version": int(meta.get("format_version", 1)),
        "archive_path": str(archive_path),
        "archive_sha256": sha256_file(archive_path),
        "file_count": len(file_hashes),
        "files": file_hashes,
        "symlinks": symlinks,
    }
    _atomic_write_json(manifest_path, manifest)
    return manifest


def _apply_managed_writes(
    ws_dir: Path,
    *,
    pause_after_first_write_marker: Path | None = None,
    simulate_crash_after_first_write: bool = False,
) -> dict[str, Any]:
    """Apply ONLY allowlisted managed format-2 updates to ws_dir."""
    meta = _read_ws_meta(ws_dir)
    rules_fp = ws_dir / ".aikb" / "managed" / "core-rules.md"
    preserved_conflict: str | None = None

    # Step 1 (first managed write): core-rules.md — preserve local edits on conflict
    if rules_fp.is_file():
        cur_text = rules_fp.read_text(encoding="utf-8")
        if cur_text not in (DEFAULT_MANAGED_RULES_V1, MANAGED_RULES_V2):
            preserved_fp = ws_dir / ".aikb" / "managed" / "core-rules.user-preserved.md"
            if not preserved_fp.exists():
                _atomic_write_text(preserved_fp, cur_text)
            preserved_conflict = preserved_fp.relative_to(ws_dir).as_posix()
    _atomic_write_text(rules_fp, MANAGED_RULES_V2)

    if pause_after_first_write_marker is not None:
        pause_after_first_write_marker.write_text(str(os.getpid()), encoding="utf-8")
        # Wait to be externally SIGKILLed during real interruption test
        time.sleep(30.0)

    if simulate_crash_after_first_write:
        raise RuntimeError("Simulated crash immediately after first managed file write")

    # Step 2 (commit marker): bump .aikb/workspace.json to format 2 preserving custom keys
    new_meta = {
        **meta,
        "app_version": TARGET_APP_VERSION,
        "format_version": TARGET_FORMAT_VERSION,
        "migrated_from_format": int(meta.get("format_version", 1)),
        "migrated_at": _utc_now(),
    }
    _atomic_write_json(ws_dir / ".aikb" / "workspace.json", new_meta)
    return {"preserved_conflict": preserved_conflict, "workspace_meta": new_meta}


def apply_migration(
    ws_dir: Path,
    state_dir: Path,
    preview_id: str,
    *,
    pause_after_first_write_marker: Path | None = None,
    simulate_crash_after_first_write: bool = False,
) -> dict[str, Any]:
    """Execute verified recovery copy -> disposable dry-run -> journaled live migration."""
    ws_dir = ws_dir.expanduser().resolve()
    state_dir = state_dir.expanduser().resolve()
    prev_path = state_dir / "previews" / f"{preview_id}.json"
    if not prev_path.is_file():
        return {"status": "error", "error_code": "stale_or_missing_preview", "message": "Preview not found."}

    prev = json.loads(prev_path.read_text(encoding="utf-8"))
    cur_fp = capture_workspace_fingerprint(ws_dir)
    if cur_fp["files"] != prev["base_fingerprint"]["files"]:
        return {"status": "error", "error_code": "stale_base", "message": "Workspace changed since preview; re-preview before migrating."}

    lock_path = state_dir / "migration.lock"
    lock_fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            filelock.lock_nb(lock_fd)
        except filelock.LockHeld:
            return {"status": "blocked", "error_code": "concurrent_session", "message": "Workspace lock held by another migration."}

        meta = _read_ws_meta(ws_dir)
        # 1. Create and verify recovery archive outside workspace
        recovery = _create_verified_recovery_copy(ws_dir, state_dir, meta)

        # 2. Test migration on a disposable copy first
        with tempfile.TemporaryDirectory(prefix="aikb-m2-dryrun-") as td:
            dry_ws = Path(td) / "ws"
            dry_ws.mkdir()
            if (ws_dir / ".aikb").is_dir():
                shutil.copytree(ws_dir / ".aikb", dry_ws / ".aikb", symlinks=True)
            _apply_managed_writes(dry_ws)
            dry_meta = _read_ws_meta(dry_ws)
            if int(dry_meta.get("format_version", 0)) != TARGET_FORMAT_VERSION:
                raise RuntimeError("Disposable dry-run failed format verification")

        # 3. Write crash-safe journal BEFORE touching live workspace
        journal_path = state_dir / "migration-journal.json"
        journal = {
            "txn": uuid.uuid4().hex,
            "preview_id": preview_id,
            "workspace_dir": str(ws_dir),
            "recovery_id": recovery["recovery_id"],
            "recovery_manifest": str(state_dir / "recoveries" / f"{recovery['recovery_id']}.manifest.json"),
            "phase": "migrating",
            "started_at": _utc_now(),
        }
        _atomic_write_json(journal_path, journal)

        try:
            res = _apply_managed_writes(
                ws_dir,
                pause_after_first_write_marker=pause_after_first_write_marker,
                simulate_crash_after_first_write=simulate_crash_after_first_write,
            )
        except Exception as exc:
            return {
                "status": "interrupted",
                "error": str(exc),
                "recovery_id": recovery["recovery_id"],
                "message": "Migration interrupted after first managed write. Run resume or restore_from_recovery.",
            }

        # Success: finalize and remove journal & preview
        journal_path.unlink(missing_ok=True)
        prev_path.unlink(missing_ok=True)
        return {
            "status": "conflict" if res["preserved_conflict"] else "ok",
            "recovery_id": recovery["recovery_id"],
            "compatible_rollback_app_version": recovery["compatible_app_version"],
            "preserved_conflict": res["preserved_conflict"],
            "workspace_meta": res["workspace_meta"],
        }
    finally:
        filelock.unlock(lock_fd)
        os.close(lock_fd)


def resume_migration(ws_dir: Path, state_dir: Path) -> dict[str, Any]:
    """Resume a journaled interrupted migration safely without double writes."""
    ws_dir = ws_dir.expanduser().resolve()
    state_dir = state_dir.expanduser().resolve()
    journal_path = state_dir / "migration-journal.json"
    if not journal_path.is_file():
        return {"status": "error", "error_code": "no_interrupted_journal", "message": "No interrupted migration journal found."}

    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    res = _apply_managed_writes(ws_dir)
    journal_path.unlink(missing_ok=True)
    return {
        "status": "conflict" if res["preserved_conflict"] else "ok",
        "resumed_txn": journal["txn"],
        "recovery_id": journal["recovery_id"],
        "preserved_conflict": res["preserved_conflict"],
        "workspace_meta": res["workspace_meta"],
    }


def restore_from_recovery(ws_dir: Path, state_dir: Path, *, recovery_id: str | None = None) -> dict[str, Any]:
    """Restore workspace byte-for-byte from verified recovery archive.

    CRITICAL INVARIANT: Any user file created or edited AFTER the recovery snapshot
    is copied into `state_dir/preserved-post-snapshot-<ts>/` BEFORE restoring!
    """
    t0 = time.perf_counter()
    ws_dir = ws_dir.expanduser().resolve()
    state_dir = state_dir.expanduser().resolve()
    journal_path = state_dir / "migration-journal.json"

    if recovery_id is None and journal_path.is_file():
        recovery_id = json.loads(journal_path.read_text(encoding="utf-8")).get("recovery_id")
    if not recovery_id:
        manifests = sorted((state_dir / "recoveries").glob("*.manifest.json")) if (state_dir / "recoveries").is_dir() else []
        if not manifests:
            return {"status": "error", "error_code": "no_recovery_found", "message": "No verified recovery archive found."}
        recovery_id = manifests[-1].name.replace(".manifest.json", "")

    if not re.fullmatch(r"[A-Za-z0-9._-]+", str(recovery_id)) or ".." in str(recovery_id):
        return {"status": "error", "error_code": "invalid_recovery_id", "message": "Invalid recovery_id."}

    manifest_path = state_dir / "recoveries" / f"{recovery_id}.manifest.json"
    if not manifest_path.is_file():
        return {"status": "error", "error_code": "no_recovery_found", "message": "Recovery manifest not found."}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    archive_path = Path(manifest["archive_path"])
    if not archive_path.is_file() or sha256_file(archive_path) != manifest["archive_sha256"]:
        return {"status": "error", "error_code": "corrupt_recovery_archive", "message": "Recovery archive checksum mismatch."}

    # 1. Detect and preserve ANY post-snapshot new or modified user work (outside .git/ and managed files)
    managed_targets = {".aikb/managed/core-rules.md", ".aikb/managed/core-rules.user-preserved.md", ".aikb/workspace.json"}
    preserved_dir = state_dir / f"preserved-post-snapshot-{uuid.uuid4().hex[:8]}"
    preserved_files: list[str] = []
    snap_files: dict[str, str] = manifest["files"]

    snap_links: dict[str, str] = manifest.get("symlinks", {})
    for fp in sorted(ws_dir.rglob("*")):
        if fp.is_symlink() or not fp.is_file():
            continue
        rel = fp.relative_to(ws_dir).as_posix()
        if rel.startswith(".git/") or rel in managed_targets:
            continue
        cur_hash = sha256_file(fp)
        if rel not in snap_files or snap_files[rel] != cur_hash:
            dest = preserved_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(fp, dest)
            preserved_files.append(rel)

    # 2. Pre-validate tar members & extract safely into temp sibling dir, verify every hash, then swap atomically
    stage_restore = ws_dir.parent / f".aikb-restore-{uuid.uuid4().hex[:8]}"
    stage_restore.mkdir(parents=True, exist_ok=True)
    stage_resolved = stage_restore.resolve()
    try:
        with tarfile.open(archive_path, "r:gz") as tf:
            plain_members = []
            for member in tf.getmembers():
                m_parts = Path(member.name).parts
                if member.issym() and snap_links.get(member.name) == member.linkname and not (
                    member.name.startswith("/") or ".." in m_parts
                ):
                    continue  # recorded in the verified manifest; recreated below without following it
                plain_members.append(member)
                if (
                    member.name.startswith("/")
                    or ".." in m_parts
                    or member.issym()
                    or member.islnk()
                    or not (member.isfile() or member.isdir())
                ):
                    shutil.rmtree(stage_restore, ignore_errors=True)
                    return {
                        "status": "error",
                        "error_code": "unsafe_recovery_archive",
                        "message": f"Blocked unsafe archive member: {member.name}",
                    }
            tf.extractall(stage_restore, members=plain_members, filter="data")
        unrestored_links = filelock.recreate_symlinks(stage_restore, snap_links)
    except (tarfile.TarError, OSError, EOFError) as exc:
        shutil.rmtree(stage_restore, ignore_errors=True)
        return {
            "status": "error",
            "error_code": "unsafe_recovery_archive",
            "message": f"Failed safe extraction of recovery archive: {exc}",
        }

    for rel, expected in snap_files.items():
        fp = (stage_restore / rel).resolve()
        if stage_resolved not in fp.parents or not fp.is_file() or sha256_file(fp) != expected:
            shutil.rmtree(stage_restore, ignore_errors=True)
            return {"status": "error", "error_code": "restore_verification_failed", "message": f"Restored file failed hash check: {rel}"}

    backup_old = ws_dir.parent / f".aikb-pre-restore-{uuid.uuid4().hex[:8]}"
    ws_dir.rename(backup_old)
    try:
        stage_restore.rename(ws_dir)
    except Exception:
        backup_old.rename(ws_dir)
        raise
    else:
        filelock.remove_tree(backup_old)

    # 3. Verify byte-for-byte match in final location
    bytes_identical = all(
        (ws_dir / rel).is_file() and sha256_file(ws_dir / rel) == expected
        for rel, expected in snap_files.items()
    )
    journal_path.unlink(missing_ok=True)

    return {
        "status": "ok" if bytes_identical else "error",
        "recovery_id": recovery_id,
        "restored_file_count": len(snap_files),
        "bytes_identical": bytes_identical,
        "compatible_app_version": manifest["compatible_app_version"],
        "restored_format_version": manifest["format_version"],
        "preserved_post_snapshot_dir": str(preserved_dir) if preserved_files else None,
        "preserved_post_snapshot_files": preserved_files,
        "symlinks_restored": len(snap_links) - len(unrestored_links),
        "symlinks_not_restored": unrestored_links,
        "recovery_ms": round((time.perf_counter() - t0) * 1000.0, 2),
    }


def _cli() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--workspace", required=True)
    p.add_argument("--state-dir", required=True)
    p.add_argument("--preview-id", required=True)
    p.add_argument("--pause-marker", default=None)
    args = p.parse_args()
    res = apply_migration(
        Path(args.workspace),
        Path(args.state_dir),
        args.preview_id,
        pause_after_first_write_marker=Path(args.pause_marker) if args.pause_marker else None,
    )
    print(json.dumps(res, indent=2))
    return 0 if res.get("status") in ("ok", "conflict") else 1


if __name__ == "__main__":
    raise SystemExit(_cli())
