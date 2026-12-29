"""Convert a format 2 AIKB workspace into a new format 3 (record format 4) folder.

The old folder is only ever read; nothing in it is modified or created.
"""
from __future__ import annotations

from contextlib import suppress
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
from typing import Any
import uuid

from aikb_app import archive, filelock, legacy_markdown, memory_store, note_dates
from aikb_app.m1 import screening
from aikb_app.m1.service import AikbM1Service
from aikb_app.storage import ledger, records

_GENERIC_PREDICATES = frozenset({"", "general.preference", "assistant.preference"})
_ITEM_PREDICATE = re.compile(r"item\.\d+")
_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]*")
_MANAGED_HEADER = re.compile(r"^# AIKB (?:Personal|Work)(?: Memories| · .+)\n\nWorkspace: `[^`]+`\n")
_CLAIM_LINE = re.compile(
    r"^- \*\*(?P<predicate>[^*]+)\*\*: (?P<value>.+?) "
    r"<!-- aikb:claim=(?P<claim>[a-f0-9]{64}) slot=(?P<slot>[a-f0-9]{64}) "
    r"kind=(?P<kind>[a-z]+) subject=(?P<subject>[a-z0-9._-]+) "
    r"corrected=(?P<corrected>true|false) -->$"
)
_SKIP_FILES = frozenset({".ds_store", "thumbs.db", "desktop.ini"})
_CHUNK_SIZE = 256 * 1024


class ConvertError(ValueError):
    """A format 2 workspace could not be previewed or converted."""


