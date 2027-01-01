"""Explicit sync of reviewed, already committed workspace changes."""

from __future__ import annotations

import os
import json
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from aikb_app import device_grants, filelock, legacy_markdown, memory_store, platform_dirs, record_sync, remote_privacy
from aikb_app.m3 import sync_and_restore as transport


def _git(root: Path, *args: str, input_text: str | None = None) -> subprocess.CompletedProcess:
    executable = filelock.git_executable()
    if not executable:
        raise RuntimeError("Git is unavailable")
    env = {**{k: v for k, v in os.environ.items() if k not in device_grants._ELSEWHERE}, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "Never"}
    if record_sync.background_git.get():
        done = record_sync._Repo(root).run(*args, data=input_text.encode() if input_text else None, timeout=30)
        return subprocess.CompletedProcess(done.args, done.returncode, os.fsdecode(done.stdout), os.fsdecode(done.stderr))
    return subprocess.run([executable, *args], cwd=root, capture_output=True,
                          text=True, input=input_text, env=env, timeout=30)


def _embedded_credentials(url: str) -> bool:
    parsed = urlsplit(url)
    if parsed.password is not None:
        return True
    if url.lower().startswith(("https://", "http://")):
        return parsed.username is not None or parsed.password is not None or bool(parsed.query or parsed.fragment)
    return False


