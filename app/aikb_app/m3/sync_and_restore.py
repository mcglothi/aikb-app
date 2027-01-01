"""Milestone 3 portable cross-OS backup/restore, provider-neutral Git transport,
effective push-target privacy guards, and non-destructive offline conflict handling.

Reuses Milestone 1's `AikbM1Service` portable history (`aikb.history/1`) and
never copies local credentials, staging files, or databases across devices.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import quote, urlparse

from aikb_app import filelock, legacy_markdown
from aikb_app.m1.service import AikbM1Service

PUBLIC_TEMPLATE_HINTS = (
    "ai-knowledge-base-template",
    "public-template",
    "github.com/aikb/template",
)

CLOUD_SYNC_PATH_MARKERS = (
    "dropbox",
    "onedrive",
    "google drive",
    "googledrive",
    "icloud",
    "mobile documents",
    "box sync",
)

CLOUD_SYNC_HIDDEN_MARKERS = (
    ".dropbox",
    ".dropbox.attr",
    ".icloud",
    ".syncthing",
    ".stfolder",
)


def _detect_cloud_sync_for_repo(ws_dir: Path, *, inconclusive: bool = False) -> tuple[str | None, bool]:
    if inconclusive:
        return "unknown", True
    try:
        resolved = ws_dir.expanduser().resolve()
        low = str(resolved).lower()
        for marker in CLOUD_SYNC_PATH_MARKERS:
            if marker in low:
                return marker, False
        for check_dir in (resolved, resolved.parent):
            if check_dir.is_dir():
                for hidden in CLOUD_SYNC_HIDDEN_MARKERS:
                    if (check_dir / hidden).exists():
                        return hidden.lstrip("."), False
        shutil.disk_usage(resolved if resolved.exists() else resolved.parent)
    except OSError:
        return "unknown", True
    return None, False


def _utc_now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _git(
    cwd: Path,
    *args: str,
    check: bool = True,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {
        **os.environ,
    }
    if extra_env:
        env.update(extra_env)
    from aikb_app import filelock, record_sync
    if record_sync.background_git.get():
        done = record_sync._Repo(cwd).run(*args, env=extra_env or {})
        if check:
            done.check_returncode()
        return subprocess.CompletedProcess(done.args, done.returncode, os.fsdecode(done.stdout), os.fsdecode(done.stderr))
    git = filelock.git_executable()
    if not git:
        raise RuntimeError("Git isn't installed on this computer, so AIKB can't sync with a Git remote yet.")
    if not extra_env or "GIT_AUTHOR_EMAIL" not in extra_env:
        has_identity = subprocess.run([git, "config", "user.email"], cwd=str(cwd), capture_output=True,
                                      text=True, env=env, check=False).stdout.strip()
        if not has_identity and not os.environ.get("GIT_AUTHOR_EMAIL"):
            # Fresh git with no name/email: sync's merge commits would fail with "Please tell me who you are".
            env.update({"GIT_AUTHOR_NAME": "AIKB", "GIT_AUTHOR_EMAIL": "aikb@localhost.invalid",
                        "GIT_COMMITTER_NAME": "AIKB", "GIT_COMMITTER_EMAIL": "aikb@localhost.invalid"})
    return subprocess.run(
        [git, *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
        check=check,
    )


# ---------------- Portable Backup & Cross-OS Restore ----------------


def export_portable_backup(
    ws_dir: Path,
    archive_path: Path,
    *,
    simulated_free_bytes: int | None = None,
) -> dict[str, Any]:
    """Export ONLY portable knowledge + aikb.history/1 receipts + workspace identity.

    Explicitly excludes `.aikb/grants.json` (device-local assistant grants),
    credentials, SQLite DBs, `.git/`, and any staging directory.
    """
    ws_dir = ws_dir.expanduser().resolve()
    archive_path = archive_path.expanduser().resolve()
    archive_path.parent.mkdir(parents=True, exist_ok=True)

    meta_fp = ws_dir / ".aikb" / "workspace.json"
    if not meta_fp.is_file():
        raise FileNotFoundError("Workspace missing .aikb/workspace.json")
    ws_meta = json.loads(meta_fp.read_text(encoding="utf-8"))

    portable_files: dict[str, str] = {}
    excluded: list[str] = []

    with tempfile.TemporaryDirectory(prefix="aikb-m3-export-") as td:
        td_path = Path(td)
        # Sanitized portable workspace metadata (no local paths or device grants)
        portable_meta = {
            "format": ws_meta.get("format", "aikb.workspace/2"),
            "workspace_id": ws_meta["workspace_id"],
            "format_version": ws_meta.get("format_version", 2),
            "exported_at": _utc_now(),
        }
        legacy_domains = set()
        if legacy_markdown.is_migrated(ws_meta):
            portable_meta["migrated_from_format"] = 1
            legacy_domains = set(legacy_markdown.available_domains(ws_dir, ws_meta))
        meta_out = td_path / ".aikb" / "workspace.json"
        meta_out.parent.mkdir(parents=True, exist_ok=True)
        meta_out.write_text(json.dumps(portable_meta, indent=2) + "\n", encoding="utf-8")
        portable_files[".aikb/workspace.json"] = _sha256_file(meta_out)

        for fp in sorted(ws_dir.rglob("*")):
            if not fp.is_file():
                continue
            rel = fp.relative_to(ws_dir).as_posix()
            if rel.startswith(".git/") or rel.startswith(".aikb/") or rel.endswith((".db", ".sqlite", ".sqlite3")):
                excluded.append(rel)
                continue
            is_managed = rel.startswith(("personal/", "work/", "_history/imports/decisions/")) and fp.suffix == ".md"
            is_legacy = bool(legacy_domains) and legacy_markdown.is_legacy_note(ws_dir, fp, legacy_domains)
            if (is_managed or is_legacy) and legacy_markdown.safe_path(ws_dir, fp):
                try:
                    raw_bytes = fp.read_bytes()
                except (PermissionError, OSError):
                    return {
                        "status": "error",
                        "error_code": "locked_or_unreadable_file",
                        "file": rel,
                        "message": f"Cannot read locked or inaccessible file '{rel}' during backup.",
                    }
                dest = td_path / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(raw_bytes)
                portable_files[rel] = _sha256_file(dest)
            else:
                excluded.append(rel)

        manifest = {
            "format": "aikb.portable-backup/1",
            "workspace_id": ws_meta["workspace_id"],
            "exported_at": _utc_now(),
            "files": portable_files,
            "excluded_device_local": sorted(excluded),
        }
        man_out = td_path / "portable-manifest.json"
        man_out.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

        total_bytes = sum(p.stat().st_size for p in td_path.rglob("*") if p.is_file())
        required_bytes = max(4 * total_bytes, 1_048_576)
        free_bytes = (
            simulated_free_bytes
            if simulated_free_bytes is not None
            else shutil.disk_usage(archive_path.parent).free
        )
        if free_bytes < required_bytes:
            return {
                "status": "blocked",
                "error_code": "insufficient_disk_space",
                "required_bytes": required_bytes,
                "available_bytes": free_bytes,
                "message": "Not enough free disk space to write a verified backup archive.",
            }

        tmp_arc = archive_path.with_name(f".{archive_path.name}.{uuid.uuid4().hex}.tmp")
        try:
            with tarfile.open(tmp_arc, "w:gz") as tf:
                for item in sorted(td_path.rglob("*")):
                    tf.add(item, arcname=item.relative_to(td_path).as_posix(), recursive=False)
            with tmp_arc.open("r+b") as fh:
                os.fsync(fh.fileno())
            os.replace(tmp_arc, archive_path)
        except OSError as exc:
            if tmp_arc.exists():
                try:
                    tmp_arc.unlink()
                except OSError:
                    pass
            return {
                "status": "error",
                "error_code": "backup_write_failed",
                "message": f"Failed to finalize backup archive: {exc}",
            }

    return {
        "status": "ok",
        "archive_path": str(archive_path),
        "archive_sha256": _sha256_file(archive_path),
        "workspace_id": ws_meta["workspace_id"],
        "file_count": len(portable_files),
        "excluded_count": len(excluded),
        "grants_excluded": ".aikb/grants.json" in excluded,
    }


def restore_portable_backup(
    archive_path: Path,
    dest_ws: Path,
    dest_staging: Path,
) -> dict[str, Any]:
    """Restore a portable backup into a clean destination folder on a second computer.

    - Never overwrites an occupied destination folder (prevents duplicate/clobbered workspaces).
    - Verifies every restored file SHA-256 against `portable-manifest.json`.
    - Initializes fresh default-DENY-ALL local assistant grants (requires local reauthorization).
    - Replays portable `_history/imports/decisions/*.md` with zero database.
    """
    archive_path = archive_path.expanduser().resolve()
    dest_ws = dest_ws.expanduser().resolve()
    dest_staging = dest_staging.expanduser().resolve()

    if dest_ws.exists() and any(dest_ws.iterdir()):
        return {
            "status": "error",
            "error_code": "destination_occupied",
            "message": "Destination folder is not empty; choose a clean folder so existing files are never overwritten.",
        }

    with tempfile.TemporaryDirectory(prefix="aikb-m3-restore-") as td:
        td_path = Path(td)
        try:
            with tarfile.open(archive_path, "r:gz") as tf:
                for member in tf.getmembers():
                    norm_name = re.sub(r"^(?:\./)+", "", member.name)
                    m_parts = Path(member.name).parts
                    if (
                        member.name.startswith("/")
                        or ".." in m_parts
                        or member.issym()
                        or member.islnk()
                        or not (member.isfile() or member.isdir())
                    ):
                        return {
                            "status": "error",
                            "error_code": "unsafe_archive_member",
                            "entry": member.name,
                            "message": f"Blocked unsafe archive member: {member.name}",
                        }
                    if norm_name == ".aikb/grants.json":
                        return {"status": "error", "error_code": "unsafe_device_grants_in_backup"}
                tf.extractall(td_path, filter="data")
        except (tarfile.TarError, OSError, EOFError) as exc:
            return {
                "status": "error",
                "error_code": "unsafe_archive_member",
                "message": f"Backup archive rejected during safe extraction: {exc}",
            }

        man_fp = td_path / "portable-manifest.json"
        if not man_fp.is_file():
            return {"status": "error", "error_code": "missing_manifest", "message": "Backup missing portable-manifest.json"}
        manifest = json.loads(man_fp.read_text(encoding="utf-8"))
        if manifest.get("format") != "aikb.portable-backup/1":
            return {"status": "error", "error_code": "unsupported_backup_format"}

        # Ensure archive did NOT sneak in device-local grants or credentials
        if (td_path / ".aikb" / "grants.json").exists():
            return {"status": "error", "error_code": "unsafe_device_grants_in_backup"}
        for rel in manifest.get("files", {}):
            if re.sub(r"^(?:\./)+", "", rel) == ".aikb/grants.json" or ".." in Path(rel).parts or rel.startswith("/"):
                return {"status": "error", "error_code": "path_traversal_blocked", "entry": rel}

        dest_ws.mkdir(parents=True, exist_ok=True)
        for rel, expected_sha in manifest["files"].items():
            src = (td_path / rel).resolve()
            if td_path.resolve() not in src.parents or not src.is_file():
                return {"status": "error", "error_code": "missing_or_unsafe_entry", "entry": rel}
            if _sha256_file(src) != expected_sha:
                return {"status": "error", "error_code": "checksum_mismatch", "entry": rel}
            dst = (dest_ws / rel).resolve()
            if dest_ws not in dst.parents:
                return {"status": "error", "error_code": "path_traversal_blocked", "entry": rel}
            dst.parent.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(src.read_bytes())

    # Initialize M1 service on second computer -> creates default DENY ALL local grants
    svc = AikbM1Service(dest_ws, dest_staging)
    replayed = svc.replay_history()
    grants = svc.get_grants()["assistants"]

    return {
        "status": "ok",
        "workspace_id": svc.workspace_id,
        "restored_files": len(manifest["files"]),
        "active_claim_count": len(replayed["active_claims"]),
        "rejected_revision_count": len(replayed["rejected_revisions"]),
        "receipt_count": len(replayed["receipts"]),
        "history_healthy": replayed["history_healthy"],
        "malformed_receipts": replayed["malformed_receipts"],
        "reauth_required": all(g.get("mode") == "none" for g in grants.values()),
        "grants": grants,
    }


# ---------------- Provider-Neutral Git Adapters & Remote Privacy Guards ----------------


@dataclass(frozen=True)
class ParsedRemote:
    provider: str
    transport: str  # "https" | "ssh" | "local"
    host: str
    port: int | None
    base_path: str
    repo_path: str  # supports nested groups e.g. "org/team/subteam/kb"
    raw_url: str


def parse_git_remote_url(url: str, *, declared_provider: str | None = None) -> ParsedRemote:
    """Parse HTTPS, SSH (scp-like or ssh://), or local bare repo URLs without assuming
    a single-level owner or hardcoded github.com host.
    """
    u = url.strip()
    if u.startswith("/") or u.startswith("file://"):
        path = u.removeprefix("file://")
        return ParsedRemote(
            provider=declared_provider or "custom-git",
            transport="local",
            host="localhost",
            port=None,
            base_path="",
            repo_path=path.rstrip("/").removesuffix(".git").lstrip("/"),
            raw_url=u,
        )

    # SCP-like SSH syntax: git@host:org/team/repo.git
    scp = re.match(r"^(?:[^@]+@)?([^:/]+):(.+)$", u)
    if scp and "://" not in u:
        host = scp.group(1).lower()
        repo = scp.group(2).strip("/").removesuffix(".git")
        prov = declared_provider or _infer_provider(host)
        return ParsedRemote(prov, "ssh", host, None, "", repo, u)

    parsed = urlparse(u)
    host = (parsed.hostname or "").lower()
    port = parsed.port
    scheme = (parsed.scheme or "https").lower()
    transport = "ssh" if scheme == "ssh" else "https"
    parts = [p for p in parsed.path.strip("/").split("/") if p]
    if parts:
        parts[-1] = parts[-1].removesuffix(".git")
    prov = declared_provider or _infer_provider(host)

    # Support custom base path on self-hosted Forgejo/Gitea/GitLab (e.g. /git/morgan/kb)
    base_path = ""
    repo_path = "/".join(parts)
    if prov in ("forgejo", "gitea") and len(parts) > 2:
        base_path = "/" + "/".join(parts[:-2])
        repo_path = "/".join(parts[-2:])

    return ParsedRemote(prov, transport, host, port, base_path, repo_path, u)


def _infer_provider(host: str) -> str:
    if host == "github.com":
        return "github"
    if host == "gitlab.com" or "gitlab" in host:
        return "gitlab"
    if "forgejo" in host:
        return "forgejo"
    if "gitea" in host:
        return "gitea"
    return "custom-git"


def verify_provider_adapter(provider: str, url: str) -> dict[str, Any]:
    """Independently verify provider adapter parsing & URL rules (GitHub, Forgejo, GitLab, Gitea, custom)."""
    pr = parse_git_remote_url(url, declared_provider=provider)
    errors: list[str] = []
    if not pr.repo_path:
        errors.append("missing_repo_path")
    if provider == "github" and pr.host != "github.com" and pr.transport != "local":
        errors.append("unexpected_github_host")
    if provider == "gitlab" and len(pr.repo_path.split("/")) < 2:
        errors.append("gitlab_requires_namespace_and_project")
    if provider in ("forgejo", "gitea") and len(pr.repo_path.split("/")) < 2:
        errors.append("self_hosted_requires_owner_and_repo")

    return {
        "provider": provider,
        "valid": len(errors) == 0,
        "errors": errors,
        "parsed": {
            "transport": pr.transport,
            "host": pr.host,
            "port": pr.port,
            "base_path": pr.base_path,
            "repo_path": pr.repo_path,
            "nested_group_depth": max(0, len(pr.repo_path.split("/")) - 1),
        },
    }


def resolve_effective_push_urls(repo_dir: Path, remote_name: str = "origin") -> list[str]:
    cp = _git(repo_dir, "remote", "get-url", "--push", "--all", remote_name, check=False)
    if cp.returncode != 0:
        return []
    return [ln.strip() for ln in cp.stdout.splitlines() if ln.strip()]


def evaluate_push_safety(
    repo_dir: Path,
    remote_name: str = "origin",
    *,
    visibility_resolver: Callable[[str], str] | None = None,
    cloud_sync_inconclusive: bool = False,
) -> dict[str, Any]:
    """Fail-closed push destination check.

    Blocks automatic upload when:
    - No push URL found
    - Multiple push destinations exist on the remote
    - Workspace is inside a cloud-synced folder or detection is inconclusive
    - Any effective push URL points to a public template
    - Effective visibility is 'public' or 'unknown' (or resolver fails)
    """
    urls = resolve_effective_push_urls(repo_dir, remote_name)
    if not urls:
        return {"allowed": False, "reason": "no_push_url", "reasons": ["no_push_url"], "urls": []}

    reasons: list[str] = []
    cloud_provider, cloud_inconc = _detect_cloud_sync_for_repo(
        repo_dir, inconclusive=cloud_sync_inconclusive
    )
    if cloud_inconc:
        reasons.append("cloud_sync_detection_inconclusive")
    elif cloud_provider is not None:
        reasons.append(f"cloud_sync_folder_detected:{cloud_provider}")

    visibilities: dict[str, str] = {}
    if len(urls) > 1:
        reasons.append("multiple_push_destinations_require_manual_review")

    for u in urls:
        if any(h in u.lower() for h in PUBLIC_TEMPLATE_HINTS):
            reasons.append(f"blocked_public_template:{u}")
            visibilities[u] = "public-template"
            continue
        vis = "unknown"
        if visibility_resolver is not None:
            try:
                vis = visibility_resolver(u)
            except Exception:
                vis = "unknown"
        visibilities[u] = vis
        if vis != "private":
            reasons.append(f"unsafe_visibility_{vis}:{u}")

    return {
        "allowed": len(reasons) == 0,
        "reasons": reasons,
        "urls": urls,
        "visibilities": visibilities,
    }


# ---------------- Real Two-Computer Git Sync & Non-Destructive Conflict Handling ----------------


def make_forgejo_visibility_resolver(
    token: str | None = None,
    *,
    timeout: float = 10.0,
) -> Callable[[str], str]:
    """Return a fail-closed visibility resolver for Forgejo / Gitea HTTP(S) remotes.

    Queries `<scheme>://<host>[:port][base_path]/api/v1/repos/<owner>/<repo>` and
    returns `'private'`, `'public'`, or `'unknown'` (never logs or echoes the token).
    """

    def _resolve(url: str) -> str:
        raw = url.strip()
        if not raw.startswith(("http://", "https://")):
            return "unknown"
        scheme = (urlparse(raw).scheme or "https").lower()
        pr = parse_git_remote_url(raw, declared_provider="forgejo")
        parts = [p for p in pr.repo_path.split("/") if p]
        if not pr.host or len(parts) < 2:
            return "unknown"
        owner, repo = quote(parts[-2], safe=""), quote(parts[-1], safe="")
        port_part = f":{pr.port}" if pr.port else ""
        base_part = pr.base_path.rstrip("/")
        api_url = f"{scheme}://{pr.host}{port_part}{base_part}/api/v1/repos/{owner}/{repo}"
        headers = {"Accept": "application/json", "User-Agent": "aikb-m3-sync/1"}
        if token:
            headers["Authorization"] = f"token {token}"
        req = urllib_request.Request(api_url, headers=headers, method="GET")
        try:
            with urllib_request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib_error.HTTPError, urllib_error.URLError, OSError, json.JSONDecodeError, ValueError):
            return "unknown"
        priv = data.get("private") if isinstance(data, dict) else None
        if priv is True:
            return "private"
        if priv is False:
            return "public"
        return "unknown"

    return _resolve


def make_github_visibility_resolver(
    token: str | None = None,
    *,
    timeout: float = 10.0,
) -> Callable[[str], str]:
    """Return a fail-closed visibility resolver for GitHub.com HTTPS/SSH remotes.

    Queries `https://api.github.com/repos/<owner>/<repo>` and returns `'private'`,
    `'public'`, or `'unknown'` (never logs or echoes the token).
    """

    def _resolve(url: str) -> str:
        pr = parse_git_remote_url(url.strip(), declared_provider="github")
        parts = [p for p in pr.repo_path.split("/") if p]
        if pr.host != "github.com" or len(parts) < 2:
            return "unknown"
        owner, repo = quote(parts[-2], safe=""), quote(parts[-1], safe="")
        api_url = f"https://api.github.com/repos/{owner}/{repo}"
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "aikb-m3-sync/1",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = urllib_request.Request(api_url, headers=headers, method="GET")
        try:
            with urllib_request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except (urllib_error.HTTPError, urllib_error.URLError, OSError, json.JSONDecodeError, ValueError):
            return "unknown"
        priv = data.get("private") if isinstance(data, dict) else None
        if priv is True:
            return "private"
        if priv is False:
            return "public"
        return "unknown"

    return _resolve


def sync_workspace_with_remote(
    ws_dir: Path,
    *,
    remote_name: str = "origin",
    branch: str = "main",
    visibility_resolver: Callable[[str], str] | None = None,
    auto_push: bool = True,
    extra_env: dict[str, str] | None = None,
    client_format: int | None = 2,
    cloud_sync_inconclusive: bool = False,
    allow_migration_publish: bool = False,
) -> dict[str, Any]:
    """Shared Git transport sync between two computers.

    Guarantees:
    - Fail-closed privacy check before ANY push (never uploads to public/unknown/template/multi-push).
    - Never uses `git push --force`.
    - Never writes raw Git `<<<<<<<` conflict markers into user Markdown files.
    - Blocks incompatible writes when remote format_version > client_format or client_format is unknown.
    - On diverged concurrent edits, preserves BOTH local Markdown and remote's conflicting copy
      under `.aikb/conflicts/<ts>/`, merges disjoint portable `_history/imports/decisions/*.md`
      receipts cleanly, and returns `status='conflict_preserved'` with zero silent upload.
    """
    ws_dir = ws_dir.expanduser().resolve()
    safety = evaluate_push_safety(
        ws_dir,
        remote_name,
        visibility_resolver=visibility_resolver,
        cloud_sync_inconclusive=cloud_sync_inconclusive,
    )
    if client_format is None:
        return {
            "status": "readonly_unknown_client",
            "message": "Unknown client/device version cannot be assumed compatible; sync writes blocked.",
            "pushed": False,
            "safety": safety,
        }

    # Fetch remote state first (read-only)
    fetch_cp = _git(ws_dir, "fetch", remote_name, branch, check=False, extra_env=extra_env)
    if fetch_cp.returncode != 0:
        return {
            "status": "offline_or_unreachable",
            "message": "Remote unreachable; local changes remain safely saved on this computer.",
            "safety": safety,
        }

    # An absent or older marker cannot demonstrate remote compatibility.
    marker = _git(ws_dir, "show", "FETCH_HEAD:.aikb/workspace.json", check=False)
    remote_fmt = None
    if marker.returncode == 0:
        try:
            remote_meta = json.loads(marker.stdout)
            remote_fmt = remote_meta.get("format_version")
            if remote_fmt is None and remote_meta.get("format") == "aikb.workspace/2":
                remote_fmt = 2
        except (ValueError, AttributeError):
            pass
    migration_publish = False
    if allow_migration_publish is True and auto_push is True and client_format == 2:
        # Explicitly publishing a verified migration to a private legacy remote is
        # necessary for its offline clients to learn the new format. Never merge
        # divergent legacy history or assume an arbitrary remote is an AIKB.
        legacy_remote = (type(remote_fmt) is int and remote_fmt == 1) or (marker.returncode != 0 and any(
            _git(ws_dir, "cat-file", "-e", f"FETCH_HEAD:{name}", check=False).returncode == 0
            for name in ("_index.md", "_state.yaml")
        ))
        if legacy_remote:
            local_marker = _git(ws_dir, "show", "HEAD:.aikb/workspace.json", check=False)
            try:
                migrated = local_marker.returncode == 0 and legacy_markdown.is_migrated(json.loads(local_marker.stdout))
            except (ValueError, AttributeError):
                migrated = False
            migration_publish = bool(migrated) and _git(ws_dir, "merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD", check=False).returncode == 0
    if (type(remote_fmt) is not int or remote_fmt != client_format) and not migration_publish:
        return {
            "status": "readonly_newer_format" if type(remote_fmt) is int and remote_fmt > client_format else "readonly_unverified_remote",
            "message": "The remote workspace has an incompatible or unknown format. Upgrade every device and verify the format marker before syncing.",
            "remote_format": remote_fmt, "client_format": client_format, "pushed": False, "safety": safety,
        }
    from aikb_app import device_grants
    def names(*args):
        listed = subprocess.run([filelock.git_executable(), *args], cwd=str(ws_dir), capture_output=True, check=False)
        return None if listed.returncode else [os.fsdecode(p) for p in listed.stdout.split(b"\0") if p]
    here, there = names("ls-files", "-z"), names("ls-tree", "-r", "-z", "--name-only", "FETCH_HEAD")
    # In any spelling: Git ignores this file here, so a merge would replace it without a word.
    if here is None or there is None or any(map(device_grants.is_grants, [*here, *there])):
        return {"status": "device_grants_in_git", "message": "Device grants cannot be synchronized. Review the local and remote Git indexes.", "pushed": False}

    local_head = _git(ws_dir, "rev-parse", "HEAD").stdout.strip()
    remote_head = _git(ws_dir, "rev-parse", "FETCH_HEAD").stdout.strip()

    if local_head == remote_head:
        return {"status": "up_to_date", "head": local_head, "pushed": False, "safety": safety}

    # Check ancestry: is remote ancestor of local (clean push), or local ancestor of remote (clean pull), or diverged?
    local_ahead = _git(ws_dir, "merge-base", "--is-ancestor", remote_head, local_head, check=False).returncode == 0
    remote_ahead = _git(ws_dir, "merge-base", "--is-ancestor", local_head, remote_head, check=False).returncode == 0

    if remote_ahead and not local_ahead:
        _git(ws_dir, "merge", "--ff-only", remote_head)
        return {"status": "pulled_ff", "head": remote_head, "pushed": False, "safety": safety}

    if local_ahead and not remote_ahead:
        if not safety["allowed"]:
            return {
                "status": "upload_blocked",
                "message": "Automatic upload suspended due to unsafe or unverified push destination.",
                "safety": safety,
                "pushed": False,
            }
        if not auto_push:
            return {"status": "ready_to_push", "pushed": False, "safety": safety}
        push_cp = _git(ws_dir, "push", remote_name, f"HEAD:{branch}", check=False, extra_env=extra_env)
        if push_cp.returncode != 0:
            return {"status": "push_rejected", "stderr": push_cp.stderr.strip(), "pushed": False, "safety": safety}
        return {"status": "pushed", "head": local_head, "pushed": True, "safety": safety}

    # DIVERGED: both computers made commits while offline!
    # Inspect changed files on each side relative to merge-base
    base_commit = _git(ws_dir, "merge-base", local_head, remote_head).stdout.strip()
    local_changed = set(_git(ws_dir, "diff", "--name-only", base_commit, local_head).stdout.splitlines())
    remote_changed = set(_git(ws_dir, "diff", "--name-only", base_commit, remote_head).stdout.splitlines())
    overlapping = sorted(local_changed & remote_changed)

    # Copy any NEW non-overlapping remote portable decision receipts so replay sees both sides' decisions!
    imported_remote_receipts: list[str] = []
    for rel in sorted(remote_changed - local_changed):
        if rel.startswith("_history/imports/decisions/") and rel.endswith(".md"):
            imported_remote_receipts.append(rel)
            if not overlapping:
                continue
            content = subprocess.run(
                [filelock.git_executable(), "show", f"{remote_head}:{rel}"],
                cwd=str(ws_dir),
                capture_output=True,
                check=True,
            ).stdout
            dest = ws_dir / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(content)

    if overlapping:
        # Preserve remote version of every conflicting file under .aikb/conflicts/<ts>/
        # NEVER overwrite local Markdown and NEVER write raw <<<<<<< conflict markers!
        conflict_dir = ws_dir / ".aikb" / "conflicts" / f"sync-{uuid.uuid4().hex[:8]}"
        preserved_remote: list[str] = []
        for rel in overlapping:
            remote_bytes = subprocess.run(
                [filelock.git_executable(), "show", f"{remote_head}:{rel}"],
                cwd=str(ws_dir),
                capture_output=True,
                check=True,
            ).stdout
            out_fp = conflict_dir / rel
            out_fp.parent.mkdir(parents=True, exist_ok=True)
            out_fp.write_bytes(remote_bytes)
            preserved_remote.append(rel)

        return {
            "status": "conflict_preserved",
            "message": (
                "Both computers changed the same file(s) while offline. Local Markdown was kept clean "
                "(zero raw merge markers), remote copies were preserved for review, and automatic upload was suspended."
            ),
            "overlapping_files": overlapping,
            "conflict_dir": str(conflict_dir),
            "imported_remote_receipts": imported_remote_receipts,
            "pushed": False,
            "safety": safety,
        }

    # Disjoint edits on both computers: safe merge without conflict markers
    _git(ws_dir, "merge", "--no-edit", remote_head)
    pushed = False
    if auto_push and safety["allowed"]:
        push_cp = _git(ws_dir, "push", remote_name, f"HEAD:{branch}", check=False, extra_env=extra_env)
        pushed = push_cp.returncode == 0
    return {
        "status": "merged_clean" if (pushed or not auto_push) else "merged_upload_blocked",
        "imported_remote_receipts": imported_remote_receipts,
        "pushed": pushed,
        "safety": safety,
    }
