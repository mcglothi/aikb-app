"""Unified AIKB 2.0 backend wiring M1, M2, M3, and M4 verified engines without duplication.

Imports directly from sibling milestone workspaces (`work/m1`, `work/m2`, `work/m3`, `work/m4`)
via isolated module loading so there is zero copied policy/screening/migration logic.
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import re
import sys
import uuid
from pathlib import Path
from types import ModuleType
from typing import Any

from aikb_app import VERSION, platform_dirs, sync_frontend, memory_store, legacy_markdown
from aikb_app.backup_window import BackupOwner
from aikb_app.auto_sync import AutoSyncOwner
from aikb_app.folder_change import FolderOwner
from aikb_app.harnesses import HARNESSES, HarnessOwner
from aikb_app.own_words import OwnWordsOwner
from aikb_app.record_owner import RecordOwner
from aikb_app.upgrade_owner import UpgradeOwner
from aikb_app.github_setup import GithubOwner
from aikb_app.notes_sync import NotesOwner
from aikb_app.better_search import BetterSearchOwner
from aikb_app.first_steps import FirstStepsOwner
from aikb_app.show_file import ReportOwner
from aikb_app.export_all import ExportOwner
from aikb_app.updates import UpdateOwner
from aikb_app.feedback import FeedbackOwner
from aikb_app.hand_edits import HandEditOwner
from aikb_app.note_list import NoteListOwner
from aikb_app.note_memories import NoteMemoriesOwner
from aikb_app.old_guides import GuideOwner
from aikb_app.messages import MessagesOwner
from aikb_app.agent_messages import AgentMessagesOwner
from aikb_app.history_window import HistoryOwner
from aikb_app.meld import MeldOwner
from aikb_app.app_settings import SettingsOwner, WindowPreferencesOwner
from aikb_app.m1.mcp_adapter import AikbM1McpAdapter
from aikb_app.m1.service import AikbM1Service
from aikb_app.m2 import migrator as _m2
from aikb_app.m3 import sync_and_restore as _m3
from aikb_app.m4 import support_bundle as _m4_support
from aikb_app.m4 import theme_tokens as _m4_themes


_UPGRADE_FIRST = {
    "status": "blocked",
    "error_code": "upgrade_required",
    "message": "This is an AIKB 1.x folder. Review and approve the upgrade (Sync, Backup & 1.x) before AIKB changes anything in it.",
}


def _ensure_m1_imports() -> tuple[Any, Any]:
    return AikbM1Service, AikbM1McpAdapter


def _safe_filename(stem: str, ext: str) -> str:
    clean = re.sub(r"[^A-Za-z0-9._-]+", "-", (stem or "export").strip()).strip("-.")
    if not clean:
        clean = "export"
    ts = dt.datetime.now(dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{clean}-{ts}-{uuid.uuid4().hex[:6]}{ext}"


class Aikb2PreviewBackend(RecordOwner, AutoSyncOwner, BackupOwner, FolderOwner, HarnessOwner, OwnWordsOwner, UpgradeOwner, GithubOwner, NotesOwner, FirstStepsOwner, BetterSearchOwner, SettingsOwner, WindowPreferencesOwner, ReportOwner, ExportOwner, UpdateOwner, FeedbackOwner, HandEditOwner, NoteListOwner, NoteMemoriesOwner, GuideOwner, MessagesOwner, AgentMessagesOwner, MeldOwner, HistoryOwner):
    """Single narrow backend exposed to AIKB 2.0 Preview Desktop UI and unified CLI."""

    def __init__(
        self,
        workspace_dir: Path,
        staging_dir: Path,
        state_dir: Path,
        *,
        variant: str = "B",
        scenario_label: str = "custom",
        create: bool = True,
    ) -> None:
        self.workspace_dir = Path(workspace_dir).expanduser().resolve()
        self.staging_dir = Path(staging_dir).expanduser().resolve()
        self.state_dir = Path(state_dir).expanduser().resolve()
        self.exports_dir = self.state_dir / "exports"
        self.prefs_path = self.state_dir / "ui_prefs.json"
        self.variant = "A" if str(variant).upper() == "A" else "B"
        self.scenario_label = scenario_label

        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.exports_dir.mkdir(parents=True, exist_ok=True)

        AikbM1Service, _ = _ensure_m1_imports()
        self.m1 = AikbM1Service(self.workspace_dir, self.staging_dir, create=create)
        self.m2 = _m2
        self.m3 = _m3
        self.m4_support = _m4_support
        self.m4_themes = _m4_themes

    # ---------------- UI Preferences & Onboarding ----------------

    def _load_prefs(self) -> dict[str, Any]:
        default = {
            "theme": "dark",
            "variant": self.variant,
            "guidance_level": None,
            "starting_point": None,
            "scenario_label": self.scenario_label,
            "single_key_shortcuts": True,
                    }
        if not self.prefs_path.is_file():
            return default
        try:
            loaded = json.loads(self.prefs_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return {**default, **loaded}
        except (OSError, json.JSONDecodeError):
            pass
        return default

    def _save_prefs(self, prefs: dict[str, Any]) -> dict[str, Any]:
        self.prefs_path.write_text(json.dumps(prefs, indent=2) + "\n", encoding="utf-8")
        return prefs

    def get_overview(self) -> dict[str, Any]:
        if memory_store.is_format3(self.workspace_dir):
            records = self.record_overview()
            try:
                meta = self.m1._read_meta()
            except (OSError, ValueError):
                meta = {}
            if not isinstance(meta, dict):
                meta = {}
            status = dict(format3=True, from_1x=meta.get("migrated_from_format") == 1 and bool(meta.get("upgrade_base")), last_1x=meta.get("upgrade_base") if isinstance(meta.get("upgrade_base"), str) else "", workspace_id=self.m1.workspace_id,
                          workspace_dir=str(self.workspace_dir), capture_paused=meta.get("capture_paused", False),
                          grants=memory_store.read_grants(self.m1), available_domains=legacy_markdown.available_domains(self.workspace_dir, meta),
                          active_memory_count=records.get("active_count", 0),
                          history_healthy=records["status"] == "ok", records=records,
                          window_preferences=self.window_preferences())
        else:
            status = self.m1.status_summary()
        prefs = self._load_prefs()
        cloud = self.m2.assess_cloud_sync_risk(self.workspace_dir)
        if status.get("format3") and meta.get("format_version") != 3:
            ws_inspect = {"format_version": 3, "warnings": ["Workspace metadata needs repair."]}
        else:
            ws_inspect = self.m2.inspect_workspace(self.workspace_dir, self.state_dir / "m2")
        theme_audit = self.m4_themes.audit_all_themes()
        return {
            "status": "ok",
            "version": VERSION,
            "prefs": prefs,
            "harness_names": {h.id: h.name for h in HARNESSES},
            "themes": self.m4_themes.THEMES,
            "themes_wcag_aa_passed": all(r["passed"] for r in theme_audit.values()),
            "workspace": status,
            "git_setup": platform_dirs.git_setup(),
            "cloud_sync": cloud,
            "migration_inspect": ws_inspect,
            "exports_dir": str(self.exports_dir),
            "mcp_command_template": _mcp_command_template(self.workspace_dir),
        }

    def set_preferences(
        self,
        *,
        theme: str | None = None,
        guidance_level: int | None = None,
        starting_point: str | None = None,
        variant: str | None = None,
        single_key_shortcuts: bool | None = None,
    ) -> dict[str, Any]:
        prefs = self._load_prefs()
        if theme is not None:
            if theme not in self.m4_themes.THEMES:
                return {"status": "error", "display_message": f"Unknown theme: {theme}"}
            prefs["theme"] = theme
        if guidance_level is not None:
            if guidance_level not in (1, 2, 3, 4):
                return {"status": "error", "display_message": "guidance_level must be 1..4"}
            prefs["guidance_level"] = guidance_level
        if starting_point is not None:
            if starting_point not in ("new", "existing-1x", "returning"):
                return {"status": "error", "display_message": "Invalid starting_point"}
            prefs["starting_point"] = starting_point
        if variant is not None:
            prefs["variant"] = "A" if str(variant).upper() == "A" else "B"
        if single_key_shortcuts is not None:
            prefs["single_key_shortcuts"] = bool(single_key_shortcuts)
        self._save_prefs(prefs)
        return {"status": "ok", "prefs": prefs}

    # ---------------- M1: Memories, Screening, Grants, MCP Retrieval ----------------

    def preview_sample(self, domain: str = "personal") -> dict[str, Any]:
        if memory_store.is_format3(self.workspace_dir):
            return self.stage_record_input("Use metric measurements in recipes.", domain)
        return self.m1.preview_sample(domain=domain)

    def preview_typed(
        self,
        value: str,
        domain: str = "personal",
        project: str | None = None,
        predicate: str = "general.preference",
    ) -> dict[str, Any]:
        if memory_store.is_format3(self.workspace_dir):
            return self.stage_record_input(value, domain + ("/" + project if project else ""), False)
        return self.m1.preview_typed(
            value,
            domain=domain,
            project=project or None,
            predicate=predicate or "general.preference",
        )

    def preview_paste(
        self,
        raw_text: str,
        domain: str = "personal",
        project: str | None = None,
        connection: str = "paste-import",
    ) -> dict[str, Any]:
        if memory_store.is_format3(self.workspace_dir):
            return self.stage_record_input(raw_text, domain + ("/" + project if project else ""), True)
        return self.m1.preview_paste(
            raw_text,
            domain=domain,
            project=project or None,
            connection=connection or "paste-import",
        )

    def apply_preview(self, preview_id: str, decisions: dict[str, str]) -> dict[str, Any]:
        if getattr(self.m1, 'legacy_1x', False):
            return _UPGRADE_FIRST
        if memory_store.is_format3(self.workspace_dir) and preview_id in getattr(self, "_record_previews", {}):
            return self.apply_record_input(preview_id, decisions)
        return self.m1.apply_preview(preview_id, decisions)

    def cancel_preview(self, preview_id: str) -> dict[str, Any]:
        if memory_store.is_format3(self.workspace_dir) and preview_id in getattr(self, "_record_previews", {}):
            self._record_previews.pop(preview_id)
            return {"status": "ok"}
        return self.m1.cancel_preview(preview_id)

    def set_assistant_access(
        self,
        assistant_id: str,
        mode: str,
        domains: list[str],
        projects: list[str] | None = None,
    ) -> dict[str, Any]:
        if getattr(self.m1, 'legacy_1x', False):
            return _UPGRADE_FIRST
        return self.m1.set_assistant_access(assistant_id, mode=mode, domains=domains, projects=projects)

    def disconnect_assistant(self, assistant_id: str) -> dict[str, Any]:
        if getattr(self.m1, 'legacy_1x', False):
            return _UPGRADE_FIRST
        return self.m1.disconnect_assistant(assistant_id)

    def set_capture_paused(self, paused: bool) -> dict[str, Any]:
        if getattr(self.m1, 'legacy_1x', False):
            return _UPGRADE_FIRST
        return self.m1.set_capture_paused(bool(paused))

    def assistant_retrieve(
        self,
        assistant_id: str,
        query: str = "",
        domain: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        return self.m1.assistant_retrieve(assistant_id, query, domain=domain or None, project=project or None)

    def mcp_test_call(self, assistant_id: str, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Run a real grant-enforced MCP adapter call for the chosen assistant."""
        _, AikbM1McpAdapter = _ensure_m1_imports()
        try:
            adapter = AikbM1McpAdapter(self.workspace_dir, self.staging_dir, assistant_id)
        except ValueError as exc:
            return {"status": "error", "is_error": True, "text": f"Refused: {exc}"}
        args = arguments or {}
        if tool == "aikb_search":
            text, is_err = adapter.aikb_search(
                query=str(args.get("query", "")),
                domain=str(args.get("domain", "")),
                project=str(args.get("project", "")),
            )
        elif tool == "aikb_remember":
            text, is_err = adapter.aikb_remember(
                summary=str(args.get("summary", "")),
                domain=str(args.get("domain", "personal")),
                project=str(args.get("project", "")),
                predicate=str(args.get("predicate", "assistant.preference")),
            )
        elif tool == "aikb_access_status":
            text, is_err = adapter.aikb_access_status()
        else:
            return {"status": "error", "is_error": True, "text": f"Refused: unknown tool {tool}"}
        return {"status": "denied" if is_err else "ok", "is_error": is_err, "text": text}

    def correct_memory(self, claim_id: str, new_value: str, reason: str = "User corrected via AIKB 2.0 Preview") -> dict[str, Any]:
        if getattr(self.m1, 'legacy_1x', False):
            return _UPGRADE_FIRST
        return self.m1.correct_memory(claim_id, new_value, actor="user", reason=reason)

    def undo_receipt(self, receipt_id: str) -> dict[str, Any]:
        if getattr(self.m1, 'legacy_1x', False):
            return _UPGRADE_FIRST
        return self.m1.undo_receipt(receipt_id)

    def read_canonical_file(self, rel_path: str) -> dict[str, Any]:
        return self.m1.read_canonical_file(rel_path)

    # ---------------- M2: Existing 1.x Inspection, Preview, Apply & Recovery ----------------

    def inspect_migration(self) -> dict[str, Any]:
        return self.m2.inspect_workspace(self.workspace_dir, self.state_dir / "m2")

    def preview_migration(self) -> dict[str, Any]:
        return self.m2.preview_migration(self.workspace_dir, self.state_dir / "m2")

    def apply_migration(self, preview_id: str) -> dict[str, Any]:
        res = self.m2.apply_migration(self.workspace_dir, self.state_dir / "m2", preview_id)
        if res.get("status") in ("ok", "conflict"):
            self.m1 = AikbM1Service(self.workspace_dir, self.staging_dir)
        return res

    def restore_migration_recovery(self) -> dict[str, Any]:
        res, busy = self._run_worker(lambda: self.m2.restore_from_recovery(self.workspace_dir, self.state_dir / "m2"))
        if busy is not None:
            return busy
        if res.get("status") == "ok":
            self.m1 = AikbM1Service(self.workspace_dir, self.staging_dir)
        return res

    # ---------------- M3: Portable Backup/Restore & Remote Validation ----------------

    def export_portable_backup(self, label: str = "aikb-backup") -> dict[str, Any]:
        out_path = self.exports_dir / _safe_filename(label, ".tar.gz")
        return self.m3.export_portable_backup(self.workspace_dir, out_path)

    def restore_portable_backup_to_sandbox(self, archive_name: str) -> dict[str, Any]:
        # Restrict archive_name strictly to files inside self.exports_dir (no path traversal)
        if "/" in archive_name or "\\" in archive_name or ".." in archive_name:
            return {"status": "error", "display_message": "Invalid archive filename."}
        archive_path = (self.exports_dir / archive_name).resolve()
        if archive_path.parent != self.exports_dir or not archive_path.is_file():
            return {"status": "error", "display_message": "Backup archive not found in exports folder."}
        sandbox_root = self.state_dir / "restored-verify" / uuid.uuid4().hex[:8]
        dest_ws = sandbox_root / "workspace"
        dest_st = sandbox_root / "staging"
        res, busy = self._run_worker(lambda: self.m3.restore_portable_backup(archive_path, dest_ws, dest_st))
        return busy if busy is not None else res

    def verify_remote_url(self, provider: str, url: str) -> dict[str, Any]:
        return self.m3.verify_provider_adapter(provider, url)

    def evaluate_git_push_safety(self, remote_name: str = "origin") -> dict[str, Any]:
        return sync_frontend.check_safety(self.workspace_dir, remote_name)

    def sync_committed(self, remote_name: str = "origin", push: bool = False, legacy_clients_ready: bool = False, keep_both: bool = False) -> dict[str, Any]:
        if self.m1.legacy_1x:
            return _UPGRADE_FIRST
        return sync_frontend.sync(self.workspace_dir, remote_name, push=push is True, legacy_clients_ready=legacy_clients_ready is True, keep_both=keep_both is True)

    # ---------------- M4: Redacted Support Bundle ----------------

    def preview_support_bundle(self) -> dict[str, Any]:
        return self.m4_support.preview_support_bundle(self.workspace_dir)

    def export_support_bundle(self) -> dict[str, Any]:
        out_path = self.exports_dir / _safe_filename("aikb-support-bundle", ".tar.gz")
        res = self.m4_support.export_support_bundle(self.workspace_dir, out_path)
        if res.get("status") == "ok":
            res["verified"] = self.m4_support.verify_support_bundle(out_path)
        return res