def _credential(root: Path, url: str, username: str | None = None) -> str | None:
    """Use an already configured Git credential helper without logging its response."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or _embedded_credentials(url):
        return None
    try:
        who = f"username={username}\n" if username else ""
        result = _git(root, "credential", "fill", input_text=f"protocol=https\nhost={parsed.netloc}\npath={parsed.path.lstrip('/')}\n{who}\n")
        if result.returncode == 0:
            fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
            return fields.get("password")
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def _visibility(root: Path, url: str) -> str:
    return _privacy(root, url)[0]


def _privacy(root: Path, url: str) -> tuple[str, str | None]:
    return remote_privacy.look(url, lambda address: _credential(root, address))


def _ready(root: Path, remote: str) -> dict | None:
    setup = platform_dirs.git_setup()
    if not setup["available"]:
        return {"status": "git_missing", "message": setup["guidance"], "pushed": False}
    if not (root / ".git").exists():
        return {"status": "no_git_repo", "message": "This AIKB is only on this computer. Connect a private repository first.", "pushed": False}
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._/-]*", remote):
        return {"status": "invalid_remote", "message": "Enter an existing Git remote name.", "pushed": False}
    try:
        fetch = _git(root, "remote", "get-url", "--all", remote)
        push = _git(root, "remote", "get-url", "--push", "--all", remote)
        if fetch.returncode or push.returncode or not push.stdout.strip():
            return {"status": "no_remote", "message": "This AIKB is not connected to a repository yet. Connect a private one first.", "pushed": False}
        if any(_embedded_credentials(url) for url in (fetch.stdout + push.stdout).splitlines()):
            return {"status": "unsafe_remote_credentials", "message": "The address of your repository has a password or key in it. Use the address without it, and sign in instead.", "pushed": False}
        problem = device_grants.git_problem(root, fresh=True)
        if problem == device_grants.NOT_IGNORED:  # as in every 1.x folder, which nothing has prepared yet
            problem = device_grants.ensure_local_exclusion(root)
        if problem:
            return {"status": "device_grants_in_git", "message": problem, "pushed": False}
    except (OSError, subprocess.SubprocessError, ValueError):
        return {"status": "git_unavailable", "message": "AIKB could not check your repository. Check your connection and its address.", "pushed": False}
    return None


def check_safety(root: Path, remote: str = "origin", *, resolver=None) -> dict:
    problem = _ready(root, remote)
    if problem:
        return problem
    try:
        groups = {}

        def ask(url):
            answer, group = _privacy(root, url)
            if group:
                groups[remote_privacy.key(url)] = group
            return answer
        found = transport.evaluate_push_safety(root, remote, visibility_resolver=resolver or ask)
        if found["allowed"] and groups:
            (repository, group), = groups.items()
            agreed = platform_dirs.load_config().get("shared_repositories") or {}
            if agreed.get(repository) == group:
                found.update(shared_with=group, warning=remote_privacy.WORDS["shared"].format(owner=group))
            else:  # a team may well share one AIKB, so this is a question and not a refusal
                found.update(allowed=False, reasons=["organization_not_confirmed"], organization=group,
                             message=remote_privacy.WORDS["organization"].format(owner=group))
        for url, answer in found.get("visibilities", {}).items():
            if answer not in ("private", "public-template"):
                found.setdefault("message", remote_privacy.explain(url, answer))
        why = " ".join(found.get("reasons", []))
        if "message" not in found and "multiple_push" in why:
            found["message"] = "This remote uploads to more than one place, so AIKB does not upload to it."
        elif "message" not in found and "cloud_sync" in why:
            found["message"] = ("AIKB's folder may be inside a folder that a cloud service copies, such as OneDrive or iCloud. That can damage "
                                "a Git repository, so AIKB does not upload from it. Move the folder out, then open it from its new place.")
        return found
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError):
        return {"status": "visibility_unknown", "allowed": False, "message": "AIKB could not check who can read your repository."}


def agree_to_share(root: Path, organization: str, remote: str = "origin") -> dict:
    """The person says that this AIKB is meant to be shared with the organization. Kept on this computer only."""
    found = check_safety(root, remote)
    if not organization or found.get("organization") != organization:
        return {"status": "changed", "message": "The repository changed since you looked. Check again."}
    with platform_dirs.edit_config() as config:
        known = config.get("shared_repositories")
        config["shared_repositories"] = {**(known if isinstance(known, dict) else {}), remote_privacy.key(found["urls"][0]): organization}
    return {"status": "ok"}


def forget_share(url: str) -> None:
    with platform_dirs.edit_config() as config:
        known = config.get("shared_repositories")
        if isinstance(known, dict):
            known.pop(remote_privacy.key(url), None)


def sync(root: Path, remote: str = "origin", *, push: bool = False, legacy_clients_ready: bool = False, resolver=None, keep_both: bool = False, automatic=None) -> dict:
    problem = _ready(root, remote)
    if problem:
        return problem
    if memory_store.is_format3(root):
        return record_sync.sync(root, remote, push=push, safety=lambda: check_safety(root, remote, resolver=resolver),
                                keep_both=keep_both, automatic=automatic)
    if automatic:
        return {"status": "upgrade_required"}
    try:
        platform_dirs.require_save(root)
    except platform_dirs.MissingWorkspace as exc:
        return {"status": "error", "message": str(exc), "pushed": False}
    try:
        meta = json.loads((root / ".aikb" / "workspace.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"status": "unknown_workspace_format", "message": "Sync requires a readable workspace format marker.", "pushed": False}
    if legacy_markdown.is_migrated(meta) and legacy_clients_ready is not True:
        return {"status": "legacy_clients_unverified", "message": "Before syncing a migrated workspace, confirm every 1.x client is guarded, upgraded, or retired. Reconnect assistants using the 2.0 connector.", "pushed": False}
    try:
        status = _git(root, "status", "--porcelain")
        branch = _git(root, "symbolic-ref", "--short", "HEAD")
        if status.returncode or branch.returncode:
            return {"status": "git_unavailable", "message": "Use a checked-out branch to sync.", "pushed": False}
        if status.stdout.strip():
            return {"status": "uncommitted_changes", "message": "Review and commit the intended workspace changes in Git first. AIKB will not stage or upload unreviewed files.", "pushed": False}
        result = transport.sync_workspace_with_remote(root, remote_name=remote, branch=branch.stdout.strip(),
                                                     auto_push=push, visibility_resolver=resolver or (lambda u: _visibility(root, u)),
                                                     allow_migration_publish=legacy_clients_ready is True and legacy_markdown.is_migrated(meta))
        # Git diagnostics are untrusted and may contain credentials supplied by a helper.
        result.pop("stderr", None)
        return result
    except (OSError, subprocess.SubprocessError, ValueError, RuntimeError):
        return {"status": "git_unavailable", "message": "Git sync could not complete. Check authentication, branch and remote configuration.", "pushed": False}
