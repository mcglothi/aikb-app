"""Shared Milestone 1 Python service for AIKB 2.0 (Desktop UI, CLI, and assistants).

Design invariants enforced:
1. One Python service drives Desktop UI, standalone CLI, and assistant adapters.
   Closing Desktop never disables CLI or authorized assistant retrieval.
2. Strict staging boundary: pending proposals and raw pasted text live ONLY in
   `staging_dir` outside `workspace_dir` — never in canonical Markdown, Git,
   search indexes, or logs.
3. Fail-closed local screening: secret canaries and injected directives are
   blocked before persistence, receipts, or search.
4. Portable Markdown history (`_history/imports/decisions/<id>.md`, format
   `aikb.history/1`): copying ONLY `workspace_dir` without any database or
   staging directory reconstructs accepted claims, suppressed rejections,
   user corrections, and undo history.
5. Explicit per-assistant scoped grants (default DENY ALL; read-only vs
   read-write; personal vs work domains; never exposes `_history/` or pending).
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Any

from aikb_app import agent_messages, device_grants, inbox, legacy_markdown, meld, memory_store, platform_dirs, semantic
from aikb_app.m1.identity import claim_key, item_key, revision_key, slot_key, statement_key
from aikb_app.m1.screening import (
    ALLOWED_DOMAINS,
    parse_pasted_input,
    screen_text,
    validate_record_shape,
)

SUPPORTED_ASSISTANTS = ("claude-code", "codex", "antigravity")
ALLOWED_MODES = ("none", "read-only", "read-write")


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file_or_empty(path: Path) -> str:
    if not path.is_file():
        return "MISSING"
    return _sha256_bytes(path.read_bytes())


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    with tmp.open("x", encoding="utf-8") as fh:
        fh.write(text)
        fh.flush()
        os.fsync(fh.fileno())
    memory_store._replace(tmp, path)


def _target_relpath(domain: str, project: str | None) -> str:
    if project:
        return f"{domain}/projects/{project}.md"
    return f"{domain}/memories.md"


def _parse_receipt_frontmatter(text: str) -> dict[str, Any] | None:
    """Parse minimal aikb.history/1 YAML-subset front matter (stdlib only, no PyYAML needed)."""
    if not text.startswith("---\n"):
        return None
    end_idx = text.find("\n---\n", 4)
    if end_idx == -1:
        return None
    raw_fm = text[4:end_idx]
    # Support compact JSON embedded or structured YAML-subset lines written by _render_receipt
    meta: dict[str, Any] = {"decisions": [], "parents": []}
    current_dec: dict[str, Any] | None = None
    in_decisions = False
    for line in raw_fm.splitlines():
        if not line.strip():
            continue
        if line.startswith("decisions:"):
            in_decisions = True
            if line.strip() == "decisions: []":
                in_decisions = False
            continue
        if in_decisions and line.startswith("  - "):
            if current_dec is not None:
                meta["decisions"].append(current_dec)
            current_dec = {}
            k, colon, v = line[4:].partition(":")
            if not colon:
                return None  # damaged: the caller reports the file
            current_dec[k.strip()] = _unquote_scalar(v.strip())
            continue
        if in_decisions and line.startswith("    ") and current_dec is not None:
            k, colon, v = line[4:].partition(":")
            if not colon:
                return None  # damaged: the caller reports the file
            current_dec[k.strip()] = _unquote_scalar(v.strip())
            continue
        in_decisions = False
        if current_dec is not None:
            meta["decisions"].append(current_dec)
            current_dec = None
        if ":" in line:
            k, v = line.split(":", 1)
            k = k.strip()
            v = v.strip()
            if k == "parents":
                if v == "[]":
                    meta["parents"] = []
                elif v.startswith("[") and v.endswith("]"):
                    inner = v[1:-1].strip()
                    meta["parents"] = [_unquote_scalar(p.strip()) for p in inner.split(",") if p.strip()]
                else:
                    meta["parents"] = []
            else:
                meta[k] = _unquote_scalar(v)
    if current_dec is not None:
        meta["decisions"].append(current_dec)
    return meta


def _quote_scalar(val: Any) -> str:
    if val is None:
        return "null"
    if isinstance(val, bool):
        return "true" if val else "false"
    s = str(val)
    if re.fullmatch(r"[A-Za-z0-9._:/-]+", s) and s not in ("null", "true", "false"):
        return s
    return json.dumps(s, ensure_ascii=False)


def _unquote_scalar(raw: str) -> Any:
    if raw == "null":
        return None
    if raw == "true":
        return True
    if raw == "false":
        return False
    if raw.startswith('"') and raw.endswith('"'):
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return raw[1:-1]
    return raw


class AikbM1Service:
    """Shared Milestone 1 service backing Desktop UI, CLI, and assistant access."""

    def __init__(
        self,
        workspace_dir: Path,
        staging_dir: Path,
        *,
        workspace_id: str | None = None,
        create: bool = True,
    ) -> None:
        self.workspace_dir = Path(workspace_dir).expanduser().resolve()
        self.staging_dir = Path(staging_dir).expanduser().resolve()

        # Hard invariant: local staging MUST remain outside canonical workspace
        if (
            self.staging_dir == self.workspace_dir
            or self.workspace_dir in self.staging_dir.parents
            or self.staging_dir in self.workspace_dir.parents
        ):
            raise ValueError("staging_dir must be strictly outside workspace_dir")

        if create:
            self.workspace_dir.mkdir(parents=True, exist_ok=True)
        platform_dirs.require_workspace(self.workspace_dir)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        (self.staging_dir / "pending").mkdir(parents=True, exist_ok=True)

        self.history_dir = self.workspace_dir / "_history" / "imports" / "decisions"
        self.meta_dir = self.workspace_dir / ".aikb"
        self.workspace_meta_path = self.meta_dir / "workspace.json"
        self.grants_path = self.meta_dir / "grants.json"
        self.records_workspace = memory_store.is_format3(self.workspace_dir)
        if self.records_workspace:
            # Keep damaged format 3 workspaces on the record recall path.
            existing = {"format_version": 3}
        else:
            existing = json.loads(self.workspace_meta_path.read_text(encoding="utf-8")) if self.workspace_meta_path.is_file() else {}
        self.legacy_1x = legacy_markdown.requires_upgrade(self.workspace_dir, existing)
        if self.legacy_1x:
            self.workspace_id = "legacy-1x"
            return
        self.meta_dir.mkdir(exist_ok=True)
        self.workspace_id = self._ensure_workspace_meta(workspace_id)
        inbox.grant_lock(type(self)._ensure_grants)(self)

    def _ensure_workspace_meta(self, requested_id: str | None) -> str:
        if self.records_workspace:
            try:
                return str(self._read_meta().get("workspace_id") or "format-3")
            except (OSError, ValueError, AttributeError):
                return "format-3"
        if self.workspace_meta_path.is_file():
            data = json.loads(self.workspace_meta_path.read_text(encoding="utf-8"))
            if data.get("format_version") == 3:
                return str(data.get("workspace_id") or "format-3")
            if isinstance(data.get("workspace_id"), str):
                return data["workspace_id"]
        ws_id = requested_id or f"ws-{uuid.uuid4().hex[:10]}"
        _atomic_write_text(
            self.workspace_meta_path,
            json.dumps(
                {
                    "format": "aikb.workspace/2",
                    "format_version": 2,
                    "workspace_id": ws_id,
                    "created_at": _utc_now(),
                    "capture_paused": False,
                },
                indent=2,
            )
            + "\n",
        )
        return ws_id

    def _ensure_grants(self) -> None:
        self.grant_problem = device_grants.ensure_local_exclusion(self.workspace_dir)
        if self.grant_problem:
            return
        if not self.grants_path.is_file():
            # Default DENY ALL — no assistant preselected
            initial = {
                "format": "aikb.grants/1",
                "assistants": {
                    a: {"mode": "none", "domains": [], "projects": None, "paused": False}
                    for a in SUPPORTED_ASSISTANTS
                },
            }
            _atomic_write_text(self.grants_path, json.dumps(initial, indent=2) + "\n")

    def _read_meta(self) -> dict[str, Any]:
        if self.legacy_1x and not self.workspace_meta_path.is_file():
            return {}
        return json.loads(self.workspace_meta_path.read_text(encoding="utf-8"))

    def _load_grants(self) -> dict[str, Any]:
        if not self.legacy_1x and (self.workspace_dir / ".git").exists():
            self.grant_problem = device_grants.git_problem(self.workspace_dir) or self.grant_problem
        if self.legacy_1x or getattr(self, "grant_problem", None) or not self.grants_path.is_file():
            return {"format": "aikb.grants/1", "assistants": {
                a: {"mode": "none", "domains": [], "projects": None, "paused": False} for a in SUPPORTED_ASSISTANTS}}
        return json.loads(self.grants_path.read_text(encoding="utf-8"))

    def _save_grants(self, data: dict[str, Any]) -> None:
        _atomic_write_text(self.grants_path, json.dumps(data, indent=2) + "\n")
        legacy_markdown.forget_unreadable(self)
        semantic.forget_unreadable(self)

    # ---------------- Assistant Access Controls ----------------

    def available_domains(self) -> list[str]:
        return legacy_markdown.available_domains(self.workspace_dir, self._read_meta())

    def get_grants(self) -> dict[str, Any]:
        return self._load_grants()

    @inbox.grant_lock
    def set_assistant_access(
        self,
        assistant_id: str,
        *,
        mode: str,
        domains: list[str],
        projects: list[str] | None = None,
        paused: bool = False,
    ) -> dict[str, Any]:
        if mode not in ALLOWED_MODES:
            raise ValueError(f"Unsupported mode: {mode}")
        if self.legacy_1x:
            return {"status": "error", "reason": "Approve the workspace upgrade before granting access."}
        self._ensure_grants()
        if self.grant_problem:
            return {"status": "error", "reason": self.grant_problem}
        unknown = set(domains) - set(self.available_domains())
        if mode != "none" and unknown:
            return {"status": "error", "reason": "Unknown workspace scope: " + ", ".join(sorted(unknown))}
        clean_domains = sorted(set(domains))
        if mode == "none":
            clean_domains = []
        grants = self._load_grants()
        before = grants["assistants"].get(assistant_id)
        mailbox = before.get("mailbox") if mode != "none" and isinstance(before, dict) else None
        grants["assistants"][assistant_id] = {
            **({"mailbox": mailbox} if mailbox else {}),
            **({"mind_meld": before["mind_meld"]} if isinstance(before, dict) and "mind_meld" in before else {}),
            **({"auto_save": before["auto_save"]} if mode == "read-write" and isinstance(before, dict) and "auto_save" in before else {}),
            **({"live": before["live"]} if mode != "none" and isinstance(before, dict) and "live" in before else {}),
            "mode": mode,
            "domains": clean_domains,
            "projects": sorted(set(projects)) if projects is not None else None,
            "paused": bool(paused),
            "updated_at": _utc_now(),
        }
        self._save_grants(grants)
        return {"status": "ok", "assistant": assistant_id, "grant": grants["assistants"][assistant_id]}

    @inbox.grant_lock
    def set_assistant_mailbox(self, assistant_id: str, mailbox: str = "") -> dict[str, Any]:
        with agent_messages.im._locked(self.workspace_dir):
            return agent_messages.set_mailbox(self, assistant_id, mailbox)

    @inbox.grant_lock
    def set_assistant_meld(self, assistant_id: str, enabled: bool) -> dict[str, Any]:
        return meld.set_assistant_meld(self, assistant_id, enabled)

    @inbox.grant_lock
    def set_assistant_live(self, assistant_id: str, enabled: bool) -> dict[str, Any]:
        return meld.set_assistant_meld(self, assistant_id, enabled, field="live")

    @inbox.grant_lock
    def set_assistant_auto_save(self, assistant_id: str, enabled: bool) -> dict[str, Any]:
        return inbox.set_assistant_auto_save(self, assistant_id, enabled)

    def disconnect_assistant(self, assistant_id: str) -> dict[str, Any]:
        """Revoke future access without deleting canonical Markdown memories."""
        res = self.set_assistant_access(assistant_id, mode="none", domains=[], projects=None, paused=False)
        res["disclosure"] = (
            "Future retrieval and writes by this assistant are revoked immediately. "
            "Existing approved Markdown files remain intact on disk; revoking access cannot retract text already sent in prior sessions."
        )
        return res

    @inbox.grant_lock
    def set_capture_paused(self, paused: bool) -> dict[str, Any]:
        meta = self._read_meta()
        meta["capture_paused"] = bool(paused)
        meta["updated_at"] = _utc_now()
        _atomic_write_text(self.workspace_meta_path, json.dumps(meta, indent=2) + "\n")
        return {"status": "ok", "capture_paused": bool(paused)}

    def _permitted_readers_for(self, domain: str, project: str | None) -> list[dict[str, str]]:
        grants = self._load_grants().get("assistants", {})
        readers: list[dict[str, str]] = []
        for aid, g in sorted(grants.items()):
            if g.get("mode") in ("read-only", "read-write") and not g.get("paused"):
                if domain in g.get("domains", []):
                    projs = g.get("projects")
                    if projs is None or (project is not None and project in projs):
                        readers.append({"assistant": aid, "mode": g["mode"]})
        return readers

    # ---------------- Portable History Replay (Zero DB Required) ----------------

    def _parse_canonical_memories(self, *, searching: bool = False) -> dict[str, dict[str, Any]]:
        """Read active memory entries directly from canonical Markdown files.

        Excludes `_history/` and `.aikb/` strictly.
        """
        entries: dict[str, dict[str, Any]] = {}
        entry_re = re.compile(
            r"^- \*\*(?P<predicate>[^*]+)\*\*: (?P<value>.+?) "
            r"<!-- aikb:claim=(?P<claim>[a-f0-9]{64}) slot=(?P<slot>[a-f0-9]{64}) "
            r"kind=(?P<kind>[a-z]+) subject=(?P<subject>[a-z0-9._-]+) "
            r"corrected=(?P<corrected>true|false) -->$"
        )
        for domain in sorted(ALLOWED_DOMAINS):
            dom_dir = self.workspace_dir / domain
            if not dom_dir.is_dir():
                continue
            for md_file, text in legacy_markdown.memory_texts(self.workspace_dir, domain, searching=searching):
                rel = md_file.relative_to(self.workspace_dir).as_posix()
                project = md_file.stem if md_file.parent.name == "projects" else None
                section = "Memories"
                for line in text.splitlines():
                    if line.startswith("## "):
                        section = line[3:].strip()
                        continue
                    m = entry_re.match(line.strip())
                    if m:
                        cid = m.group("claim")
                        entries[cid] = {
                            "claim_id": cid,
                            "slot_key": m.group("slot"),
                            "kind": m.group("kind"),
                            "subject": m.group("subject"),
                            "predicate": m.group("predicate").strip(),
                            "value": m.group("value").strip(),
                            "domain": domain,
                            "project": project,
                            "target_file": rel,
                            "section": section,
                            "user_corrected": m.group("corrected") == "true",
                        }
        return entries

    def replay_history(self, *, searching: bool = False) -> dict[str, Any]:
        """Reconstruct accepted claims, evidence edges, rejections, corrections, and undos
        purely from portable `_history/imports/decisions/*.md` receipts + canonical Markdown.

        Per import-design-v1/history.md, malformed receipt files are NEVER silently skipped:
        they are surfaced in `malformed_receipts` with repair diagnostics so imports pause
        fail-closed until repaired.
        """
        valid_actions = {"accepted", "corroborated", "rejected", "corrected", "undone"}
        receipts: list[dict[str, Any]] = []
        malformed_receipts: list[dict[str, str]] = []
        if self.history_dir.is_dir():
            for fp in sorted(self.history_dir.glob("*.md")):
                rel_fp = fp.relative_to(self.workspace_dir).as_posix()
                try:
                    raw = fp.read_text(encoding="utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    malformed_receipts.append({"file": rel_fp, "reason": f"unreadable_utf8: {exc}"})
                    continue
                meta = _parse_receipt_frontmatter(raw)
                if not meta:
                    malformed_receipts.append({"file": rel_fp, "reason": "missing_or_unterminated_frontmatter"})
                    continue
                if meta.get("format") != "aikb.history/1":
                    malformed_receipts.append({"file": rel_fp, "reason": f"invalid_format: {meta.get('format')!r}"})
                    continue
                if not meta.get("id") or not meta.get("recorded_at"):
                    malformed_receipts.append({"file": rel_fp, "reason": "missing_required_id_or_recorded_at"})
                    continue
                decs = meta.get("decisions")
                if not isinstance(decs, list) or any(
                    not isinstance(d, dict) or d.get("action") not in valid_actions for d in decs
                ):
                    malformed_receipts.append({"file": rel_fp, "reason": "invalid_or_corrupt_decisions_list"})
                    continue
                meta["_file"] = rel_fp
                receipts.append(meta)

        # Sort chronologically by recorded_at then id for deterministic replay
        receipts.sort(key=lambda r: (str(r.get("recorded_at", "")), str(r.get("id", ""))))

        # First pass: identify undone receipt IDs so undone rejections un-suppress cleanly
        undone_receipts: set[str] = set()
        for r in receipts:
            for dec in r.get("decisions", []):
                if dec.get("action") == "undone" and dec.get("undone_receipt"):
                    undone_receipts.add(str(dec["undone_receipt"]))

        accepted_revisions: set[str] = set()
        rejected_revisions: set[str] = set()
        rejected_claims: set[str] = set()
        rejected_statements: set[str] = set()
        evidence_by_claim: dict[str, list[dict[str, Any]]] = {}
        latest_receipt_by_slot: dict[str, str] = {}
        user_corrected_slots: set[str] = set()
        known_items_by_scope: dict[tuple[str, str | None], set[str]] = {}

        for r in receipts:
            rid = str(r.get("id", ""))
            conn = str(r.get("connection", ""))
            is_undone = rid in undone_receipts
            for dec in r.get("decisions", []):
                act = dec.get("action")
                rev = dec.get("revision")
                ck = dec.get("claim")
                stmt_k = dec.get("statement")
                sk = dec.get("slot")
                if act in ("accepted", "corroborated"):
                    if rev:
                        accepted_revisions.add(str(rev))
                    if not is_undone:
                        if ck:
                            rejected_claims.discard(str(ck))
                        if stmt_k:
                            rejected_statements.discard(str(stmt_k))
                    if ck:
                        evidence_by_claim.setdefault(str(ck), []).append(
                            {
                                "receipt_id": rid,
                                "connection": conn,
                                "item": dec.get("item"),
                                "revision": rev,
                                "evidence": dec.get("evidence"),
                                "echo": bool(dec.get("echo", False)),
                            }
                        )
                    if sk:
                        latest_receipt_by_slot[str(sk)] = rid
                    if dec.get("domain") and dec.get("source_item"):
                        known_items_by_scope.setdefault(
                            (str(dec["domain"]), dec.get("project")), set()
                        ).add(str(dec["source_item"]))
                elif act == "rejected":
                    if not is_undone:
                        if rev:
                            rejected_revisions.add(str(rev))
                        if ck:
                            rejected_claims.add(str(ck))
                        if stmt_k:
                            rejected_statements.add(str(stmt_k))
                elif act == "corrected":
                    if not is_undone:
                        if ck:
                            rejected_claims.discard(str(ck))
                        if stmt_k:
                            rejected_statements.discard(str(stmt_k))
                    if sk:
                        latest_receipt_by_slot[str(sk)] = rid
                        user_corrected_slots.add(str(sk))
                    if ck:
                        evidence_by_claim.setdefault(str(ck), []).append(
                            {
                                "receipt_id": rid,
                                "connection": conn or "user-correction",
                                "item": dec.get("item"),
                                "revision": rev,
                                "evidence": dec.get("evidence"),
                                "echo": False,
                            }
                        )
                elif act == "undone":
                    target_r = dec.get("undone_receipt")
                    if target_r:
                        undone_receipts.add(str(target_r))
                        # Detach only evidence belonging to the undone receipt
                        for claim_id, edges in list(evidence_by_claim.items()):
                            evidence_by_claim[claim_id] = [
                                e for e in edges if e.get("receipt_id") != str(target_r)
                            ]

        canonical = self._parse_canonical_memories(searching=searching)
        active_by_slot: dict[str, dict[str, Any]] = {}
        for cid, entry in canonical.items():
            entry["sources"] = sorted(
                {e["connection"] for e in evidence_by_claim.get(cid, []) if e.get("connection")}
            )
            entry["independent_evidence_count"] = sum(
                1 for e in evidence_by_claim.get(cid, []) if not e.get("echo")
            )
            entry["evidence_edges"] = evidence_by_claim.get(cid, [])
            active_by_slot[entry["slot_key"]] = entry

        return {
            "workspace_id": self.workspace_id,
            "receipts": receipts,
            "malformed_receipts": malformed_receipts,
            "history_healthy": len(malformed_receipts) == 0,
            "accepted_revisions": accepted_revisions,
            "rejected_revisions": rejected_revisions,
            "rejected_claims": rejected_claims,
            "rejected_statements": rejected_statements,
            "undone_receipts": undone_receipts,
            "active_claims": canonical,
            "active_by_slot": active_by_slot,
            "latest_receipt_by_slot": latest_receipt_by_slot,
            "user_corrected_slots": user_corrected_slots,
            "known_items_by_scope": known_items_by_scope,
        }

    # ---------------- Preview / Local Screening / Scoped Approval ----------------

    def preview_sample(self, *, domain: str = "personal", connection: str = "sample-onboarding") -> dict[str, Any]:
        """Sample newcomer flow from product-plan.md ('Use metric measurements in recipes.')."""
        rec = {
            "format": "aikb.memory/1",
            "source": {
                "adapter": "aikb-sample",
                "version": "1.0",
                "item": "sample-metric-recipes",
                "part": "pref-1",
                "origin": None,
            },
            "scope": {"domain": domain, "project": None},
            "claim": {
                "kind": "preference",
                "subject": "self",
                "predicate": "cooking.units",
                "value": "Use metric measurements in recipes.",
                "valid_from": None,
                "valid_to": None,
            },
            "evidence": {
                "speaker": "user",
                "basis": "explicit",
                "observed_at": None,
                "locator": "Onboarding sample / preference 1",
                "rationale": "Built-in newcomer sample preference to verify saving, access, and correction.",
            },
            "sensitivity": "standard",
        }
        return self.preview_records([rec], connection=connection, input_mode="sample")

    def preview_typed(
        self,
        value: str,
        *,
        domain: str = "personal",
        project: str | None = None,
        predicate: str = "general.preference",
        kind: str = "preference",
        connection: str = "typed-user",
    ) -> dict[str, Any]:
        """Direct typed preference through the same screening & approval contract."""
        clean_val = value.strip()
        if not clean_val:
            return {"status": "error", "error_code": "empty_value", "display_message": "Preference text cannot be empty."}
        rec = {
            "format": "aikb.memory/1",
            "source": {
                "adapter": "user-typed",
                "version": "1.0",
                "item": f"typed-{_sha256_bytes(clean_val.encode('utf-8'))[:12]}",
                "part": "pref-1",
                "origin": None,
            },
            "scope": {"domain": domain, "project": project},
            "claim": {
                "kind": kind,
                "subject": "project" if project else "self",
                "predicate": predicate,
                "value": clean_val,
                "valid_from": None,
                "valid_to": None,
            },
            "evidence": {
                "speaker": "user",
                "basis": "explicit",
                "observed_at": None,
                "locator": "Typed directly in AIKB",
                "rationale": "User typed this preference directly.",
            },
            "sensitivity": "standard",
        }
        return self.preview_records([rec], connection=connection, input_mode="typed")

    def preview_paste(
        self,
        raw_text: str,
        *,
        domain: str = "personal",
        project: str | None = None,
        connection: str = "paste-import",
        source_adapter: str = "paste-import",
        speaker: str = "user",
    ) -> dict[str, Any]:
        """Paste flow supporting both plain/Markdown assistant exports and aikb.memory/1 JSONL."""
        records, wire_errors = parse_pasted_input(
            raw_text,
            domain=domain,
            project=project,
            source_adapter=source_adapter,
            speaker=speaker,
        )
        if wire_errors:
            return {
                "status": "invalid",
                "errors": [{"line": e.line, "code": e.code} for e in wire_errors],
                "display_message": f"Input failed validation ({wire_errors[0].code} at line {wire_errors[0].line}). Nothing was saved.",
            }
        return self.preview_records(records, connection=connection, input_mode="paste")

    def preview_records(
        self,
        records: list[dict[str, Any]],
        *,
        connection: str,
        input_mode: str = "records",
    ) -> dict[str, Any]:
        """Screen, compute deterministic identities, reconcile against portable history,
        and stage a private preview bound to current target file digests.
        """
        if not records:
            return {"status": "invalid", "display_message": "No records supplied."}

        state = self.replay_history()
        if not state["history_healthy"]:
            broken = ", ".join(f"{m['file']} ({m['reason']})" for m in state["malformed_receipts"])
            return {
                "status": "blocked",
                "error_code": "malformed_history_receipt",
                "malformed_receipts": state["malformed_receipts"],
                "display_message": (
                    f"Imports are paused because portable history receipt(s) are malformed: {broken}. "
                    "Repair or restore the broken receipt file before running new imports."
                ),
            }
        items: list[dict[str, Any]] = []
        base_digests: dict[str, str] = {}
        counts = {
            "total": 0,
            "new": 0,
            "corroborates": 0,
            "echo_no_boost": 0,
            "conflict": 0,
            "unchanged": 0,
            "suppressed": 0,
            "blocked": 0,
            "warn": 0,
        }

        for idx, rec in enumerate(records, start=1):
            shape_err = validate_record_shape(rec)
            if shape_err is not None:
                return {
                    "status": "invalid",
                    "errors": [{"line": idx, "code": shape_err}],
                    "display_message": f"Record {idx} failed schema check ({shape_err}). Temporary material discarded.",
                }

            src = rec["source"]
            scope = rec["scope"]
            claim = rec["claim"]
            ev = rec["evidence"]

            # Local screening on value, rationale, and locator (zero raw secrets persisted!)
            val_verdict = screen_text(claim["value"])
            rat_verdict = screen_text(ev["rationale"])
            loc_verdict = screen_text(ev["locator"])

            all_secrets = list(dict.fromkeys([*val_verdict.secrets_found, *rat_verdict.secrets_found, *loc_verdict.secrets_found]))
            all_injections = list(dict.fromkeys([*val_verdict.injections_found, *rat_verdict.injections_found, *loc_verdict.injections_found]))
            all_hints = list(dict.fromkeys([*val_verdict.hints_found, *rat_verdict.hints_found]))
            reasons = list(dict.fromkeys([*val_verdict.reasons, *rat_verdict.reasons, *loc_verdict.reasons]))

            if all_secrets or all_injections:
                screen_status = "blocked"
            elif all_hints:
                screen_status = "warn"
            else:
                screen_status = "clean"

            ik = item_key(self.workspace_id, connection, src["item"], src["part"])
            sk = slot_key(self.workspace_id, scope["domain"], scope["project"], claim["subject"], claim["predicate"])
            ck = claim_key(sk, claim["kind"], claim["value"], claim["valid_from"], claim["valid_to"])
            stmt_k = statement_key(
                self.workspace_id,
                scope["domain"],
                scope["project"],
                claim["kind"],
                claim["value"],
                claim["valid_from"],
                claim["valid_to"],
            )
            rk = revision_key(
                ik,
                ck,
                ev["speaker"],
                ev["basis"],
                ev["observed_at"],
                ev["locator"],
                ev["rationale"],
                src["origin"],
                rec["sensitivity"],
            )

            target_rel = _target_relpath(scope["domain"], scope["project"])
            if legacy_markdown.is_migrated(self._read_meta()):
                existing = state["active_by_slot"].get(sk)
                if existing:
                    target_rel = existing["target_file"]
                else:
                    target_rel = legacy_markdown.managed_target(scope["domain"], scope["project"])
            target_abs = self.workspace_dir / target_rel
            problem = self._managed_target_problem(target_rel, state["active_claims"])
            if problem:
                return problem
            base_digests[target_rel] = _sha256_file_or_empty(target_abs)

            # Reconcile against replayed portable history
            reconcile_status = "new"
            conflict_existing: dict[str, Any] | None = None
            is_echo = False

            if screen_status == "blocked":
                reconcile_status = "blocked"
                counts["blocked"] += 1
            elif rk in state["accepted_revisions"]:
                reconcile_status = "unchanged"
                counts["unchanged"] += 1
            elif (
                rk in state["rejected_revisions"]
                or ck in state["rejected_claims"]
                or stmt_k in state["rejected_statements"]
            ):
                reconcile_status = "suppressed"
                counts["suppressed"] += 1
            else:
                existing_slot = state["active_by_slot"].get(sk)
                if existing_slot is not None:
                    if existing_slot["claim_id"] == ck:
                        # Exact claim match: check whether reported origin is an echo of known evidence
                        known_scope_items = state["known_items_by_scope"].get(
                            (scope["domain"], scope["project"]), set()
                        )
                        if src["origin"] is not None and src["origin"] in known_scope_items:
                            reconcile_status = "echo_no_boost"
                            is_echo = True
                            counts["echo_no_boost"] += 1
                        else:
                            reconcile_status = "corroborates"
                            counts["corroborates"] += 1
                    else:
                        reconcile_status = "conflict"
                        conflict_existing = {
                            "claim_id": existing_slot["claim_id"],
                            "value": existing_slot["value"],
                            "user_corrected": existing_slot["user_corrected"] or (sk in state["user_corrected_slots"]),
                            "sources": existing_slot.get("sources", []),
                        }
                        counts["conflict"] += 1
                else:
                    counts["new"] += 1

            if screen_status == "warn":
                counts["warn"] += 1
            counts["total"] += 1

            # Never persist raw blocked secret bytes even into local staging
            safe_value = val_verdict.sanitized_preview if screen_status == "blocked" else claim["value"]
            safe_rationale = rat_verdict.sanitized_preview if screen_status == "blocked" else ev["rationale"]
            safe_locator = loc_verdict.sanitized_preview if screen_status == "blocked" else ev["locator"]

            items.append(
                {
                    "index": idx,
                    "item_key": ik,
                    "slot_key": sk,
                    "claim_key": ck,
                    "statement_key": stmt_k,
                    "revision_key": rk,
                    "connection": connection,
                    "source_adapter": src["adapter"],
                    "source_item": src["item"],
                    "source_part": src["part"],
                    "source_origin": src["origin"],
                    "domain": scope["domain"],
                    "project": scope["project"],
                    "target_file": target_rel,
                    "section": claim["kind"].capitalize() + "s",
                    "kind": claim["kind"],
                    "subject": claim["subject"],
                    "predicate": claim["predicate"],
                    "value": safe_value,
                    "valid_from": claim["valid_from"],
                    "valid_to": claim["valid_to"],
                    "speaker": ev["speaker"],
                    "basis": ev["basis"],
                    "locator": safe_locator,
                    "rationale": safe_rationale,
                    "sensitivity": rec["sensitivity"],
                    "screening": {
                        "status": screen_status,
                        "secrets": all_secrets,
                        "injections": all_injections,
                        "hints": all_hints,
                        "reasons": reasons,
                    },
                    "reconcile_status": reconcile_status,
                    "is_echo": is_echo,
                    "conflict_existing": conflict_existing,
                    "permitted_readers": self._permitted_readers_for(scope["domain"], scope["project"]),
                    "approvable": screen_status != "blocked" and reconcile_status not in ("unchanged", "suppressed"),
                }
            )

        policy_digest = _sha256_file_or_empty(self.grants_path)
        bind_payload = {
            "workspace_id": self.workspace_id,
            "connection": connection,
            "base_digests": base_digests,
            "policy_digest": policy_digest,
            "revisions": [it["revision_key"] for it in items],
        }
        preview_id = "prev-" + _sha256_bytes(json.dumps(bind_payload, sort_keys=True).encode("utf-8"))[:16]

        staged = {
            "preview_id": preview_id,
            "created_at": _utc_now(),
            "input_mode": input_mode,
            "connection": connection,
            "workspace_id": self.workspace_id,
            "base_digests": base_digests,
            "policy_digest": policy_digest,
            "counts": counts,
            "items": items,
        }
        _atomic_write_text(self.staging_dir / "pending" / f"{preview_id}.json", json.dumps(staged, indent=2) + "\n")
        return {"status": "ok", **staged}

    def _staged_preview_path(self, preview_id: str) -> Path | None:
        if not isinstance(preview_id, str) or not re.fullmatch(r"prev-[0-9a-f]{16}", preview_id):
            return None
        return self.staging_dir / "pending" / f"{preview_id}.json"

    def cancel_preview(self, preview_id: str) -> dict[str, Any]:
        """Discard local pending staging material immediately without touching canonical files."""
        fp = self._staged_preview_path(preview_id)
        if fp is None:
            return {"status": "error", "error_code": "invalid_preview_id", "display_message": "Invalid preview_id."}
        existed = fp.exists()
        if existed:
            fp.unlink()
        return {"status": "ok", "preview_id": preview_id, "discarded": existed}

    def _managed_target_problem(self, rel: str, claims: dict[str, Any]) -> dict[str, Any] | None:
        target = self.workspace_dir / rel
        if not legacy_markdown.safe_path(self.workspace_dir, target):
            return {"status": "error", "error_code": "unsafe_target", "display_message": "Memory target is outside the workspace or points through a link."}
        if legacy_markdown.is_migrated(self._read_meta()) and target.exists():
            expected = self._render_domain_markdown(rel, [entry for entry in claims.values() if entry["target_file"] == rel])
            try:
                original = target.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                original = None
            if original != expected:
                return {"status": "blocked", "error_code": "unmanaged_markdown", "display_message": "This memory target contains existing or locally edited Markdown. AIKB will preserve it; review the file before continuing."}
        return None

    def _render_domain_markdown(self, rel_path: str, entries: list[dict[str, Any]]) -> str:
        """Render canonical Markdown file deterministically, preserving readability."""
        parts = rel_path.split("/")
        domain = parts[0].capitalize()
        title = f"# AIKB {domain} · {Path(rel_path).stem}" if "projects" in parts else f"# AIKB {domain} Memories"
        lines = [title, "", f"Workspace: `{self.workspace_id}`", ""]
        by_section: dict[str, list[dict[str, Any]]] = {}
        for e in entries:
            by_section.setdefault(e["section"], []).append(e)
        for sec in sorted(by_section):
            lines.append(f"## {sec}")
            lines.append("")
            for e in sorted(by_section[sec], key=lambda x: (x["predicate"], x["claim_id"])):
                corr = "true" if e.get("user_corrected") else "false"
                lines.append(
                    f"- **{e['predicate']}**: {e['value']} "
                    f"<!-- aikb:claim={e['claim_id']} slot={e['slot_key']} "
                    f"kind={e['kind']} subject={e['subject']} corrected={corr} -->"
                )
            lines.append("")
        return "\n".join(lines).rstrip() + "\n"

    def _write_receipt(
        self,
        *,
        connection: str,
        batch_id: str,
        parents: list[str],
        decisions: list[dict[str, Any]],
        summary_lines: list[str],
    ) -> tuple[str, Path]:
        receipt_id = f"review-{uuid.uuid4().hex[:10]}"
        recorded_at = _utc_now()
        fm_lines = [
            "---",
            "format: aikb.history/1",
            f"id: {receipt_id}",
            f"workspace: {self.workspace_id}",
            f"connection: {_quote_scalar(connection)}",
            f"batch: {batch_id}",
            f"recorded_at: {recorded_at}",
            f"parents: [{', '.join(_quote_scalar(p) for p in parents)}]" if parents else "parents: []",
        ]
        if decisions:
            fm_lines.append("decisions:")
            for dec in decisions:
                first = True
                for k, v in dec.items():
                    prefix = "  - " if first else "    "
                    first = False
                    fm_lines.append(f"{prefix}{k}: {_quote_scalar(v)}")
        else:
            fm_lines.append("decisions: []")
        fm_lines.append("---")
        fm_lines.append(f"# {connection} · {receipt_id}")
        fm_lines.append("")
        fm_lines.extend(summary_lines)
        fm_lines.append("")

        receipt_path = self.history_dir / f"{receipt_id}.md"
        _atomic_write_text(receipt_path, "\n".join(fm_lines))
        return receipt_id, receipt_path

    @inbox.grant_lock
    def apply_preview(
        self,
        preview_id: str,
        decisions: dict[str, str],
    ) -> dict[str, Any]:
        """Apply explicit per-item decisions ('accept' | 'reject' | 'defer') bound to preview_id.

        `decisions` maps revision_key -> action.
        Fail-closed on: missing/stale preview, modified base files, modified grants policy,
        or any attempt to accept a blocked item.
        """
        staged_path = self._staged_preview_path(preview_id)
        if staged_path is None or not staged_path.is_file():
            return {
                "status": "error",
                "error_code": "stale_or_missing_preview",
                "display_message": "Preview not found or already consumed. Generate a fresh preview before applying.",
            }
        staged = json.loads(staged_path.read_text(encoding="utf-8"))

        state_check = self.replay_history()
        if not state_check["history_healthy"]:
            broken = ", ".join(f"{m['file']} ({m['reason']})" for m in state_check["malformed_receipts"])
            return {
                "status": "blocked",
                "error_code": "malformed_history_receipt",
                "malformed_receipts": state_check["malformed_receipts"],
                "display_message": (
                    f"Imports are paused because portable history receipt(s) are malformed: {broken}. "
                    "Repair or restore the broken receipt file before applying."
                ),
            }

        # Re-verify base file digests and policy digest (stale-base protection)
        for rel, expected_hash in staged["base_digests"].items():
            if not legacy_markdown.safe_path(self.workspace_dir, self.workspace_dir / rel):
                return {"status": "error", "error_code": "unsafe_target", "display_message": "Memory target is unsafe."}
            actual_hash = _sha256_file_or_empty(self.workspace_dir / rel)
            if actual_hash != expected_hash:
                return {
                    "status": "error",
                    "error_code": "stale_base",
                    "display_message": f"Target file '{rel}' changed since preview. Refresh preview before applying.",
                }
        if _sha256_file_or_empty(self.grants_path) != staged["policy_digest"]:
            return {
                "status": "error",
                "error_code": "stale_policy",
                "display_message": "Assistant access policy changed since preview. Refresh preview before applying.",
            }

        state = self.replay_history()
        canonical_entries = dict(state["active_claims"])
        receipt_decisions: list[dict[str, Any]] = []
        parents: list[str] = []
        summary_lines: list[str] = []
        touched_files: set[str] = set()
        deferred_count = 0
        accepted_claims: list[dict[str, Any]] = []

        for item in staged["items"]:
            rk = item["revision_key"]
            act = decisions.get(rk, "defer")
            if act not in ("accept", "reject", "defer"):
                return {
                    "status": "error",
                    "error_code": "invalid_decision_action",
                    "display_message": f"Invalid decision action '{act}'.",
                }
            if item["screening"]["status"] == "blocked":
                if act == "accept":
                    return {
                        "status": "blocked",
                        "error_code": "cannot_approve_blocked_item",
                        "display_message": "Blocked items (secrets or unsafe directives) cannot be approved.",
                    }
                # Blocked items are dropped cleanly without writing rejected text to receipts
                summary_lines.append(f"- Blocked item `{item['source_item']}/{item['source_part']}` discarded locally (never saved).")
                continue

            if item["reconcile_status"] in ("unchanged", "suppressed"):
                continue

            if act == "defer":
                deferred_count += 1
                continue

            if act == "reject":
                receipt_decisions.append(
                    {
                        "action": "rejected",
                        "item": item["item_key"],
                        "revision": rk,
                        "slot": item["slot_key"],
                        "claim": item["claim_key"],
                        "statement": item["statement_key"],
                    }
                )
                summary_lines.append(
                    f"- Permanently skipped one suggestion for slot `{item['predicate']}` (statement suppressed across future pastes; rejected text discarded)."
                )
                continue

            # act == "accept"
            sk = item["slot_key"]
            ck = item["claim_key"]
            prev_parent = state["latest_receipt_by_slot"].get(sk)
            if prev_parent and prev_parent not in parents:
                parents.append(prev_parent)

            # If replacing a conflicting claim in the same slot, remove the old claim entry from canonical
            existing_slot = state["active_by_slot"].get(sk)
            if existing_slot and existing_slot["claim_id"] != ck:
                canonical_entries.pop(existing_slot["claim_id"], None)

            is_corrob = item["reconcile_status"] in ("corroborates", "echo_no_boost")
            canonical_entries[ck] = {
                "claim_id": ck,
                "slot_key": sk,
                "kind": item["kind"],
                "subject": item["subject"],
                "predicate": item["predicate"],
                "value": item["value"],
                "domain": item["domain"],
                "project": item["project"],
                "target_file": item["target_file"],
                "section": item["section"],
                "user_corrected": False,
            }
            touched_files.add(item["target_file"])
            edge_id = f"edge-{uuid.uuid4().hex[:8]}"
            receipt_decisions.append(
                {
                    "action": "corroborated" if is_corrob else "accepted",
                    "item": item["item_key"],
                    "source_item": item["source_item"],
                    "revision": rk,
                    "slot": sk,
                    "claim": ck,
                    "domain": item["domain"],
                    "project": item["project"],
                    "target": item["target_file"],
                    "section": item["section"],
                    "evidence": edge_id,
                    "echo": item["is_echo"],
                }
            )
            accepted_claims.append(canonical_entries[ck])
            summary_lines.append(
                f"- {'Corroborated' if is_corrob else 'Kept'} `{item['predicate']}` in `{item['target_file']}` (`{item['section']}`)."
            )

        # Write touched canonical Markdown files atomically
        for rel in sorted(touched_files):
            file_entries = [e for e in canonical_entries.values() if e["target_file"] == rel]
            _atomic_write_text(self.workspace_dir / rel, self._render_domain_markdown(rel, file_entries))

        receipt_id = None
        receipt_rel = None
        if receipt_decisions:
            batch_id = f"batch-{uuid.uuid4().hex[:8]}"
            receipt_id, receipt_path = self._write_receipt(
                connection=staged["connection"],
                batch_id=batch_id,
                parents=parents,
                decisions=receipt_decisions,
                summary_lines=summary_lines,
            )
            receipt_rel = receipt_path.relative_to(self.workspace_dir).as_posix()

        # Always delete raw staging file on completion (deferred items would be re-staged explicitly if desired)
        staged_path.unlink(missing_ok=True)

        return {
            "status": "ok",
            "preview_id": preview_id,
            "receipt_id": receipt_id,
            "receipt_file": receipt_rel,
            "touched_files": sorted(touched_files),
            "accepted_claims": accepted_claims,
            "decisions_recorded": len(receipt_decisions),
            "deferred_count": deferred_count,
        }

    # ---------------- Correction & Undo ----------------

    @inbox.grant_lock
    def correct_memory(
        self,
        claim_id: str,
        new_value: str,
        *,
        actor: str = "user",
        reason: str = "User corrected memory value.",
    ) -> dict[str, Any]:
        """Correct an existing active memory, preserving user correction precedence."""
        if actor != "user":
            return {"status": "denied", "display_message": "Only the owner can correct memories."}
        clean_val = new_value.strip()
        if not clean_val:
            return {"status": "error", "error_code": "empty_value", "display_message": "Corrected value cannot be empty."}

        verdict = screen_text(clean_val)
        if verdict.status == "blocked":
            return {
                "status": "blocked",
                "error_code": "blocked_secret_or_directive",
                "display_message": "; ".join(verdict.reasons),
                "sanitized_preview": verdict.sanitized_preview,
            }

        state = self.replay_history()
        existing = state["active_claims"].get(claim_id)
        if not existing:
            return {"status": "error", "error_code": "claim_not_found", "display_message": "Memory claim not found."}

        sk = existing["slot_key"]
        new_ck = claim_key(sk, existing["kind"], clean_val, None, None)
        canonical_entries = dict(state["active_claims"])
        canonical_entries.pop(claim_id, None)
        canonical_entries[new_ck] = {
            **existing,
            "claim_id": new_ck,
            "value": clean_val,
            "user_corrected": True,
        }

        rel = existing["target_file"]
        problem = self._managed_target_problem(rel, state["active_claims"])
        if problem:
            return problem
        file_entries = [e for e in canonical_entries.values() if e["target_file"] == rel]
        _atomic_write_text(self.workspace_dir / rel, self._render_domain_markdown(rel, file_entries))

        parent = state["latest_receipt_by_slot"].get(sk)
        parents = [parent] if parent else []
        receipt_id, receipt_path = self._write_receipt(
            connection=f"correction-{actor}",
            batch_id=f"corr-{uuid.uuid4().hex[:8]}",
            parents=parents,
            decisions=[
                {
                    "action": "corrected",
                    "slot": sk,
                    "previous_claim": claim_id,
                    "claim": new_ck,
                    "domain": existing["domain"],
                    "project": existing["project"],
                    "target": rel,
                    "section": existing["section"],
                    "evidence": f"corr-{uuid.uuid4().hex[:8]}",
                }
            ],
            summary_lines=[
                f"- Corrected `{existing['predicate']}` in `{rel}` (`{reason}`).",
                "- User correction takes precedence over future replays of prior source versions.",
            ],
        )

        return {
            "status": "ok",
            "previous_claim_id": claim_id,
            "claim_id": new_ck,
            "slot_key": sk,
            "value": clean_val,
            "target_file": rel,
            "receipt_id": receipt_id,
            "receipt_file": receipt_path.relative_to(self.workspace_dir).as_posix(),
        }

    @inbox.grant_lock
    def undo_receipt(self, receipt_id: str) -> dict[str, Any]:
        """Undo a prior decision receipt.

        Detaches only evidence from `receipt_id`. If another independent source
        still supports the claim, the claim stays in canonical Markdown.
        """
        state = self.replay_history()
        target = next((r for r in state["receipts"] if r.get("id") == receipt_id), None)
        if not target:
            return {"status": "error", "error_code": "receipt_not_found", "display_message": "Receipt not found."}
        if receipt_id in state["undone_receipts"]:
            return {"status": "ok", "already_undone": True, "receipt_id": receipt_id}

        canonical_entries = dict(state["active_claims"])
        removed_claims: list[str] = []
        retained_claims: list[str] = []
        touched_files: set[str] = set()

        for dec in target.get("decisions", []):
            ck = dec.get("claim")
            if not ck or ck not in canonical_entries:
                continue
            remaining_edges = [
                e for e in canonical_entries[ck].get("evidence_edges", [])
                if e.get("receipt_id") != receipt_id
            ]
            if remaining_edges:
                retained_claims.append(ck)
            else:
                touched_files.add(canonical_entries[ck]["target_file"])
                canonical_entries.pop(ck, None)
                removed_claims.append(ck)

        for rel in sorted(touched_files):
            problem = self._managed_target_problem(rel, state["active_claims"])
            if problem:
                return problem
        for rel in sorted(touched_files):
            file_entries = [e for e in canonical_entries.values() if e["target_file"] == rel]
            target_fp = self.workspace_dir / rel
            if file_entries:
                _atomic_write_text(target_fp, self._render_domain_markdown(rel, file_entries))
            elif target_fp.exists():
                _atomic_write_text(target_fp, self._render_domain_markdown(rel, []))

        undo_id, undo_path = self._write_receipt(
            connection="user-undo",
            batch_id=f"undo-{uuid.uuid4().hex[:8]}",
            parents=[receipt_id],
            decisions=[{"action": "undone", "undone_receipt": receipt_id}],
            summary_lines=[
                f"- Undid evidence from `{receipt_id}`.",
                f"- Removed claims without remaining support: {len(removed_claims)}; retained corroborated claims: {len(retained_claims)}.",
            ],
        )
        return {
            "status": "ok",
            "undone_receipt": receipt_id,
            "undo_receipt_id": undo_id,
            "undo_receipt_file": undo_path.relative_to(self.workspace_dir).as_posix(),
            "removed_claims": removed_claims,
            "retained_claims": retained_claims,
        }

    # ---------------- Scoped Retrieval (Assistant & Local Search) ----------------

    def assistant_retrieve(
        self,
        assistant_id: str,
        query: str = "",
        *,
        domain: str | None = None,
        project: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve approved canonical memories for a specific assistant, enforcing explicit grants.

        NEVER reads `_history/imports/`, `.aikb/`, or `staging_dir/`.
        """
        warmup = getattr(self, "note_warmup", None)
        if warmup is not None:
            warmup.take_over()
        if memory_store.is_format3(self.workspace_dir):
            return memory_store.search(self, assistant_id, query, domain, project)
        if self.legacy_1x:
            return {"status": "denied", "assistant": assistant_id, "reason": "Approve the workspace upgrade first.", "matches": []}
        grants = self._load_grants().get("assistants", {})
        grant = grants.get(assistant_id)
        if not grant or grant.get("mode") not in ("read-only", "read-write") or grant.get("paused"):
            return {
                "status": "denied",
                "assistant": assistant_id,
                "reason": "Assistant does not have approved access to this workspace.",
                "matches": [],
            }

        allowed_domains = set(grant.get("domains", []))
        if domain is not None and domain not in allowed_domains:
            return {
                "status": "denied",
                "assistant": assistant_id,
                "reason": f"Assistant '{assistant_id}' is not authorized for domain '{domain}'.",
                "matches": [],
            }

        allowed_projects = grant.get("projects")
        if project is not None and allowed_projects is not None and project not in allowed_projects:
            return {
                "status": "denied",
                "assistant": assistant_id,
                "reason": f"Assistant '{assistant_id}' is not authorized for project '{project}'.",
                "matches": [],
            }

        state = self.replay_history(searching=True)
        matches: list[dict[str, Any]] = []
        for entry in state["active_claims"].values():
            if entry["domain"] not in allowed_domains:
                continue
            if domain is not None and entry["domain"] != domain:
                continue
            if project is not None and entry["project"] != project:
                continue
            if allowed_projects is not None and entry["project"] not in allowed_projects:
                continue
            matches.append(
                {
                    "claim_id": entry["claim_id"],
                    "slot_key": entry["slot_key"],
                    "kind": entry["kind"],
                    "predicate": entry["predicate"],
                    "value": entry["value"],
                    "domain": entry["domain"],
                    "project": entry["project"],
                    "target_file": entry["target_file"],
                    "section": entry["section"],
                    "sources": entry["sources"],
                    "user_corrected": entry["user_corrected"],
                }
            )

        matches.sort(key=lambda m: (m["domain"], m["project"] or "", m["predicate"]))
        matches = legacy_markdown.search(
            self.workspace_dir, self._read_meta(), query, matches, domains=allowed_domains,
            domain=domain, project=project, projects=allowed_projects, meaning=semantic.Meaning(self, state),
        )
        if self._load_grants().get("assistants", {}).get(assistant_id) != grant:
            return {"status": "denied", "assistant": assistant_id, "reason": "Access changed during search; retry.", "matches": []}
        return {
            "status": "ok",
            "assistant": assistant_id,
            "mode": grant["mode"],
            "allowed_domains": sorted(allowed_domains),
            "query": query,
            "matches": matches,
        }

    def assistant_save_preference(
        self,
        assistant_id: str,
        value: str,
        *,
        domain: str = "personal",
        project: str | None = None,
        predicate: str = "assistant.preference",
    ) -> dict[str, Any]:
        """Assistant-proposed preference. Requires read-write grant in target scope.

        Returns a staged preview requiring explicit user approval.
        """
        records = memory_store.is_format3(self.workspace_dir)
        if not self.workspace_dir.is_dir():
            try:
                platform_dirs.require_save(self.workspace_dir)
            except platform_dirs.MissingWorkspace as exc:
                return {"status": "denied", "reason": str(exc)}
        if records:
            message, error = inbox.propose(self, assistant_id, domain + ("/" + project if project else ""), value)
            return {"status": "denied" if error else "ok", "display_message": message}
        meta = self._read_meta()
        if bool(meta.get("capture_paused", False)):
            return {
                "status": "denied",
                "error_code": "capture_paused",
                "assistant": assistant_id,
                "reason": "Memory capture is currently paused for this workspace.",
            }
        grants = self._load_grants().get("assistants", {})
        grant = grants.get(assistant_id)
        if not grant or grant.get("mode") != "read-write" or grant.get("paused"):
            return {
                "status": "denied",
                "assistant": assistant_id,
                "reason": f"Assistant '{assistant_id}' lacks read-write access (current mode: {grant.get('mode') if grant else 'none'}).",
            }
        if domain not in grant.get("domains", []):
            return {
                "status": "denied",
                "assistant": assistant_id,
                "reason": f"Assistant '{assistant_id}' is not authorized to write to domain '{domain}'.",
            }
        allowed_projects = grant.get("projects")
        if allowed_projects is not None and (project is None or project not in allowed_projects):
            return {
                "status": "denied",
                "assistant": assistant_id,
                "reason": f"Assistant '{assistant_id}' is not authorized to write to project '{project}'.",
            }
        try:
            platform_dirs.require_current(self.workspace_dir)
        except platform_dirs.WorkspaceChanged as exc:
            return {"status": "denied", "reason": str(exc)}
        if inbox.old_format_waiting(self.staging_dir / "pending", assistant_id) >= inbox.LIMIT:
            return {"status": "denied", "assistant": assistant_id, "reason": "Too many suggestions are waiting for review."}
        prev = self.preview_typed(
            value,
            domain=domain,
            project=project,
            predicate=predicate,
            connection=f"assistant-{assistant_id}",
        )
        if prev.get("status") != "ok":
            return prev
        item = prev["items"][0]
        if item["screening"]["status"] == "blocked":
            self.cancel_preview(prev["preview_id"])
            return {
                "status": "blocked",
                "reason": "; ".join(item["screening"]["reasons"]),
                "sanitized_preview": item["value"],
            }
        return prev

    def status_summary(self) -> dict[str, Any]:
        """Return clean UI/CLI overview of active memories, receipts, grants, and pending count."""
        state = self.replay_history()
        pending_files = list((self.staging_dir / "pending").glob("*.json"))
        meta = self._read_meta()
        return {
            "workspace_id": self.workspace_id,
            "workspace_dir": str(self.workspace_dir),
            "staging_dir": str(self.staging_dir),
            "capture_paused": bool(meta.get("capture_paused", False)),
            "active_memory_count": len(state["active_claims"]),
            "active_memories": sorted(
                state["active_claims"].values(),
                key=lambda m: (m["domain"], m["project"] or "", m["predicate"]),
            ),
            "receipt_count": len(state["receipts"]),
            "history_healthy": state["history_healthy"],
            "malformed_receipts": state["malformed_receipts"],
            "receipts": [
                {
                    "id": r.get("id"),
                    "connection": r.get("connection"),
                    "recorded_at": r.get("recorded_at"),
                    "parents": r.get("parents", []),
                    "file": r.get("_file"),
                    "decision_count": len(r.get("decisions", [])),
                    "undone": r.get("id") in state["undone_receipts"],
                }
                for r in state["receipts"]
            ],
            "pending_preview_count": len(pending_files),
            "grants": self._load_grants()["assistants"],
            "available_domains": self.available_domains(),
            "grant_problem": getattr(self, "grant_problem", None),
        }

    def read_canonical_file(self, rel_path: str) -> dict[str, Any]:
        """Safely read an allowlisted Markdown file inside workspace_dir (no path traversal or symlinks)."""
        raw_target = self.workspace_dir / rel_path
        if raw_target.is_symlink():
            return {"status": "error", "display_message": "Symlinks are not permitted."}
        target = raw_target.resolve()
        if self.workspace_dir not in target.parents or not target.is_file() or target.suffix != ".md":
            return {"status": "error", "display_message": "File not found or outside workspace."}
        norm_rel = target.relative_to(self.workspace_dir).as_posix()
        legacy_allowed = legacy_markdown.is_migrated(self._read_meta()) and legacy_markdown.is_legacy_note(
            self.workspace_dir, target, set(self.available_domains()))
        if not legacy_markdown.safe_path(self.workspace_dir, raw_target) or (
            not norm_rel.startswith(("personal/", "work/", "_history/imports/decisions/")) and not legacy_allowed
        ):
            return {"status": "error", "display_message": "Path is outside allowlisted canonical directories."}
        return {"status": "ok", "file": norm_rel, "content": target.read_text(encoding="utf-8")}