def _mcp_command_template(workspace_dir: Path) -> str:
    """Copy-paste setup for the three assistants testers use. One assistant id per tool."""
    import json as _json
    import shlex
    from aikb_app.platform_dirs import mcp_command

    def cmd(a):
        return mcp_command(a)

    from aikb_app.platform_dirs import mac_translocated, load_config
    head = (["Move AIKB to your Applications folder first, then reopen it.",
             "(It's running from a temporary copy macOS made; the commands below assume /Applications/AIKB.app.)", ""]
            if mac_translocated() else [])
    cc = cmd("claude-code")
    cx = cmd("codex")
    ag = cmd("antigravity")
    wsl = load_config().get("wsl_setup", {})
    if wsl.get("workspace") == str(workspace_dir.resolve()):
        if wsl.get("mode") == "single":
            head += ["WSL: keep the original folder as your rollback copy. Stop its old AIKB hooks before resuming assistants.",
                     "In WSL, run wslpath -u " + shlex.quote(cc[0]) + " to obtain the Windows connector path.",
                     "Use that Linux-style .exe path in the assistant MCP settings below, and verify with --version first.",
                     "The connector uses the Windows workspace. Grant each assistant access in AIKB. WSL interop requires native trial verification.", ""]
        else:
            head += ["WSL: install AIKB 2.0 in WSL and use its separate local workspace.",
                     "Upgrade both workspaces, retire the 1.x hooks, and then configure the same private Git remote.", ""]
    return "\n".join(head + [
        "Claude Code (run in a terminal):",
        "  claude mcp add --scope user aikb -- " + " ".join(shlex.quote(x) for x in cc),
        "",
        "Codex (add to ~/.codex/config.toml):",
        "  [mcp_servers.aikb]",
        "  command = " + _json.dumps(cx[0]),
        "  args = " + _json.dumps(cx[1:]),
        "",
        "Antigravity (run in a terminal):",
        "  agy mcp add aikb -- " + " ".join(shlex.quote(x) for x in ag),
        "",
        "Then give that assistant access above. Until you do, AIKB tells it it has no access.",
    ])
