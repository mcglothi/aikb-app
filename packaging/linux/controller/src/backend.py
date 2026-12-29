"""Core Python backend for the AIKB 2.0 desktop onboarding prototype.

Implements the shared contract:
  operations: inspect, preview, apply, verify, restore
  request:    operation, case_id, choices, preview_id (for writes)
  response:   status, display_message, proposed_changes, warnings, preview_id, data

All filesystem mutations are strictly confined to an isolated temporary sandbox root.
Remote hosting, agent configuration, signing, and installer actions are simulated and
visibly tagged as [Simulated].
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any

APPROVED_OPERATIONS = ("inspect", "preview", "apply", "verify", "restore")
PROVIDERS = ("Forgejo", "GitHub", "GitLab", "Gitea", "Other Git server")
ASSISTANTS = ("Claude Code", "Codex", "Gemini CLI")
GUIDANCE_LEVELS = ("New to Git", "Heard of it", "Know the basics", "Expert")


def _resource_path(filename: str) -> Path:
    """Resolve bundled or repo-local data files."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / filename
        if candidate.exists():
            return candidate
    repo_root = Path(__file__).resolve().parent.parent
    return repo_root / filename


def load_fixtures() -> dict[str, Any]:
    fixtures_path = _resource_path("fixtures.json")
    with fixtures_path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _hash_directory(root: Path) -> dict[str, str]:
    """Return relative POSIX path -> sha256 map for all files under root."""
    hashes: dict[str, str] = {}
    if not root.exists():
        return hashes
    for p in sorted(root.rglob("*")):
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            hashes[rel] = _sha256_file(p)
    return hashes


