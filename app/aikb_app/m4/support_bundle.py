"""Allowlist-based redacted support bundle exporter and post-export leak verifier.

Invariants:
- Strictly allowlisted metadata & sanitized log tails only.
- NEVER includes user memory Markdown (`personal/**`, `work/**`), `_history/**`
  bodies, private staging directories, credentials, or SQLite databases.
- Deep multi-layer redaction: secrets (matching _tools/memory-pipeline/redaction.py
  plus JWTs & URL basic-auth credentials), OS home paths & usernames, emails,
  and private LAN IPv4 addresses.
- Pre-share review payload (`preview_support_bundle`) lets users inspect exact
  redacted content before exporting `.tar.gz`.
- Independent `verify_support_bundle()` audits every byte inside the exported
  archive and fails closed (`safe_to_share=False`) on any residual leak.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import io
import json
import os
import platform
import re
import tarfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from aikb_app import credential_fields

# Secret patterns aligned with _tools/memory-pipeline/redaction.py + JWT + URL basic-auth
SECRET_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"), "[REDACTED:anthropic_key]"),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "[REDACTED:openai_key]"),
    ("github_pat", re.compile(r"\bghp_[A-Za-z0-9]{20,}\b"), "[REDACTED:github_pat]"),
    ("github_fine_grained", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "[REDACTED:github_fine_grained]"),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED:aws_access_key]"),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b"), "[REDACTED:slack_token]"),
    ("jwt_token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"), "[REDACTED:jwt]"),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}\b", re.IGNORECASE), "Bearer [REDACTED:token]"),
    ("url_basic_auth", re.compile(r"(https?://)([^/\s:@]+):([^/\s@]+)@"), r"\1[REDACTED:user]:[REDACTED:pass]@"),
    (
        "private_key_block",
        re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)"),
        "[REDACTED:private_key_block]",
    ),
    ("password_assignment", re.compile(r"(?i)\b(password|passwd|pwd)\s*([:=])\s*\S+"), r"\1\2[REDACTED:password]"),
    (
        "credential_assignment",
        re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|auth[_-]?token|client[_-]?secret)\s*([:=])\s*[A-Za-z0-9._/+-]{8,}"),
        r"\1\2[REDACTED:credential]",
    ),
]

PII_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("macos_home_path", re.compile(r"/Users/[^/\s\"']+"), "<HOME>"),
    ("linux_home_path", re.compile(r"/home/[^/\s\"']+"), "<HOME>"),
    ("windows_home_path", re.compile(r"[A-Za-z]:\\Users\\[^\\\s\"']+"), "<HOME>"),
    ("email_address", re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "<EMAIL_REDACTED>"),
    (
        "lan_ipv4",
        re.compile(r"\b(?:10\.\d{1,3}\.\d{1,3}\.\d{1,3}|192\.168\.\d{1,3}\.\d{1,3}|172\.(?:1[6-9]|2\d|3[01])\.\d{1,3}\.\d{1,3})\b"),
        "<LAN_IP>",
    ),
]

MAX_LOG_TAIL_LINES = 200
MAX_LOG_BYTES = 128 * 1024


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass
class ScrubReport:
    text: str
    counts: dict[str, int] = field(default_factory=dict)


def scrub_text(raw: str, *, extra_usernames: tuple[str, ...] = ()) -> ScrubReport:
    """Scrub secrets, URL creds, JWTs, home paths, emails, and private LAN IPs."""
    assignment = credential_fields.FIELD.search(raw)
    # A credential field can contain a multiline or escaped value. Keep the
    # preceding text and omit the ambiguous suffix without parsing it.
    out = raw[:assignment.start()] if assignment else raw
    counts: dict[str, int] = {}

    for name, pat, repl in (*SECRET_RULES, *PII_RULES):
        out, n = pat.subn(repl, out)
        if n > 0:
            counts[name] = counts.get(name, 0) + n

    for uname in extra_usernames:
        if uname and len(uname) >= 3:
            pat = re.compile(rf"\b{re.escape(uname)}\b")
            out, n = pat.subn("<USER>", out)
            if n > 0:
                counts["username"] = counts.get("username", 0) + n

    if assignment:
        counts["credential_field"] = 1
        out += credential_fields.MARKER
    return ScrubReport(text=out, counts=counts)


def _merge_counts(dst: dict[str, int], src: dict[str, int]) -> None:
    for k, v in src.items():
        dst[k] = dst.get(k, 0) + v


def _safe_workspace_diagnostics(ws_dir: Path) -> tuple[dict[str, Any], list[str]]:
    """Collect structural counts only — NEVER reads or copies user memory text."""
    excluded_private: list[str] = []
    meta_fp = ws_dir / ".aikb" / "workspace.json"
    grants_fp = ws_dir / ".aikb" / "grants.json"

    ws_meta: dict[str, Any] = {}
    if meta_fp.is_file():
        raw = json.loads(meta_fp.read_text(encoding="utf-8"))
        ws_meta = {
            "workspace_id": raw.get("workspace_id"),
            "format_version": raw.get("format_version"),
            "app_version": raw.get("app_version"),
            "capture_paused": bool(raw.get("capture_paused", False)),
        }

    grants_summary: dict[str, Any] = {}
    if grants_fp.is_file():
        raw_g = json.loads(grants_fp.read_text(encoding="utf-8"))
        for aid, g in sorted(raw_g.get("assistants", {}).items()):
            if credential_fields.FIELD.search(f"{aid}:") or any(pat.search(aid) for _, pat, _ in (*SECRET_RULES, *PII_RULES)):
                continue
            grants_summary[aid] = {
                "mode": g.get("mode", "none"),
                "domains": g.get("domains", []),
                "paused": bool(g.get("paused", False)),
            }

    domain_file_counts = {"personal": 0, "work": 0}
    receipt_count = 0
    for fp in sorted(ws_dir.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(ws_dir).as_posix()
        if rel.startswith("personal/") and fp.suffix == ".md":
            domain_file_counts["personal"] += 1
            excluded_private.append(rel)
        elif rel.startswith("work/") and fp.suffix == ".md":
            domain_file_counts["work"] += 1
            excluded_private.append(rel)
        elif rel.startswith("_history/imports/decisions/") and fp.suffix == ".md":
            receipt_count += 1
            excluded_private.append(rel)
        elif rel.startswith(".git/"):
            continue
        elif not rel.startswith(".aikb/"):
            excluded_private.append(rel)

    return (
        {
            "workspace": ws_meta,
            "domain_markdown_counts": domain_file_counts,
            "portable_receipt_count": receipt_count,
            "assistant_grants_summary": grants_summary,
        },
        excluded_private,
    )


def preview_support_bundle(
    ws_dir: Path,
    *,
    log_files: list[Path] | None = None,
    runtime_info: dict[str, Any] | None = None,
    extra_usernames: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Build an in-memory reviewable redacted support bundle BEFORE writing to disk."""
    ws_dir = ws_dir.expanduser().resolve()
    diag, excluded_private = _safe_workspace_diagnostics(ws_dir)
    total_counts: dict[str, int] = {}

    env_summary = {
        "os": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "display_wayland": bool(os.environ.get("WAYLAND_DISPLAY")),
        "display_x11": bool(os.environ.get("DISPLAY")),
        "xdg_session_type": os.environ.get("XDG_SESSION_TYPE") or None,
    }
    if runtime_info:
        # Retain parseable diagnostics; opaque runtime data can carry nested or
        # multiline credentials. Withhold the entire optional field when detected.
        if credential_fields.contains(runtime_info):
            env_summary["runtime_preflight"] = credential_fields.MARKER
            total_counts["credential_field"] = 1
        else:
            env_summary["runtime_preflight"] = runtime_info

    files: dict[str, str] = {}
    diag_json = json.dumps(
        {
            "format": "aikb.support-bundle/1",
            "generated_at": _utc_now(),
            "environment": env_summary,
            "diagnostics": diag,
            "excluded_private_file_count": len(excluded_private),
            "notice": "User memory files, pending staging, credentials, and raw home paths are excluded or redacted.",
        },
        indent=2,
    ) + "\n"
    if credential_fields.contains(diag) or credential_fields.FIELD.search(diag_json):
        # Some metadata comes from the workspace. If it contains a credential,
        # omit the opaque diagnostic data while keeping valid JSON.
        diag_json = json.dumps({"format": "aikb.support-bundle/1", "notice": credential_fields.MARKER}) + "\n"
        total_counts["credential_field"] = total_counts.get("credential_field", 0) + 1
    diag_scrubbed = scrub_text(diag_json, extra_usernames=extra_usernames)
    _merge_counts(total_counts, diag_scrubbed.counts)
    files["diagnostics.json"] = diag_scrubbed.text

    for idx, lf in enumerate(log_files or [], start=1):
        lp = Path(lf).expanduser().resolve()
        if any(tuple(p.lower() for p in path.parts[i:i + 2]) == ("_runtime", "meld")
               for path in (Path(lf).absolute(), lp) for i in range(len(path.parts) - 1)):
            continue
        if not lp.is_file():
            continue
        with lp.open("rb") as handle:
            raw_bytes = handle.read(MAX_LOG_BYTES + 1)
        if len(raw_bytes) > MAX_LOG_BYTES:
            # An earlier field or private-key opener could govern all later
            # lines. Without the full bounded context, include no log bytes.
            scrubbed = ScrubReport("[REDACTED:log_context_unavailable]\n", {"log_context_unavailable": 1})
        else:
            raw = raw_bytes.decode("utf-8", errors="replace")
            original_lines = raw.splitlines(keepends=True)
            tail_start = sum(map(len, original_lines[:-MAX_LOG_TAIL_LINES]))
            markers = [m.start() for rule in (credential_fields.FIELD, credential_fields.PRIVATE_KEY) if (m := rule.search(raw))]
            if markers and min(markers) < tail_start:
                scrubbed = ScrubReport(credential_fields.MARKER + "\n", {"credential_field": 1})
            else:
                # Select the original tail before mutating its content. Redaction
                # must never move older records into the exported window.
                tail = "\n".join(raw[tail_start:].splitlines()) + "\n"
                scrubbed = scrub_text(tail, extra_usernames=extra_usernames)
        _merge_counts(total_counts, scrubbed.counts)
        if credential_fields.contains(lp.name) or any(pat.search(lp.name) for _, pat, _ in (*SECRET_RULES, *PII_RULES)):
            safe_name = "redacted-name.log"
            total_counts["log_name"] = total_counts.get("log_name", 0) + 1
        else:
            safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", lp.name)
        files[f"logs/{idx:02d}-{safe_name}"] = scrubbed.text

    manifest = {
        "format": "aikb.support-manifest/1",
        "generated_at": _utc_now(),
        "included_files": [
            {
                "name": name,
                "bytes": len(content.encode("utf-8")),
                "sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
            }
            for name, content in sorted(files.items())
        ],
        "redaction_counts": total_counts,
        "excluded_private_file_count": len(excluded_private),
    }
    files["manifest.json"] = json.dumps(manifest, indent=2) + "\n"

    return {
        "status": "ok",
        "manifest": manifest,
        "files": files,
    }