class WorkspaceChangedError(ConvertError):
    """The old workspace changed since preview."""


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _read_format2_meta(old_raw: Path) -> tuple[Path, dict[str, Any]]:
    if ledger.is_link(archive.fs_path(old_raw)):
        raise ConvertError("old workspace cannot be a symbolic link")
    old_ws = old_raw.resolve()
    if not old_ws.is_dir():
        raise ConvertError("old workspace folder does not exist")
    if memory_store.is_format3(old_ws):
        raise ConvertError("workspace is already format 3")
    meta_path = old_ws / ".aikb" / "workspace.json"
    fs_meta = archive.fs_path(meta_path)
    if not os.path.lexists(fs_meta) or ledger.is_link(fs_meta) or not meta_path.is_file():
        raise ConvertError("old workspace is missing .aikb/workspace.json")
    try:
        meta = json.loads(archive.retry_io(fs_meta.read_text, encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ConvertError(f"could not read .aikb/workspace.json: {exc}") from exc
    if not isinstance(meta, dict):
        raise ConvertError(".aikb/workspace.json is not a JSON object")
    if legacy_markdown.requires_upgrade(old_ws, meta):
        raise ConvertError("workspace is an un-upgraded 1.x folder, not format 2")
    fmt = meta.get("format_version")
    if fmt is None and meta.get("format") == "aikb.workspace/2":
        fmt = 2
    if fmt != 2:
        raise ConvertError(f"only format 2 workspaces can be converted (found format {fmt!r})")
    return old_ws, meta


def _check_destination(old_ws: Path, new_raw: Path) -> Path:
    if ledger.is_link(archive.fs_path(new_raw)):
        raise ConvertError("destination cannot be a symbolic link")
    new_ws = new_raw.resolve()
    if new_ws == old_ws or old_ws in new_ws.parents or new_ws in old_ws.parents:
        raise ConvertError("destination must be outside the old workspace")
    archive.check_empty_target(new_ws, err_cls=ConvertError)
    return new_ws


def _readonly_m1(old_ws: Path, meta: dict[str, Any]) -> AikbM1Service:
    """Construct a read-only m1 service without invoking __init__ (which writes files)."""
    svc = AikbM1Service.__new__(AikbM1Service)
    svc.workspace_dir = old_ws
    svc.history_dir = old_ws / "_history" / "imports" / "decisions"
    svc.meta_dir = old_ws / ".aikb"
    svc.workspace_meta_path = svc.meta_dir / "workspace.json"
    svc.grants_path = svc.meta_dir / "grants.json"
    svc.workspace_id = str(meta.get("workspace_id") or "")
    svc.legacy_1x = False
    return svc


def _format_text(predicate: str, value: str) -> str:
    pred = (predicate or "").strip()
    val = (value or "").strip()
    if pred in _GENERIC_PREDICATES or _ITEM_PREDICATE.fullmatch(pred):
        return val
    label = pred.replace(".", " ").replace("_", " ").strip()
    if not label:
        return val
    label = label[0].upper() + label[1:]
    lowered = val.casefold()
    if lowered.startswith(label.casefold() + ":") or lowered.startswith(pred.casefold() + ":"):
        return val
    return f"{label}: {val}"


def _memory_origin(entry: dict[str, Any]) -> str:
    sources = list(entry.get("sources") or [])
    for edge in entry.get("evidence_edges") or []:
        conn = edge.get("connection")
        if conn and conn not in sources:
            sources.append(conn)
    if any(s == "paste-import" or s.startswith("paste") for s in sources):
        return "pasted"
    if any(s.startswith(("assistant-", "mcp-")) for s in sources):
        return "proposed"
    return "typed"


def _valid_project(domain: str, project: str) -> bool:
    if not isinstance(project, str) or not _PROJECT_NAME.fullmatch(project):
        return False
    scope = f"{domain}/{project}"
    return len(scope) <= 64 and bool(records.SCOPE.fullmatch(scope))


def _project_problem(domain: str, project: str) -> str:
    reasons = []
    if "." in project:
        reasons.append("dots are not allowed")
    if len(f"{domain}/{project}") > 64:
        reasons.append("too long")
    if not reasons and not _PROJECT_NAME.fullmatch(project):
        reasons.append("use lowercase letters, numbers, hyphens or underscores")
    return " and ".join(reasons) or "not allowed as a project name"


def _suggest_project(domain: str, project: str) -> str:
    max_len = max(1, 64 - len(domain) - 1)
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", project.lower()).strip("-_")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    if not cleaned or not cleaned[0].isalnum():
        cleaned = "project"
    return cleaned[:max_len].rstrip("-_") or "project"


def _is_managed_memory_file(rel: str, raw: bytes) -> bool:
    parts = rel.split("/")
    if not rel.endswith(".md") or parts[0] not in screening.ALLOWED_DOMAINS:
        return False
    if len(parts) == 2 and parts[1] == "memories.md":
        return True
    if len(parts) >= 3 and parts[1] == legacy_markdown.MANAGED_DIR:
        return True
    if len(parts) == 3 and parts[1] == "projects":
        text = raw.decode("utf-8", errors="replace")
        return bool(_MANAGED_HEADER.match(text) or "<!-- aikb:claim=" in text)
    return False


def _unparsed_lines(raw: bytes) -> list[int]:
    """Line numbers in a managed memory file that are not headers, headings, or valid claim lines."""
    lines = raw.decode("utf-8", errors="replace").splitlines()
    unparsed: list[int] = []
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if not stripped:
            continue
        if idx == 1 and re.match(r"^# AIKB (?:Personal|Work)(?: Memories| · .+)$", stripped):
            continue
        if idx <= 4 and re.match(r"^Workspace: `[^`]+`$", stripped):
            continue
        if stripped.startswith("## "):
            continue
        if _CLAIM_LINE.match(stripped):
            continue
        unparsed.append(idx)
    return unparsed


def _scan_old(old_ws: Path) -> dict[str, Any]:
    """Read-only scan of `old_ws`: notes, managed files, skipped items, and content fingerprint."""
    notes: dict[str, Path] = {}
    managed_files: dict[str, bytes] = {}
    stays_behind: list[dict[str, Any]] = []
    fingerprint_items: list[tuple[str, str]] = []
    has_gitattributes = False
    gitattributes_bytes: bytes | None = None

    def walk(folder: Path, prefix: str) -> None:
        nonlocal has_gitattributes, gitattributes_bytes
        try:
            entries = sorted(os.scandir(archive.fs_path(folder)), key=lambda e: e.name)
        except OSError:
            stays_behind.append({"kind": "skipped_file", "path": prefix or ".", "reason": "Folder could not be read."})
            fingerprint_items.append((prefix or ".", "unreadable-dir"))
            return
        for e in entries:
            name = e.name
            path = folder / name
            rel = f"{prefix}/{name}" if prefix else name
            fs = archive.fs_path(path)
            if ledger.is_link(fs):
                target = ""
                with suppress(OSError):
                    target = os.readlink(fs)
                fingerprint_items.append((rel, f"link:{target}"))
                stays_behind.append({"kind": "skipped_file", "path": rel, "reason": "Symbolic links are not copied."})
                continue
            try:
                st = e.stat(follow_symlinks=False)
            except OSError:
                fingerprint_items.append((rel, "unreadable"))
                stays_behind.append({"kind": "skipped_file", "path": rel, "reason": "File could not be read."})
                continue
            if not prefix and name == ".git":
                fingerprint_items.append((".git", "present"))
                head = path / "HEAD"
                if head.is_file() and not ledger.is_link(archive.fs_path(head)):
                    with suppress(OSError):
                        fingerprint_items.append((".git/HEAD", hashlib.sha256(archive.fs_path(head).read_bytes()).hexdigest()))
                stays_behind.append({
                    "kind": "git_folder",
                    "path": ".git",
                    "reason": "Git repository and remotes are not copied; the new folder starts without .git or a remote.",
                })
                continue
            if not prefix and name == "_history":
                stays_behind.append({
                    "kind": "history_folder",
                    "path": "_history",
                    "reason": "Old history receipts stay in the old folder as evidence.",
                })
                _hash_subtree(path, rel, fingerprint_items)
                continue
            if not prefix and name == ".aikb":
                _hash_subtree(path, rel, fingerprint_items)
                if os.path.lexists(archive.fs_path(path / "grants.json")):
                    stays_behind.append({
                        "kind": "device_grants",
                        "path": ".aikb/grants.json",
                        "reason": "Device-local assistant grants stay in the old folder.",
                    })
                continue
            if not prefix and name in ("_records", ".aikb-draft"):
                _hash_subtree(path, rel, fingerprint_items)
                stays_behind.append({"kind": "reserved_folder", "path": name,
                                     "reason": "AIKB uses this folder name for its own files."})
                continue
            if stat.S_ISDIR(st.st_mode):
                walk(path, rel)
                continue
            if not stat.S_ISREG(st.st_mode):
                fingerprint_items.append((rel, "not-regular"))
                stays_behind.append({"kind": "skipped_file", "path": rel, "reason": "Non-regular file is not copied."})
                continue
            if name.lower() in _SKIP_FILES:
                continue
            try:
                raw = archive.retry_io(fs.read_bytes)
            except OSError:
                fingerprint_items.append((rel, "unreadable"))
                stays_behind.append({"kind": "skipped_file", "path": rel, "reason": "File could not be read."})
                continue
            fingerprint_items.append((rel, hashlib.sha256(raw).hexdigest()))
            if rel == ".gitattributes":
                has_gitattributes = True
                gitattributes_bytes = raw
                continue
            if _is_managed_memory_file(rel, raw):
                managed_files[rel] = raw
                stays_behind.append({
                    "kind": "managed_memories",
                    "path": rel,
                    "reason": "Its memories are converted; the old file stays in the old folder.",
                })
                unparsed = _unparsed_lines(raw)
                if unparsed:
                    stays_behind.append({
                        "kind": "unparsed_lines",
                        "path": rel,
                        "count": len(unparsed),
                        "lines": unparsed,
                        "reason": f"{len(unparsed)} hand-edited line(s) could not be parsed as memories (lines {', '.join(map(str, unparsed[:10]))}{'…' if len(unparsed) > 10 else ''}).",
                    })
                continue
            notes[rel] = path

    walk(old_ws, "")
    fingerprint_items.sort()
    return {
        "notes": notes,
        "managed_files": managed_files,
        "stays_behind": stays_behind,
        "fingerprint_items": fingerprint_items,
        "has_gitattributes": has_gitattributes,
        "gitattributes_bytes": gitattributes_bytes,
    }


def _hash_subtree(folder: Path, prefix: str, out: list[tuple[str, str]]) -> None:
    try:
        entries = sorted(os.scandir(archive.fs_path(folder)), key=lambda e: e.name)
    except OSError:
        out.append((prefix, "unreadable-dir"))
        return
    for e in entries:
        path = folder / e.name
        rel = f"{prefix}/{e.name}"
        fs = archive.fs_path(path)
        if ledger.is_link(fs):
            target = ""
            with suppress(OSError):
                target = os.readlink(fs)
            out.append((rel, f"link:{target}"))
            continue
        try:
            st = e.stat(follow_symlinks=False)
        except OSError:
            out.append((rel, "unreadable"))
            continue
        if stat.S_ISDIR(st.st_mode):
            _hash_subtree(path, rel, out)
        elif stat.S_ISREG(st.st_mode):
            try:
                out.append((rel, hashlib.sha256(archive.retry_io(fs.read_bytes)).hexdigest()))
            except OSError:
                out.append((rel, "unreadable"))


def _plan(old_ws: Path, new_ws: Path, old_meta: dict[str, Any]) -> dict[str, Any]:
    scan = _scan_old(old_ws)
    svc = _readonly_m1(old_ws, old_meta)
    state = svc.replay_history()
    stays_behind = list(scan["stays_behind"])

    # Summarize history items that stay behind in _history/
    active_ids = set(state["active_claims"])
    earlier_claims: set[str] = set()
    rejected_count = 0
    for r in state["receipts"]:
        is_undone = r.get("id") in state["undone_receipts"]
        for dec in r.get("decisions", []):
            act = dec.get("action")
            if act in ("accepted", "corroborated", "corrected"):
                for key in ("claim", "previous_claim"):
                    cid = dec.get(key)
                    if cid and cid not in active_ids:
                        earlier_claims.add(str(cid))
            elif act == "rejected" and not is_undone:
                rejected_count += 1
    if earlier_claims:
        stays_behind.append({
            "kind": "earlier_versions",
            "count": len(earlier_claims),
            "reason": f"{len(earlier_claims)} earlier or superseded version(s) stay in _history/ in the old folder.",
        })
    if rejected_count:
        stays_behind.append({
            "kind": "rejections",
            "count": rejected_count,
            "reason": f"{rejected_count} rejection(s) stay behind because their text was not kept.",
        })
    if state["undone_receipts"]:
        n = len(state["undone_receipts"])
        stays_behind.append({
            "kind": "undone_decisions",
            "count": n,
            "reason": f"{n} undone decision receipt(s) stay in _history/ in the old folder.",
        })
    for bad in state["malformed_receipts"]:
        stays_behind.append({
            "kind": "malformed_receipt",
            "path": bad["file"],
            "reason": f"Malformed receipt stayed behind ({bad['reason']}).",
        })

    memories: list[dict[str, Any]] = []
    bad_projects: dict[tuple[str, str], dict[str, Any]] = {}
    sorted_claims = sorted(
        state["active_claims"].values(),
        key=lambda m: (m["domain"], m["project"] or "", m["predicate"], m["claim_id"]),
    )
    for entry in sorted_claims:
        domain = entry["domain"]
        project = entry["project"]
        orig_scope = f"{domain}/{project}" if project else domain
        text = _format_text(entry["predicate"], entry["value"])
        verdict = screening.screen_text(text)
        raw_verdict = screening.screen_text(entry["value"]) if text != entry["value"] else verdict
        if verdict.status == "blocked" or raw_verdict.status == "blocked":
            flags = list(dict.fromkeys([
                *verdict.secrets_found, *verdict.injections_found,
                *raw_verdict.secrets_found, *raw_verdict.injections_found,
            ]))
            stays_behind.append({
                "kind": "blocked_memory",
                "path": entry["target_file"],
                "scope": orig_scope,
                "predicate": entry["predicate"],
                "reason": f"Blocked by local secret/safety check ({', '.join(flags)}); text is not copied or shown.",
            })
            continue
        needs_rename = project is not None and not _valid_project(domain, project)
        if needs_rename and (domain, project) not in bad_projects:
            bad_projects[(domain, project)] = {
                "domain": domain,
                "old_project": project,
                "old_scope": orig_scope,
                "max_length": max(1, 64 - len(domain) - 1),
                "reason": _project_problem(domain, project),
                "suggested": _suggest_project(domain, project),
            }
        origin = _memory_origin(entry)
        label = entry["predicate"].replace(".", " ").replace("_", " ").strip()
        topic = label if entry["predicate"] not in _GENERIC_PREDICATES and not _ITEM_PREDICATE.fullmatch(entry["predicate"]) and records.valid_topic(label) and screening.screen_text(label).status != "blocked" else ""
        memories.append({
            **records.topic_fields(topic),
            "text": text,
            "scope": orig_scope,
            "domain": domain,
            "project": project,
            "origin": origin,
            "pasted": origin == "pasted",
            "proposed": origin == "proposed",
            "carries_candidate": origin in ("pasted", "proposed"),
            "needs_rename": needs_rename,
            "source_file": entry["target_file"],
        })

    renames_needed = [bad_projects[k] for k in sorted(bad_projects)]
    note_rels = sorted(scan["notes"])
    payload_for_token = {
        "old": str(old_ws),
        "new": str(new_ws),
        "fingerprint": scan["fingerprint_items"],
        "memories": memories,
        "notes": note_rels,
        "stays_behind": stays_behind,
        "renames_needed": renames_needed,
    }
    confirmation = hashlib.sha256(
        json.dumps(payload_for_token, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()

    return {
        "old_workspace": str(old_ws),
        "new_workspace": str(new_ws),
        "memories": memories,
        "notes": note_rels,
        "stays_behind": stays_behind,
        "renames_needed": renames_needed,
        "confirmation": confirmation,
        "_scan": scan,
        "_old_meta": old_meta,
    }


def preview(old: str | Path, new: str | Path) -> dict[str, Any]:
    """Read-only preview of converting a format 2 workspace into a new format 3 folder."""
    old_ws, old_meta = _read_format2_meta(Path(old).expanduser())
    new_ws = _check_destination(old_ws, Path(new).expanduser())
    plan = _plan(old_ws, new_ws, old_meta)
    return {k: v for k, v in plan.items() if not k.startswith("_")}


def _resolve_renames(
    renames_needed: list[dict[str, Any]],
    renames: dict[str, str] | None,
    taken: set[str],
) -> dict[str, str]:
    provided = renames or {}
    if not isinstance(provided, dict):
        raise ConvertError("renames must be a mapping of old scope/project to new project name")
    resolved: dict[str, str] = {}
    for item in renames_needed:
        domain = item["domain"]
        old_proj = item["old_project"]
        old_scope = item["old_scope"]
        raw = provided.get(old_scope)
        if raw is None:
            raw = provided.get(old_proj)
        if not isinstance(raw, str) or not raw.strip():
            raise ConvertError(f"new project name required for {old_scope}")
        cand = raw.strip()
        if cand.startswith(f"{domain}/"):
            cand = cand[len(domain) + 1:]
        if not _valid_project(domain, cand):
            raise ConvertError(
                f"invalid new project name {cand!r} for {old_scope}: "
                f"use lowercase letters, numbers, hyphens or underscores, at most {item['max_length']} characters"
            )
        if f"{domain}/{cand}" in taken:  # merging two projects would also merge who may read them
            raise ConvertError(f"the name {cand!r} for {old_scope} is already used by another project")
        taken.add(f"{domain}/{cand}")
        resolved[old_scope] = f"{domain}/{cand}"
    return resolved


def _merge_gitattributes(existing: bytes | None) -> bytes:
    rule = ledger.ATTRIBUTES.strip()
    if existing is None:
        return ledger.ATTRIBUTES.encode("utf-8")
    text = existing.decode("utf-8", errors="replace")
    if any(line.strip() == rule for line in text.splitlines()):
        return existing
    sep = b"" if (not existing or existing.endswith(b"\n")) else b"\n"
    return existing + sep + ledger.ATTRIBUTES.encode("utf-8")


def _build_record_files(
    ws_id: str,
    op_id: str,
    created_at: str,
    memories: list[dict[str, Any]],
) -> dict[str, bytes]:
    files: dict[str, bytes] = {ledger.WORKSPACE: ledger.workspace_file(ws_id)}
    if not memories:
        return files

    entries: list[dict[str, Any]] = []
    for m in memories:
        entry: dict[str, Any] = {
            "kind": "add",
            "memory": records.new_id(),
            "scope": m["scope"],
            "value": m["text"],
            **records.topic_fields(m.get("topic")),
        }
        if m["carries_candidate"]:
            entry["candidate"] = records.candidate(ws_id, m["scope"], m["text"])
        entries.append(entry)

    # Split into chunks of at most MAX_ENTRIES (100) and within LIMIT (1 MiB encoded).
    chunks: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    approx_bytes = 512
    for entry in entries:
        entry_bytes = len(json.dumps(entry, ensure_ascii=False).encode("utf-8")) + 4
        candidate_chunk = [*current, entry]
        too_many = len(candidate_chunk) > records.MAX_ENTRIES
        too_big = False
        if not too_many and len(candidate_chunk) > 1 and approx_bytes + entry_bytes >= records.LIMIT - 8192:
            probe = {
                "version": records.VERSION,
                "workspace": ws_id,
                "nonce": records.new_id(),
                "created_at": created_at,
                "imported_from": "aikb-format-2",
                "basis": {"type": "explicit", "by": "owner", "reason": "convert format 2 workspace"},
                "operation": {"id": op_id, "part": len(chunks) + 1, "of": len(chunks) + 1},
                "entries": candidate_chunk,
            }
            try:
                records.encode(probe)
            except ValueError:
                too_big = True
        if too_many or too_big:
            chunks.append(current)
            current = [entry]
            approx_bytes = 512 + entry_bytes
        else:
            current = candidate_chunk
            approx_bytes += entry_bytes
    if current:
        chunks.append(current)

    total = len(chunks)
    for part, chunk in enumerate(chunks, start=1):
        rec = {
            "version": records.VERSION,
            "workspace": ws_id,
            "nonce": records.new_id(),
            "created_at": created_at,
            "imported_from": "aikb-format-2",
            "basis": {"type": "explicit", "by": "owner", "reason": "convert format 2 workspace"},
            "operation": {"id": op_id, "part": part, "of": total},
            "entries": chunk,
        }
        raw = records.encode(rec)
        item = records.read("", raw, ws_id)
        if not isinstance(item, records.Item) or item.code is not None:
            raise ConvertError("failed to encode record file")
        files[item.name] = raw
    return files


def convert(
    old: str | Path,
    new: str | Path,
    renames: dict[str, str] | None = None,
    confirmation: str = "",
    *,
    step=lambda phase: None,
) -> dict[str, Any]:
    """Convert a format 2 workspace into a new format 3 folder without modifying `old`."""
    old_ws, old_meta = _read_format2_meta(Path(old).expanduser())
    new_ws = _check_destination(old_ws, Path(new).expanduser())
    step("before_preview")
    plan = _plan(old_ws, new_ws, old_meta)
    if not isinstance(confirmation, str) or not confirmation or confirmation != plan["confirmation"]:
        raise WorkspaceChangedError("old workspace changed since preview (or confirmation does not match); preview again")
    applied_renames = _resolve_renames(plan["renames_needed"], renames, {m["scope"] for m in plan["memories"]})
    final_memories = [
        {**m, "scope": applied_renames.get(m["scope"], m["scope"])}
        for m in plan["memories"]
    ]
    step("validated")

    new_ws.parent.mkdir(parents=True, exist_ok=True)
    partial_prefix = archive.cleanup_partial_stages(new_ws, "aikb-convert")
    stage = new_ws.parent / f"{partial_prefix}{uuid.uuid4().hex}.partial"
    scan = plan["_scan"]
    note_rels = plan["notes"]
    try:
        archive.fs_path(stage).mkdir()
        step("stage_created")

        path_map, renamed_files = archive._plan_restore_paths(note_rels, stage)
        small_batch: dict[Path, bytes] = {}
        streamed_dirs: set[Path] = set()
        for rel in note_rels:
            src_fs = archive.fs_path(scan["notes"][rel])
            dst_fs = archive.fs_path(stage / path_map[rel])
            dst_fs.parent.mkdir(parents=True, exist_ok=True)
            size = os.lstat(src_fs).st_size
            if size <= _CHUNK_SIZE:
                small_batch[dst_fs] = archive.retry_io(src_fs.read_bytes)
                if len(small_batch) >= 128:
                    ledger.write_files(small_batch)
                    small_batch.clear()
            else:
                with archive.retry_io(open, src_fs, "rb") as src_fh, open(dst_fs, "wb") as dst_fh:
                    shutil.copyfileobj(src_fh, dst_fh, _CHUNK_SIZE)
                    dst_fh.flush()
                    os.fsync(dst_fh.fileno())
                streamed_dirs.add(dst_fs.parent)
        if small_batch:
            ledger.write_files(small_batch)
        for folder in streamed_dirs:
            ledger.sync_dir(folder)

        if scan["has_gitattributes"]:
            ledger.write_file(
                archive.fs_path(stage / ".gitattributes"),
                _merge_gitattributes(scan["gitattributes_bytes"]),
            )
            ledger.sync_dir(archive.fs_path(stage))
        step("notes_copied")

        ws_id = records.new_id()
        op_id = records.new_id()
        created_at = _utc_now()
        record_files = _build_record_files(ws_id, op_id, created_at, final_memories)
        archive.retry_io(ledger.publish, archive.fs_path(stage), record_files)

        meta_dst = archive.fs_path(stage / ".aikb" / "workspace.json")
        meta_dst.parent.mkdir(parents=True, exist_ok=True)
        new_meta = {
            "format_version": 3,
            "workspace_id": ws_id,
            "created_at": created_at,
            "capture_paused": bool(old_meta.get("capture_paused", False)),
            "converted_from_format": 2,
        }
        ledger.write_file(meta_dst, (json.dumps(new_meta, indent=2) + "\n").encode("utf-8"))
        known = None
        with suppress(OSError):  # a clone without its history has no days to read
            known = note_dates.capture(old_ws, "HEAD") if note_dates.has_commits(old_ws) else None
        dates = {(path_map[path], text): date for (path, text), date in note_dates.read(known).items() if path in path_map}
        if dates:
            ledger.write_file(archive.fs_path(stage / note_dates.FILE), note_dates.write(dates))
        ledger.sync_dir(meta_dst.parent)
        step("records_written")

        # Re-verify old workspace did not change during copy.
        after_scan = _scan_old(old_ws)
        if after_scan["fingerprint_items"] != scan["fingerprint_items"]:
            raise WorkspaceChangedError("old workspace changed during conversion; retry")
        step("before_publish")

        archive.publish_stage(stage, new_ws, step=step, err_cls=ConvertError)
        return {
            "destination": str(new_ws),
            "old_workspace": str(old_ws),
            "workspace_id": ws_id,
            "operation_id": op_id,
            "memories_imported": len(final_memories),
            "record_files": len(record_files) - 1,
            "notes_copied": len(note_rels),
            "renamed_files": renamed_files,
            "renamed_projects": applied_renames,
            "stays_behind": plan["stays_behind"],
        }
    finally:
        if os.path.lexists(archive.fs_path(stage)):
            filelock.remove_tree(archive.fs_path(stage))