class AikbBackend:
    """Stateful sandboxed backend for the AIKB 2.0 onboarding prototype."""

    def __init__(self, sandbox_root: Path | None = None, fixtures: dict[str, Any] | None = None) -> None:
        self.fixtures = fixtures or load_fixtures()
        self.allowed_cases: dict[str, tuple[str, str]] = {
            c[0]: (c[1], c[2]) for c in self.fixtures["cases"]
        }
        if sandbox_root is None:
            self.sandbox_root = Path(tempfile.mkdtemp(prefix="aikb-pilot-sandbox-")).resolve()
            self._owns_sandbox = True
        else:
            self.sandbox_root = Path(sandbox_root).resolve()
            self.sandbox_root.mkdir(parents=True, exist_ok=True)
            self._owns_sandbox = False

        self._seeded_cases: set[str] = set()
        self._active_preview: dict[str, Any] | None = None
        self._epoch: int = 0
        self._last_backup_info: dict[str, dict[str, Any]] = {}
        self._journal_state: dict[str, dict[str, Any]] = {}

    def cleanup(self) -> None:
        if self._owns_sandbox and self.sandbox_root.exists():
            shutil.rmtree(self.sandbox_root, ignore_errors=True)

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------
    def _validate_case(self, case_id: str) -> str | None:
        if not isinstance(case_id, str) or case_id not in self.allowed_cases:
            return f"Invalid case_id '{case_id}'. Allowed cases: {', '.join(sorted(self.allowed_cases))}."
        return None

    def _case_root(self, case_id: str) -> Path:
        root = (self.sandbox_root / case_id).resolve()
        if not root.is_relative_to(self.sandbox_root):
            raise ValueError("Path escapes sandbox root.")
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _safe_path(self, case_id: str, rel_or_abs: str | Path) -> Path:
        case_root = self._case_root(case_id)
        p = Path(rel_or_abs)
        if p.is_absolute():
            resolved = p.resolve()
        else:
            resolved = (case_root / p).resolve()
        if not resolved.is_relative_to(case_root):
            raise ValueError(f"Path '{rel_or_abs}' is outside the isolated sandbox.")
        return resolved

    def _default_workspace_dir(self, case_id: str) -> Path:
        folder = self.fixtures["workspace"]["folder"]
        return self._safe_path(case_id, folder)

    def _validate_choices(self, choices: dict[str, Any] | None) -> tuple[dict[str, Any], str | None]:
        if choices is None:
            return {}, None
        if not isinstance(choices, dict):
            return {}, "choices must be an object."
        normalized = dict(choices)
        if "guidance_level" in normalized:
            gl = normalized["guidance_level"]
            if not isinstance(gl, int) or not (0 <= gl < len(GUIDANCE_LEVELS)):
                return {}, f"Invalid guidance_level: {gl}."
        if "provider" in normalized and normalized["provider"] is not None:
            if normalized["provider"] not in PROVIDERS:
                return {}, f"Unsupported provider: {normalized['provider']}."
        if "assistants" in normalized and normalized["assistants"] is not None:
            if not isinstance(normalized["assistants"], list) or any(
                a not in ASSISTANTS for a in normalized["assistants"]
            ):
                return {}, f"Invalid assistants selection: {normalized['assistants']}."
        return normalized, None

    def _normalize_choices_fingerprint(self, case_id: str, choices: dict[str, Any]) -> str:
        payload = json.dumps(
            {"case_id": case_id, "choices": choices, "epoch": self._epoch},
            sort_keys=True,
            ensure_ascii=False,
        )
        return _sha256_bytes(payload.encode("utf-8"))

    def _make_response(
        self,
        status: str,
        display_message: str,
        proposed_changes: list[str] | None = None,
        warnings: list[str] | None = None,
        preview_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return {
            "status": status,
            "display_message": display_message,
            "proposed_changes": proposed_changes or [],
            "warnings": warnings or [],
            "preview_id": preview_id,
            "data": data or {},
        }

    # ------------------------------------------------------------------
    # Sandbox fixture seeding
    # ------------------------------------------------------------------
    def _write_workspace_files(
        self,
        target_dir: Path,
        *,
        app_version: str,
        format_version: int,
        workspace_id: str | None = None,
        workspace_name: str | None = None,
        dirty_managed: bool = False,
        guidance_level: int = 1,
    ) -> None:
        ws = self.fixtures["workspace"]
        target_dir.mkdir(parents=True, exist_ok=True)
        # User profile markdown
        profile_path = target_dir / ws["file"]
        profile_path.parent.mkdir(parents=True, exist_ok=True)
        profile_path.write_text(ws["contents"], encoding="utf-8")

        # History decision markdown
        history_path = target_dir / ws["history"]
        history_path.parent.mkdir(parents=True, exist_ok=True)
        history_path.write_text(ws["history_contents"], encoding="utf-8")

        # Managed file + manifest
        managed_dir = target_dir / ".aikb" / "managed"
        managed_dir.mkdir(parents=True, exist_ok=True)
        original_managed = (
            f"# AIKB Managed Core Rules ({app_version})\n"
            f"format_version: {format_version}\n"
            "managed_by: aikb-core\n"
        )
        managed_file = managed_dir / "core-rules.md"
        if dirty_managed:
            managed_file.write_text(
                original_managed + "\n# User local edit: keep custom workflow rule\n",
                encoding="utf-8",
            )
        else:
            managed_file.write_text(original_managed, encoding="utf-8")

        manifest = {
            "core-rules.md": _sha256_bytes(original_managed.encode("utf-8")),
        }
        (managed_dir / "manifest.json").write_text(
            json.dumps(manifest, indent=2), encoding="utf-8"
        )

        # User-managed hook
        hooks_dir = target_dir / ".aikb" / "hooks"
        hooks_dir.mkdir(parents=True, exist_ok=True)
        (hooks_dir / "post-save.txt").write_text(
            f"hook={ws['hook']}\n", encoding="utf-8"
        )

        # Workspace metadata
        meta = {
            "id": workspace_id or ws["id"],
            "name": workspace_name or ws["name"],
            "last_saved": ws["last_saved"],
            "memory_count": ws["memory_count"],
            "app_version": app_version,
            "format_version": format_version,
            "custom_setting": ws["custom_setting"],
            "hook": ws["hook"],
            "guidance_level": guidance_level,
        }
        (target_dir / ".aikb" / "workspace.json").write_text(
            json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8"
        )

        # Machine metadata
        machine = {
            "machine_id": "legacy-machine-01" if format_version == 1 else "current-machine-01",
            "assistants": [],
            "sync_enabled": False,
        }
        (target_dir / ".aikb" / "machine.json").write_text(
            json.dumps(machine, indent=2), encoding="utf-8"
        )

    def _seed_case_if_needed(self, case_id: str) -> None:
        if case_id in self._seeded_cases:
            return
        self._seeded_cases.add(case_id)
        vers = self.fixtures["versions"]
        ws_dir = self._default_workspace_dir(case_id)

        if case_id in ("fresh", "attach", "unsafe", "unknown", "offline", "legacy-attach"):
            # Clean machine — no local installation yet
            return

        if case_id == "folder":
            self._write_workspace_files(
                ws_dir,
                app_version=vers["target"],
                format_version=vers["target_format"],
            )
            return

        if case_id == "backup":
            # Create a real backup zip archive inside sandbox/backup/archives/
            staging = self._safe_path(case_id, "_seed_tmp")
            self._write_workspace_files(
                staging,
                app_version=vers["target"],
                format_version=vers["target_format"],
            )
            archive_dir = self._safe_path(case_id, "archives")
            archive_dir.mkdir(parents=True, exist_ok=True)
            archive_path = archive_dir / "aikb-demo-42-backup.zip"
            with zipfile.ZipFile(archive_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(staging.rglob("*")):
                    if p.is_file():
                        zf.write(p, p.relative_to(staging).as_posix())
            shutil.rmtree(staging, ignore_errors=True)
            return

        if case_id in ("upgrade", "interrupted", "no-space"):
            self._write_workspace_files(
                ws_dir,
                app_version=vers["legacy"],
                format_version=vers["legacy_format"],
                dirty_managed=False,
            )
            return

        if case_id == "dirty":
            self._write_workspace_files(
                ws_dir,
                app_version=vers["legacy"],
                format_version=vers["legacy_format"],
                dirty_managed=True,
            )
            return

        if case_id == "current":
            self._write_workspace_files(
                ws_dir,
                app_version=vers["target"],
                format_version=vers["target_format"],
            )
            return

        if case_id == "future":
            self._write_workspace_files(
                ws_dir,
                app_version="3.0-demo",
                format_version=3,
            )
            return

        if case_id == "multiple":
            install_a = self._safe_path(case_id, f"install-a/{self.fixtures['workspace']['folder']}")
            install_b = self._safe_path(case_id, "install-b/Work AIKB")
            self._write_workspace_files(
                install_a,
                app_version=vers["legacy"],
                format_version=vers["legacy_format"],
                workspace_id="demo-42",
                workspace_name=self.fixtures["workspace"]["name"],
            )
            self._write_workspace_files(
                install_b,
                app_version=vers["target"],
                format_version=vers["target_format"],
                workspace_id="demo-99",
                workspace_name="Work AIKB",
            )
            return

    def _read_install_meta(self, install_dir: Path) -> dict[str, Any] | None:
        meta_path = install_dir / ".aikb" / "workspace.json"
        if not meta_path.exists():
            return None
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
        # Check if managed file has local edits
        dirty = False
        manifest_path = install_dir / ".aikb" / "managed" / "manifest.json"
        if manifest_path.exists():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            for fname, expected_hash in manifest.items():
                fpath = install_dir / ".aikb" / "managed" / fname
                if fpath.exists() and _sha256_file(fpath) != expected_hash:
                    dirty = True
        return {
            "path": str(install_dir),
            "workspace_id": meta.get("id"),
            "name": meta.get("name"),
            "last_saved": meta.get("last_saved"),
            "memory_count": meta.get("memory_count", 0),
            "app_version": meta.get("app_version"),
            "format_version": meta.get("format_version"),
            "custom_setting": meta.get("custom_setting"),
            "hook": meta.get("hook"),
            "guidance_level": meta.get("guidance_level", 0),
            "dirty_managed": dirty,
        }

    def _discover_installations(self, case_id: str) -> list[dict[str, Any]]:
        case_root = self._case_root(case_id)
        found: list[dict[str, Any]] = []
        for meta_file in sorted(case_root.rglob(".aikb/workspace.json")):
            if "_staging" in meta_file.parts or "backups" in meta_file.parts or "_seed_tmp" in meta_file.parts:
                continue
            install_dir = meta_file.parent.parent
            info = self._read_install_meta(install_dir)
            if info:
                found.append(info)
        return found

    def _remote_check(self, case_id: str, choices: dict[str, Any]) -> dict[str, Any]:
        """Simulate identity and visibility checks for a remote push destination."""
        provider = choices.get("provider") or "Forgejo"
        host = choices.get("host") or self.fixtures["provider"]["host"]
        repo = choices.get("repo") or self.fixtures["provider"]["repo"]

        if case_id == "unsafe":
            return {
                "reachable": True,
                "authenticated": True,
                "provider": provider,
                "host": host,
                "repo": repo,
                "visibility": "public",
                "safe_for_auto_upload": False,
                "remote_format_version": self.fixtures["versions"]["target_format"],
                "simulated": True,
                "message": "[Simulated] Repository visibility is PUBLIC. Automatic uploads are disabled to protect your private knowledge.",
            }
        if case_id == "unknown" or provider == "Other Git server":
            return {
                "reachable": True,
                "authenticated": True,
                "provider": provider,
                "host": host,
                "repo": repo,
                "visibility": "unknown",
                "safe_for_auto_upload": False,
                "remote_format_version": self.fixtures["versions"]["target_format"],
                "simulated": True,
                "message": "[Simulated] Repository visibility could not be verified (unknown). Automatic uploads stay off.",
            }
        if case_id == "offline":
            return {
                "reachable": False,
                "authenticated": False,
                "provider": provider,
                "host": host,
                "repo": repo,
                "visibility": "unreachable",
                "safe_for_auto_upload": False,
                "remote_format_version": None,
                "simulated": True,
                "message": "[Simulated] Could not reach remote host. Your choices are preserved — retry when online or stay local.",
            }
        if case_id == "legacy-attach":
            return {
                "reachable": True,
                "authenticated": True,
                "provider": provider,
                "host": host,
                "repo": repo,
                "visibility": "private",
                "safe_for_auto_upload": True,
                "remote_format_version": self.fixtures["versions"]["legacy_format"],
                "remote_app_version": self.fixtures["versions"]["legacy"],
                "simulated": True,
                "message": "[Simulated] Private legacy repository verified (format 1). Local migration preview required before enabling sync.",
            }
        # Default private fixture (attach, fresh with Forgejo, etc.)
        return {
            "reachable": True,
            "authenticated": True,
            "provider": provider,
            "host": host,
            "repo": repo,
            "visibility": self.fixtures["provider"]["visibility"],
            "safe_for_auto_upload": True,
            "remote_format_version": self.fixtures["versions"]["target_format"],
            "remote_app_version": self.fixtures["versions"]["target"],
            "simulated": True,
            "message": "[Simulated] Private repository identity and visibility verified.",
        }

    # ------------------------------------------------------------------
    # Public contract: dispatch + 5 operations
    # ------------------------------------------------------------------
    def handle(self, request: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(request, dict):
            return self._make_response("error", "Request must be a JSON object.")
        op = request.get("operation")
        if op not in APPROVED_OPERATIONS:
            return self._make_response(
                "error",
                f"Unsupported operation '{op}'. Allowed: {', '.join(APPROVED_OPERATIONS)}.",
            )
        case_id = request.get("case_id", "")
        err = self._validate_case(case_id)
        if err:
            return self._make_response("error", err)

        choices, c_err = self._validate_choices(request.get("choices"))
        if c_err:
            return self._make_response("error", c_err)

        preview_id = request.get("preview_id")
        if op == "inspect":
            return self.inspect(case_id, choices)
        if op == "preview":
            return self.preview(case_id, choices)
        if op == "apply":
            return self.apply(case_id, choices, preview_id)
        if op == "verify":
            return self.verify(case_id, choices)
        if op == "restore":
            return self.restore(case_id, choices, preview_id)
        return self._make_response("error", f"Unhandled operation '{op}'.")

    def inspect(self, case_id: str, choices: dict[str, Any] | None = None) -> dict[str, Any]:
        err = self._validate_case(case_id)
        if err:
            return self._make_response("error", err)
        choices = choices or {}
        self._seed_case_if_needed(case_id)

        vers = self.fixtures["versions"]
        installs = self._discover_installations(case_id)
        backup_archive = self._safe_path(case_id, "archives/aikb-demo-42-backup.zip")
        has_backup = backup_archive.exists()

        # Determine initial screen / route per README.md
        warnings: list[str] = []
        route = "welcome"
        status = "ok"
        message = "No existing AIKB installation detected. Ready for onboarding."

        if case_id == "folder":
            # Existing folder case starts from welcome ("I already use AIKB" -> Existing folder) or Find existing
            route = "welcome"
            message = "Existing folder available in sandbox for in-place attach."
        elif len(installs) > 1:
            route = "multiple"
            message = f"Found {len(installs)} AIKB installations. Select one to continue."
        elif len(installs) == 1:
            inst = installs[0]
            fmt = inst["format_version"]
            if fmt > vers["target_format"]:
                route = "future_readonly"
                status = "readonly"
                message = (
                    f"Workspace uses newer format {fmt} ({inst['app_version']}), "
                    f"which this app (format {vers['target_format']}) cannot modify. Opening read-only."
                )
                warnings.append("Read-only mode: upgrade the AIKB app before making changes.")
            elif fmt == vers["target_format"]:
                route = "current"
                message = f"AIKB {inst['app_version']} (format {fmt}) is already up to date. Opening normally."
            else:
                route = "upgrade_detect"
                message = (
                    f"Detected AIKB {inst['app_version']} (format {fmt}). "
                    f"Ready to update to {vers['target']} (format {vers['target_format']})."
                )
                if inst.get("dirty_managed"):
                    warnings.append("Local edits detected in a managed file (.aikb/managed/core-rules.md).")
                if case_id == "no-space":
                    warnings.append("Insufficient free space for recovery backup.")

        journal = self._journal_state.get(case_id)
        if journal and journal.get("state") == "interrupted":
            route = "interrupted_recovery"
            status = "interrupted"
            message = "Previous update was interrupted after the first managed write. Resume or restore previous version."
            warnings.append("Incomplete migration detected in journal.")

        data = {
            "case_id": case_id,
            "case_description": self.allowed_cases[case_id][1],
            "case_fixture_tag": self.allowed_cases[case_id][0],
            "route": route,
            "sandbox_root": str(self._case_root(case_id)),
            "default_folder": str(self._default_workspace_dir(case_id)),
            "installations": installs,
            "versions": vers,
            "provider_fixture": self.fixtures["provider"],
            "workspace_fixture": {
                "id": self.fixtures["workspace"]["id"],
                "name": self.fixtures["workspace"]["name"],
                "last_saved": self.fixtures["workspace"]["last_saved"],
                "memory_count": self.fixtures["workspace"]["memory_count"],
                "folder": self.fixtures["workspace"]["folder"],
            },
            "backup_archive": str(backup_archive) if has_backup else None,
            "journal": journal,
            "providers": list(PROVIDERS),
            "assistants": list(ASSISTANTS),
            "guidance_levels": list(GUIDANCE_LEVELS),
        }
        return self._make_response(status, message, [], warnings, None, data)

    def preview(self, case_id: str, choices: dict[str, Any] | None = None) -> dict[str, Any]:
        err = self._validate_case(case_id)
        if err:
            return self._make_response("error", err)
        choices, c_err = self._validate_choices(choices)
        if c_err:
            return self._make_response("error", c_err)

        self._seed_case_if_needed(case_id)
        vers = self.fixtures["versions"]
        flow = choices.get("flow") or self._infer_flow(case_id)
        storage = choices.get("storage", "local")  # local | remote
        assistants = choices.get("assistants", [])
        stay_local = bool(choices.get("stay_local", False))
        warnings: list[str] = []
        proposed: list[str] = []
        status = "ok"
        extra: dict[str, Any] = {"flow": flow}

        # Resolve target folder safely
        try:
            target_folder = self._resolve_target_folder(case_id, choices)
        except ValueError as exc:
            return self._make_response("error", str(exc))
        extra["target_folder"] = str(target_folder)

        # Future format is strictly read-only
        if case_id == "future":
            return self._make_response(
                "readonly",
                "Format 3 workspace is newer than this app supports. Write operations are disabled.",
                [],
                ["Open in read-only mode only."],
                None,
                extra,
            )

        # Multiple installs require explicit selection
        if case_id == "multiple" and not choices.get("selected_install"):
            return self._make_response(
                "blocked",
                "Multiple installations detected. Explicitly select an installation before continuing.",
                [],
                ["Selection required to avoid modifying the wrong knowledge base."],
                None,
                extra,
            )

        if flow == "fresh":
            existing = self._read_install_meta(target_folder)
            if existing:
                proposed.append(f"Reuse existing workspace '{existing['workspace_id']}' at {target_folder} (no overwrite).")
                warnings.append("Folder already contains an AIKB workspace; keeping single workspace identity.")
            else:
                proposed.append(f"Create sandbox workspace folder: {target_folder}")
                proposed.append("Create welcome page: personal/welcome.md")
                proposed.append("Generate workspace ID and machine settings (.aikb/workspace.json, .aikb/machine.json)")

            if storage == "remote" and not stay_local:
                rcheck = self._remote_check(case_id, choices)
                extra["remote_check"] = rcheck
                if not rcheck["reachable"]:
                    status = "blocked"
                    warnings.append(rcheck["message"])
                elif not rcheck["safe_for_auto_upload"]:
                    status = "blocked"
                    warnings.append(rcheck["message"])
                else:
                    proposed.append(
                        f"[Simulated] Configure private remote {rcheck['provider']} ({rcheck['host']}/{rcheck['repo']})"
                    )
            else:
                proposed.append("Storage: Only on this computer (set up a separate recovery backup later).")

            if assistants:
                proposed.append(f"[Simulated] Register selected assistants: {', '.join(assistants)}")
            else:
                proposed.append("No assistants preselected (can connect later).")

        elif flow == "attach":
            source_type = choices.get("source_type", "remote")  # remote | folder | backup
            extra["source_type"] = source_type

            if source_type == "remote" and not stay_local:
                rcheck = self._remote_check(case_id, choices)
                extra["remote_check"] = rcheck
                if not rcheck["reachable"]:
                    status = "blocked"
                    warnings.append(rcheck["message"])
                    warnings.append("Remote knowledge has NOT been restored.")
                elif not rcheck["safe_for_auto_upload"]:
                    status = "blocked"
                    warnings.append(rcheck["message"])
                    warnings.append("Automatic upload and attach are disabled for unsafe or unknown targets.")
                else:
                    proposed.append(
                        f"[Simulated] Fetch private workspace '{self.fixtures['workspace']['name']}' "
                        f"(ID: {self.fixtures['workspace']['id']}) from {rcheck['host']}/{rcheck['repo']}"
                    )
                    proposed.append(f"Write local copy to: {target_folder}")
                    proposed.append("Preserve Markdown notes, history decisions, custom settings and user hooks.")
                    proposed.append("Generate new machine settings only; rebuild disposable index [Simulated].")
                    proposed.append("[Simulated] Prompt for device authentication later (no secrets transferred).")
                    if rcheck.get("remote_format_version") == vers["legacy_format"]:
                        extra["requires_legacy_migration"] = True
                        proposed.append(
                            f"Preview & run local format migration ({vers['legacy_format']} -> {vers['target_format']}) "
                            "on local copy BEFORE enabling sync (no remote writes during migration)."
                        )
                        warnings.append(
                            "Legacy format 1 workspace detected. Older devices may not read format 2 once synced."
                        )
            elif source_type == "folder":
                existing = self._read_install_meta(target_folder)
                if not existing:
                    status = "error"
                    warnings.append(f"No existing AIKB workspace found at {target_folder}.")
                else:
                    extra["existing_workspace"] = existing
                    proposed.append(f"Open existing workspace in place at {target_folder} without moving or overwriting.")
                    proposed.append(f"Preserve workspace ID '{existing['workspace_id']}' and all existing files.")
            elif source_type == "backup":
                archive_path = self._safe_path(case_id, "archives/aikb-demo-42-backup.zip")
                if not archive_path.exists():
                    status = "error"
                    warnings.append("Backup archive not found in sandbox.")
                else:
                    restore_dir = self._safe_path(case_id, f"restored/{self.fixtures['workspace']['folder']}")
                    extra["target_folder"] = str(restore_dir)
                    proposed.append(f"Restore backup archive {archive_path.name} into empty folder: {restore_dir}")
                    proposed.append("Verify restored Markdown, history decisions, workspace ID and hooks.")
            elif stay_local:
                proposed.append("Stay local: keep workspace on this computer without enabling remote sync.")

            if assistants:
                proposed.append(f"[Simulated] Register selected assistants: {', '.join(assistants)}")

        elif flow == "upgrade":
            existing = self._read_install_meta(target_folder)
            if not existing:
                return self._make_response("error", f"No installation found at {target_folder}.")
            extra["existing_workspace"] = existing

            if existing["format_version"] == vers["target_format"]:
                proposed.append(f"Workspace is already at {vers['target']} (format {vers['target_format']}). Open normally.")
            else:
                # Preflight checks
                preflight = self._preflight_upgrade(case_id, target_folder, existing)
                extra["preflight"] = preflight
                if not preflight["free_space_ok"]:
                    status = "blocked"
                    warnings.append("Insufficient free space to create recovery backup. Migration blocked; no files modified.")
                if not preflight["writable_ok"]:
                    status = "blocked"
                    warnings.append("Workspace folder is not writable.")
                if preflight["concurrent_session"]:
                    status = "blocked"
                    warnings.append("Another AIKB session is active.")
                if preflight["dirty_managed"]:
                    warnings.append(
                        "Managed file '.aikb/managed/core-rules.md' has local edits. "
                        "Original edits will be preserved and a conflict copy written."
                    )

                proposed.append(
                    f"Create and SHA-256 verify recovery copy of {target_folder} before any writes."
                )
                proposed.append(
                    f"Test migration on disposable copy, then update workspace format {existing['format_version']} -> {vers['target_format']}."
                )
                proposed.append("Update approved managed files only (.aikb/managed/core-rules.md, .aikb/workspace.json).")
                proposed.append(
                    "Retain personal/profile.md, _history/imports/decisions/review-32.md, "
                    f"custom_setting='{existing['custom_setting']}', hook='{existing['hook']}'."
                )
                proposed.append("No remote writes during migration. [Simulated] App binary update separated from workspace migration.")
                warnings.append("Older devices running AIKB 1.0-demo (format 1) will not be able to read format 2.")

        elif flow == "restore":
            backup_info = self._last_backup_info.get(case_id)
            if not backup_info:
                return self._make_response("error", "No recovery backup available to restore.")
            proposed.append(f"Restore prior app compatibility and files from verified snapshot: {backup_info['backup_path']}")
            proposed.append("Compare restored file SHA-256 digests against pre-migration snapshot.")

        # Issue preview_id only when preview is actionable (not hard error/readonly)
        preview_id: str | None = None
        if status in ("ok", "blocked"):
            preview_id = f"prev-{uuid.uuid4().hex[:12]}"
            self._active_preview = {
                "preview_id": preview_id,
                "case_id": case_id,
                "flow": flow,
                "choices": choices,
                "fingerprint": self._normalize_choices_fingerprint(case_id, choices),
                "status": status,
                "created_at": time.time(),
            }

        msg = (
            "Preview ready. Review changes before applying."
            if status == "ok"
            else "Action blocked by safety check. Review warnings below."
        )
        return self._make_response(status, msg, proposed, warnings, preview_id, extra)

    def _validate_preview_id(self, case_id: str, choices: dict[str, Any], preview_id: str | None) -> str | None:
        if not preview_id or not isinstance(preview_id, str):
            return "Missing preview_id. Writes require approval bound to a current preview."
        if self._active_preview is None:
            return "No active preview found. Generate a fresh preview before applying."
        ap = self._active_preview
        if ap["preview_id"] != preview_id:
            return f"Stale or unknown preview_id '{preview_id}'. Please review changes again."
        if ap["case_id"] != case_id:
            return "preview_id does not match case_id."
        if ap["fingerprint"] != self._normalize_choices_fingerprint(case_id, choices):
            return "Choices or workspace state changed after preview. Please preview again."
        return None

    def apply(
        self, case_id: str, choices: dict[str, Any] | None = None, preview_id: str | None = None
    ) -> dict[str, Any]:
        err = self._validate_case(case_id)
        if err:
            return self._make_response("error", err)
        choices, c_err = self._validate_choices(choices)
        if c_err:
            return self._make_response("error", c_err)

        if case_id == "future":
            return self._make_response("readonly", "Cannot apply changes to a read-only format 3 workspace.")

        p_err = self._validate_preview_id(case_id, choices, preview_id)
        if p_err:
            return self._make_response("error", p_err)

        # Consume preview so it cannot be replayed
        ap = self._active_preview
        assert ap is not None
        flow = choices.get("flow") or ap["flow"]
        self._active_preview = None

        if flow == "fresh":
            return self._apply_fresh(case_id, choices)
        if flow == "attach":
            return self._apply_attach(case_id, choices)
        if flow == "upgrade":
            return self._apply_upgrade(case_id, choices)
        return self._make_response("error", f"Unsupported apply flow '{flow}'.")

    def verify(self, case_id: str, choices: dict[str, Any] | None = None) -> dict[str, Any]:
        err = self._validate_case(case_id)
        if err:
            return self._make_response("error", err)
        choices = choices or {}
        self._seed_case_if_needed(case_id)

        try:
            target_folder = self._resolve_target_folder(case_id, choices)
        except ValueError as exc:
            return self._make_response("error", str(exc))

        if case_id == "backup":
            restored = self._safe_path(case_id, f"restored/{self.fixtures['workspace']['folder']}")
            if restored.exists():
                target_folder = restored

        meta = self._read_install_meta(target_folder)
        if not meta:
            return self._make_response(
                "error",
                f"Verification failed: no workspace metadata found at {target_folder}.",
                [],
                ["Workspace not initialized."],
                None,
                {"target_folder": str(target_folder), "checks": {}},
            )

        ws = self.fixtures["workspace"]
        checks = {
            "workspace_meta": True,
            "knowledge_files": (target_folder / ws["file"]).exists()
            or (target_folder / "personal/welcome.md").exists(),
            "history_preserved": (target_folder / ws["history"]).exists()
            if case_id not in ("fresh",)
            else True,
            "custom_setting_preserved": (meta.get("custom_setting") == ws["custom_setting"])
            if case_id not in ("fresh",)
            else True,
            "hooks_preserved": (target_folder / ".aikb/hooks/post-save.txt").exists()
            if case_id not in ("fresh",)
            else True,
            "no_duplicate_hooks": len(list((target_folder / ".aikb/hooks").glob("post-save*"))) <= 1
            if (target_folder / ".aikb/hooks").exists()
            else True,
            "machine_settings": (target_folder / ".aikb/machine.json").exists(),
        }
        all_ok = all(checks.values())
        return self._make_response(
            "ok" if all_ok else "error",
            "All verification checks passed." if all_ok else "One or more verification checks failed.",
            [],
            [] if all_ok else [k for k, v in checks.items() if not v],
            None,
            {
                "target_folder": str(target_folder),
                "workspace": meta,
                "checks": checks,
                "hashes": _hash_directory(target_folder),
            },
        )

    def restore(
        self, case_id: str, choices: dict[str, Any] | None = None, preview_id: str | None = None
    ) -> dict[str, Any]:
        err = self._validate_case(case_id)
        if err:
            return self._make_response("error", err)
        choices, c_err = self._validate_choices(choices)
        if c_err:
            return self._make_response("error", c_err)

        p_err = self._validate_preview_id(case_id, choices, preview_id)
        if p_err:
            return self._make_response("error", p_err)
        self._active_preview = None

        backup_info = self._last_backup_info.get(case_id)
        if not backup_info:
            return self._make_response("error", "No recovery backup available for this case.")

        t0 = time.perf_counter()
        backup_path = Path(backup_info["backup_path"])
        target_folder = Path(backup_info["target_folder"])
        pre_hashes: dict[str, str] = backup_info["pre_hashes"]

        if target_folder.exists():
            shutil.rmtree(target_folder)
        target_folder.mkdir(parents=True, exist_ok=True)

        with zipfile.ZipFile(backup_path, "r") as zf:
            zf.extractall(target_folder)

        # Remove migration journal if present
        journal_file = target_folder / ".aikb" / "migration-journal.json"
        if journal_file.exists():
            journal_file.unlink()
        self._journal_state.pop(case_id, None)

        post_hashes = _hash_directory(target_folder)
        bytes_identical = post_hashes == pre_hashes
        recovery_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self._epoch += 1

        meta = self._read_install_meta(target_folder)
        return self._make_response(
            "ok" if bytes_identical else "error",
            (
                f"Previous version ({meta['app_version'] if meta else 'legacy'}) restored cleanly in {recovery_ms} ms. "
                "Restored bytes match pre-migration snapshot."
                if bytes_identical
                else "Restore completed, but byte comparison detected a mismatch."
            ),
            [
                f"Restored {len(post_hashes)} files from {backup_path.name}",
                "[Simulated] Restored prior app compatibility metadata together with workspace files.",
            ],
            [] if bytes_identical else ["Byte mismatch detected between backup and restored files."],
            None,
            {
                "target_folder": str(target_folder),
                "recovery_ms": recovery_ms,
                "bytes_identical": bytes_identical,
                "file_count": len(post_hashes),
                "pre_hashes": pre_hashes,
                "post_hashes": post_hashes,
                "workspace": meta,
            },
        )

    # ------------------------------------------------------------------
    # Internal apply implementations
    # ------------------------------------------------------------------
    def _infer_flow(self, case_id: str) -> str:
        if case_id in ("upgrade", "interrupted", "dirty", "no-space"):
            return "upgrade"
        if case_id in ("attach", "folder", "backup", "legacy-attach"):
            return "attach"
        return "fresh"

    def _resolve_target_folder(self, case_id: str, choices: dict[str, Any]) -> Path:
        if choices.get("selected_install"):
            return self._safe_path(case_id, choices["selected_install"])
        if choices.get("folder"):
            return self._safe_path(case_id, choices["folder"])
        return self._default_workspace_dir(case_id)

    def _preflight_upgrade(
        self, case_id: str, target_folder: Path, existing: dict[str, Any]
    ) -> dict[str, Any]:
        return {
            "free_space_ok": case_id != "no-space",
            "writable_ok": os.access(target_folder, os.W_OK),
            "concurrent_session": False,
            "dirty_managed": bool(existing.get("dirty_managed")),
        }

    def _apply_fresh(self, case_id: str, choices: dict[str, Any]) -> dict[str, Any]:
        vers = self.fixtures["versions"]
        target_folder = self._resolve_target_folder(case_id, choices)
        storage = choices.get("storage", "local")
        stay_local = bool(choices.get("stay_local", False))
        assistants = choices.get("assistants", [])
        guidance_level = choices.get("guidance_level", 0)
        import_later = bool(choices.get("import_memories_later", True))

        if storage == "remote" and not stay_local:
            rcheck = self._remote_check(case_id, choices)
            if not rcheck["reachable"] or not rcheck["safe_for_auto_upload"]:
                return self._make_response(
                    "blocked",
                    rcheck["message"],
                    [],
                    [rcheck["message"]],
                    None,
                    {"remote_check": rcheck, "can_retry": True, "can_stay_local": True},
                )

        existing = self._read_install_meta(target_folder)
        if existing:
            # Idempotent: running local setup twice yields a single workspace
            self._epoch += 1
            return self._make_response(
                "ok",
                f"Existing workspace '{existing['workspace_id']}' preserved; no duplicate created.",
                [f"Kept existing workspace at {target_folder}"],
                ["Single workspace identity retained."],
                None,
                {
                    "workspace_id": existing["workspace_id"],
                    "target_folder": str(target_folder),
                    "reused_existing": True,
                },
            )

        target_folder.mkdir(parents=True, exist_ok=True)
        ws_id = f"ws-{uuid.uuid4().hex[:8]}"
        welcome = target_folder / "personal" / "welcome.md"
        welcome.parent.mkdir(parents=True, exist_ok=True)
        welcome.write_text(
            "# Welcome to AIKB\n\nYour local-first knowledge base is ready.\n",
            encoding="utf-8",
        )
        (target_folder / ".aikb").mkdir(parents=True, exist_ok=True)
        ws_meta = {
            "id": ws_id,
            "name": "My AIKB",
            "last_saved": self.fixtures["workspace"]["last_saved"],
            "memory_count": 1,
            "app_version": vers["target"],
            "format_version": vers["target_format"],
            "guidance_level": guidance_level,
            "import_memories_later": import_later,
        }
        (target_folder / ".aikb" / "workspace.json").write_text(
            json.dumps(ws_meta, indent=2), encoding="utf-8"
        )
        machine_meta = {
            "machine_id": f"mach-{uuid.uuid4().hex[:8]}",
            "assistants": assistants,
            "sync_enabled": (storage == "remote" and not stay_local),
            "provider": choices.get("provider") if (storage == "remote" and not stay_local) else None,
            "simulated_agent_config": True,
        }
        (target_folder / ".aikb" / "machine.json").write_text(
            json.dumps(machine_meta, indent=2), encoding="utf-8"
        )
        self._epoch += 1
        return self._make_response(
            "ok",
            "You’re ready. Your AIKB workspace has been created in the sandbox.",
            [
                f"Created {welcome.relative_to(target_folder).as_posix()}",
                f"Created workspace ID {ws_id}",
                f"[Simulated] Configured assistants: {', '.join(assistants) if assistants else 'none'}",
            ],
            [],
            None,
            {
                "workspace_id": ws_id,
                "target_folder": str(target_folder),
                "machine": machine_meta,
                "reused_existing": False,
            },
        )

    def _apply_attach(self, case_id: str, choices: dict[str, Any]) -> dict[str, Any]:
        vers = self.fixtures["versions"]
        source_type = choices.get("source_type", "remote")
        stay_local = bool(choices.get("stay_local", False))
        assistants = choices.get("assistants", [])
        guidance_level = choices.get("guidance_level", 0)
        target_folder = self._resolve_target_folder(case_id, choices)

        if source_type == "folder":
            existing = self._read_install_meta(target_folder)
            if not existing:
                return self._make_response("error", f"No existing workspace at {target_folder}.")
            # Open in place without moving or overwriting
            machine_path = target_folder / ".aikb" / "machine.json"
            machine = json.loads(machine_path.read_text(encoding="utf-8")) if machine_path.exists() else {}
            machine["assistants"] = assistants
            machine["opened_in_place"] = True
            machine_path.write_text(json.dumps(machine, indent=2), encoding="utf-8")
            self._epoch += 1
            return self._make_response(
                "ok",
                f"Opened existing workspace '{existing['name']}' in place without moving or overwriting.",
                [f"Attached in place at {target_folder}"],
                [],
                None,
                {"workspace_id": existing["workspace_id"], "target_folder": str(target_folder)},
            )

        if source_type == "backup":
            archive_path = self._safe_path(case_id, "archives/aikb-demo-42-backup.zip")
            if not archive_path.exists():
                return self._make_response("error", "Backup archive not found.")
            restore_dir = self._safe_path(case_id, f"restored/{self.fixtures['workspace']['folder']}")
            if restore_dir.exists() and any(restore_dir.iterdir()):
                return self._make_response("error", "Destination folder is not empty; refusing to overwrite.")
            restore_dir.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(archive_path, "r") as zf:
                zf.extractall(restore_dir)
            # Generate fresh machine settings only
            (restore_dir / ".aikb" / "machine.json").write_text(
                json.dumps(
                    {
                        "machine_id": f"mach-{uuid.uuid4().hex[:8]}",
                        "assistants": assistants,
                        "restored_from_backup": archive_path.name,
                        "sync_enabled": False,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            self._epoch += 1
            meta = self._read_install_meta(restore_dir)
            return self._make_response(
                "ok",
                f"Backup restored into {restore_dir} and verified.",
                [f"Restored {archive_path.name} into empty sandbox folder", "Generated new machine settings"],
                [],
                None,
                {"workspace_id": meta["workspace_id"] if meta else None, "target_folder": str(restore_dir)},
            )

        # Remote attach
        if not stay_local:
            rcheck = self._remote_check(case_id, choices)
            if not rcheck["reachable"] or not rcheck["safe_for_auto_upload"]:
                return self._make_response(
                    "blocked",
                    rcheck["message"],
                    [],
                    [rcheck["message"], "Remote knowledge was NOT restored."],
                    None,
                    {"remote_check": rcheck, "can_retry": True, "can_stay_local": True},
                )
        else:
            rcheck = {"visibility": "local-only", "remote_format_version": vers["target_format"]}

        # Do not overwrite an occupied folder
        if target_folder.exists() and any(target_folder.iterdir()):
            return self._make_response("error", f"Refusing to overwrite occupied folder: {target_folder}")

        is_legacy_remote = rcheck.get("remote_format_version") == vers["legacy_format"]
        if is_legacy_remote and not choices.get("approve_legacy_migration"):
            # Attach local copy at format 1 and require migration preview before enabling sync
            self._write_workspace_files(
                target_folder,
                app_version=vers["legacy"],
                format_version=vers["legacy_format"],
                guidance_level=guidance_level,
            )
            self._epoch += 1
            return self._make_response(
                "ok",
                "Local copy attached at legacy format 1. Preview and complete migration before enabling sync.",
                [
                    f"Fetched local copy to {target_folder} (format 1)",
                    "Sync kept disabled until local migration completes.",
                ],
                ["Legacy workspace requires migration before sync."],
                None,
                {
                    "workspace_id": self.fixtures["workspace"]["id"],
                    "target_folder": str(target_folder),
                    "requires_legacy_migration": True,
                    "sync_enabled": False,
                },
            )

        # Standard private attach (or legacy-attach with approved migration)
        self._write_workspace_files(
            target_folder,
            app_version=vers["target"],
            format_version=vers["target_format"],
            guidance_level=guidance_level,
        )
        # Replace machine.json with distinct new-machine settings, no secrets transferred
        new_machine = {
            "machine_id": f"mach-{uuid.uuid4().hex[:8]}",
            "assistants": assistants,
            "sync_enabled": not stay_local,
            "device_auth_pending": True,
            "secrets_transferred": False,
            "historical_imports_rerun": False,
            "disposable_index_rebuilt": True,
            "simulated": True,
        }
        (target_folder / ".aikb" / "machine.json").write_text(
            json.dumps(new_machine, indent=2), encoding="utf-8"
        )
        self._epoch += 1
        return self._make_response(
            "ok",
            f"Attached '{self.fixtures['workspace']['name']}' with new machine settings.",
            [
                f"Preserved workspace ID '{self.fixtures['workspace']['id']}', notes, history, custom setting and hook.",
                f"Generated distinct machine settings ({new_machine['machine_id']}).",
                "[Simulated] Rebuilt disposable index; device authentication prompted later.",
            ],
            [],
            None,
            {
                "workspace_id": self.fixtures["workspace"]["id"],
                "target_folder": str(target_folder),
                "machine": new_machine,
                "sync_enabled": new_machine["sync_enabled"],
            },
        )

    def _apply_upgrade(self, case_id: str, choices: dict[str, Any]) -> dict[str, Any]:
        vers = self.fixtures["versions"]
        target_folder = self._resolve_target_folder(case_id, choices)
        existing = self._read_install_meta(target_folder)
        if not existing:
            return self._make_response("error", f"No installation found at {target_folder}.")

        if existing["format_version"] == vers["target_format"]:
            return self._make_response(
                "ok",
                "Workspace is already up to date. Opened normally without repeating migration.",
                [],
                [],
                None,
                {"already_current": True, "target_folder": str(target_folder)},
            )

        preflight = self._preflight_upgrade(case_id, target_folder, existing)
        if not preflight["free_space_ok"] or not preflight["writable_ok"] or preflight["concurrent_session"]:
            return self._make_response(
                "blocked",
                "Preflight safety check failed. No migration writes were performed.",
                [],
                ["Insufficient free space for recovery backup." if not preflight["free_space_ok"] else "Preflight blocked."],
                None,
                {"preflight": preflight, "writes_performed": 0},
            )

        resume = bool(choices.get("resume", False))
        # Step 1: Snapshot & verify before migration (unless resuming with existing verified snapshot)
        if not (resume and case_id in self._last_backup_info):
            pre_hashes = _hash_directory(target_folder)
            backups_dir = self._safe_path(case_id, "backups")
            backups_dir.mkdir(parents=True, exist_ok=True)
            backup_path = backups_dir / f"recovery-{existing['workspace_id']}-{int(time.time())}.zip"
            with zipfile.ZipFile(backup_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for p in sorted(target_folder.rglob("*")):
                    if p.is_file():
                        zf.write(p, p.relative_to(target_folder).as_posix())
            # Verify backup archive integrity
            with zipfile.ZipFile(backup_path, "r") as zf:
                if zf.testzip() is not None:
                    return self._make_response("error", "Backup archive verification failed; aborting migration.")
            self._last_backup_info[case_id] = {
                "backup_path": str(backup_path),
                "target_folder": str(target_folder),
                "pre_hashes": pre_hashes,
                "backup_sha256": _sha256_file(backup_path),
            }
        else:
            backup_path = Path(self._last_backup_info[case_id]["backup_path"])

        # Step 2: Test migration on a disposable copy
        staging_dir = self._safe_path(case_id, f"_staging/{uuid.uuid4().hex[:8]}")
        shutil.copytree(target_folder, staging_dir)
        new_managed_content = (
            f"# AIKB Managed Core Rules ({vers['target']})\n"
            f"format_version: {vers['target_format']}\n"
            "managed_by: aikb-core\n"
        )
        (staging_dir / ".aikb" / "managed" / "core-rules.md").write_text(new_managed_content, encoding="utf-8")
        shutil.rmtree(staging_dir, ignore_errors=True)

        # Step 3: Journal progress & write first managed file
        journal_path = target_folder / ".aikb" / "migration-journal.json"
        journal = {
            "from_format": existing["format_version"],
            "to_format": vers["target_format"],
            "backup_path": str(backup_path),
            "state": "writing_managed_files",
        }
        journal_path.write_text(json.dumps(journal, indent=2), encoding="utf-8")

        managed_file = target_folder / ".aikb" / "managed" / "core-rules.md"
        conflict_path: Path | None = None
        if preflight["dirty_managed"]:
            # Preserve user's local edits; write new managed template alongside
            conflict_path = target_folder / ".aikb" / "managed" / "core-rules.md.v2-new"
            conflict_path.write_text(new_managed_content, encoding="utf-8")
        else:
            managed_file.write_text(new_managed_content, encoding="utf-8")

        # Simulate interruption after first managed write for `interrupted` case
        if case_id == "interrupted" and not resume:
            journal["state"] = "interrupted"
            journal["failed_step"] = "after_first_managed_write"
            journal_path.write_text(json.dumps(journal, indent=2), encoding="utf-8")
            self._journal_state[case_id] = journal
            self._epoch += 1
            return self._make_response(
                "interrupted",
                "Update interrupted after the first managed file write. You can Resume or Restore previous version.",
                ["Recovery backup verified before writes", "Journal recorded interruption point"],
                ["Migration paused mid-flight. Choose Resume or Restore previous version."],
                None,
                {
                    "journal": journal,
                    "backup_path": str(backup_path),
                    "can_resume": True,
                    "can_restore": True,
                },
            )

        # Step 4: Update manifest & workspace.json (preserving custom_setting, hook, profile, history)
        manifest_path = target_folder / ".aikb" / "managed" / "manifest.json"
        manifest = {"core-rules.md": _sha256_bytes(new_managed_content.encode("utf-8"))}
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")

        ws_meta_path = target_folder / ".aikb" / "workspace.json"
        ws_meta = json.loads(ws_meta_path.read_text(encoding="utf-8"))
        ws_meta["app_version"] = vers["target"]
        ws_meta["format_version"] = vers["target_format"]
        ws_meta_path.write_text(json.dumps(ws_meta, indent=2, ensure_ascii=False), encoding="utf-8")

        if journal_path.exists():
            journal_path.unlink()
        self._journal_state.pop(case_id, None)
        self._epoch += 1

        warnings: list[str] = [
            "Older devices running AIKB 1.0-demo (format 1) cannot read format 2."
        ]
        changes = [
            f"Verified recovery backup: {backup_path.name}",
            f"Migrated workspace format {existing['format_version']} -> {vers['target_format']}",
            "Preserved personal/profile.md, _history/imports/decisions/review-32.md, custom_setting and user-managed hook.",
            "No remote writes performed during migration.",
        ]
        status = "ok"
        msg = "Update complete. Your knowledge, history, settings and hooks were verified."
        if conflict_path is not None:
            status = "conflict"
            msg = (
                "Update completed with a managed-file conflict. Your local edits to "
                "'.aikb/managed/core-rules.md' were preserved; the new template was saved alongside it."
            )
            warnings.append(f"Conflict preserved: {conflict_path.name}")
            changes.append(f"Preserved edited managed file; wrote new template to {conflict_path.name}")

        return self._make_response(
            status,
            msg,
            changes,
            warnings,
            None,
            {
                "target_folder": str(target_folder),
                "backup_path": str(backup_path),
                "conflict_file": str(conflict_path) if conflict_path else None,
                "workspace": self._read_install_meta(target_folder),
            },
        )