def export_support_bundle(
    ws_dir: Path,
    dest_archive: Path,
    *,
    log_files: list[Path] | None = None,
    runtime_info: dict[str, Any] | None = None,
    extra_usernames: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Write the redacted support bundle `.tar.gz` and immediately run post-export verification."""
    preview = preview_support_bundle(
        ws_dir,
        log_files=log_files,
        runtime_info=runtime_info,
        extra_usernames=extra_usernames,
    )
    dest_archive = dest_archive.expanduser().resolve()
    dest_archive.parent.mkdir(parents=True, exist_ok=True)

    with tarfile.open(dest_archive, "w:gz") as tf:
        for name, content in sorted(preview["files"].items()):
            data = content.encode("utf-8")
            ti = tarfile.TarInfo(name=name)
            ti.size = len(data)
            ti.mode = 0o644
            tf.addfile(ti, io.BytesIO(data))

    audit = verify_support_bundle(dest_archive)
    return {
        "status": "ok" if audit["safe_to_share"] else "unsafe",
        "archive_path": str(dest_archive),
        "archive_bytes": dest_archive.stat().st_size,
        "archive_sha256": hashlib.sha256(dest_archive.read_bytes()).hexdigest(),
        "redaction_counts": preview["manifest"]["redaction_counts"],
        "excluded_private_file_count": preview["manifest"]["excluded_private_file_count"],
        "audit": audit,
    }


def verify_support_bundle(
    archive_path: Path,
    *,
    must_not_contain: list[str] | None = None,
) -> dict[str, Any]:
    """Independently audit every member inside an exported support `.tar.gz` for leaks and tampering."""
    findings: list[dict[str, str]] = []
    member_names: list[str] = []
    member_hashes: dict[str, str] = {}
    manifest_data: dict[str, Any] | None = None

    with tarfile.open(archive_path, "r:gz") as tf:
        for member in tf.getmembers():
            raw_name = member.name
            if credential_fields.contains(raw_name) or any(pat.search(raw_name) for _, pat, _ in (*SECRET_RULES, *PII_RULES)):
                findings.append({"file": "<redacted member>", "kind": "unredacted_sensitive_member_name"})
                continue
            norm_name = re.sub(r"^(?:\./)+", "", raw_name)
            m_parts = Path(raw_name).parts
            if raw_name.startswith("/") or ".." in m_parts:
                findings.append({"file": raw_name, "kind": "unsafe_path_traversal"})
                continue
            if member.issym() or member.islnk() or not (member.isfile() or member.isdir()):
                findings.append({"file": raw_name, "kind": "unsafe_non_regular_member"})
                continue
            if not member.isfile():
                continue
            member_names.append(norm_name)
            # Fail if any private user directory slipped in (even with leading ./)
            if norm_name.startswith(("personal/", "work/", "_history/", ".git/", "staging/")):
                findings.append({"file": norm_name, "kind": "forbidden_private_file"})
                continue
            fh = tf.extractfile(member)
            if fh is None:
                continue
            raw_bytes = fh.read()
            member_hashes[norm_name] = hashlib.sha256(raw_bytes).hexdigest()
            text = raw_bytes.decode("utf-8", errors="replace")
            if norm_name == "manifest.json":
                try:
                    manifest_data = json.loads(text)
                except ValueError:
                    findings.append({"file": norm_name, "kind": "corrupt_manifest"})
            if credential_fields.FIELD.search(text):
                findings.append({"file": norm_name, "kind": "unredacted_credential_field"})
            for name, pat, _ in (*SECRET_RULES, *PII_RULES):
                if pat.search(text):
                    findings.append({"file": norm_name, "kind": f"unredacted_{name}"})
            for canary in must_not_contain or []:
                if canary and canary in text:
                    findings.append({"file": norm_name, "kind": "canary_leak"})

    if manifest_data is None:
        findings.append({"file": "manifest.json", "kind": "missing_manifest"})
    else:
        expected = {
            entry["name"]: entry["sha256"]
            for entry in manifest_data.get("included_files", [])
            if isinstance(entry, dict) and "name" in entry and "sha256" in entry
        }
        for name, digest in member_hashes.items():
            if name == "manifest.json":
                continue
            if name not in expected:
                findings.append({"file": name, "kind": "unlisted_archive_member"})
            elif expected[name] != digest:
                findings.append({"file": name, "kind": "manifest_checksum_mismatch"})
        for name in expected:
            if name not in member_hashes:
                findings.append({"file": name, "kind": "missing_manifest_member"})

    return {
        "safe_to_share": len(findings) == 0,
        "members_audited": len(member_names),
        "findings": findings,
    }
