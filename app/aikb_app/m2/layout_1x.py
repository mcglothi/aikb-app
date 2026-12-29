"""Real-layout synthetic AIKB 1.x Git workspace factory and integrity fingerprinting."""

from __future__ import annotations

import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path
from typing import Any

DEFAULT_MANAGED_RULES_V1 = (
    "# AIKB Managed Core Rules (v1)\n\n"
    "- Keep local Markdown canonical.\n"
    "- Never expose secrets in commits.\n"
)


def _git(cwd: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Morgan Lee",
        "GIT_AUTHOR_EMAIL": "morgan@example.invalid",
        "GIT_COMMITTER_NAME": "Morgan Lee",
        "GIT_COMMITTER_EMAIL": "morgan@example.invalid",
    }
    cp = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return cp.stdout.strip()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def create_synthetic_1x_workspace(
    ws_dir: Path,
    *,
    bare_origin: Path | None = None,
    bare_upstream: Path | None = None,
    format_version: int = 1,
    dirty_managed: bool = False,
    uncommitted_user_edit: bool = True,
    workspace_id: str = "ws-legacy-1x-42",
) -> dict[str, Any]:
    """Build a realistic synthetic AIKB 1.x Git checkout with custom hooks, branches,
    remotes, user instructions, and personal/work notes.
    """
    ws_dir.mkdir(parents=True, exist_ok=True)
    _git(ws_dir, "init", "-b", "main")
    _git(ws_dir, "config", "user.name", "Morgan Lee")
    _git(ws_dir, "config", "user.email", "morgan@example.invalid")

    # Core 1.x files matching real AIKB repository structure
    files = {
        "AGENTS.md": "# Custom User Agent Instructions\n\nAlways keep my personal notes untouched.\n",
        "CLAUDE.md": "# Local Claude Overrides\n\nUse metric units in recipes.\n",
        "_index.md": "# AIKB Index\n\n- personal/recipes.md\n- work/project-alpha.md\n",
        "_state.yaml": "format: 1\nlast_sync: 2026-12-18T10:00:00Z\n",
        "_agents/custom-workflow.md": "# My Custom Agent Workflow\n\nDo not overwrite during upgrade.\n",
        "personal/recipes.md": "# Recipes\n\n- Use metric measurements in recipes (café notes).\n",
        "work/project-alpha.md": "# Project Alpha\n\n- Prefer pytest over unittest.\n",
        ".aikb/workspace.json": json.dumps(
            {
                "workspace_id": workspace_id,
                "app_version": f"{format_version}.0-legacy" if format_version == 1 else f"{format_version}.0-demo",
                "format_version": format_version,
                "guidance_level": 2,
                "custom_setting": "keep-me-1x",
                "hook": "user-managed",
            },
            indent=2,
        ) + "\n",
        ".aikb/managed/core-rules.md": (
            DEFAULT_MANAGED_RULES_V1 + "\n- User local custom rule: never drop this line.\n"
            if dirty_managed
            else DEFAULT_MANAGED_RULES_V1
        ),
    }

    for rel, content in files.items():
        fp = ws_dir / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")

    # Add a custom executable Git hook
    hook_path = ws_dir / ".git" / "hooks" / "pre-commit"
    hook_path.write_text(
        "#!/usr/bin/env bash\n# User custom AIKB pre-commit hook\nexit 0\n",
        encoding="utf-8",
    )
    hook_path.chmod(hook_path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)

    _git(ws_dir, "add", ".")
    _git(ws_dir, "commit", "-m", "Initial synthetic AIKB 1.x workspace")

    # Create a custom second branch that must be preserved untouched
    _git(ws_dir, "branch", "personal-notes")

    # Attach optional bare origin and upstream remotes (pushed initially so we can verify zero writes during migration)
    origin_refs_before = ""
    if bare_origin is not None:
        bare_origin.mkdir(parents=True, exist_ok=True)
        _git(bare_origin, "init", "--bare")
        _git(ws_dir, "remote", "add", "origin", str(bare_origin))
        _git(ws_dir, "push", "-u", "origin", "main")
        origin_refs_before = _git(bare_origin, "show-ref")

    if bare_upstream is not None:
        bare_upstream.mkdir(parents=True, exist_ok=True)
        _git(bare_upstream, "init", "--bare")
        _git(ws_dir, "remote", "add", "upstream", str(bare_upstream))

    # Optional uncommitted user edit in a personal note (must survive migration & rollback!)
    if uncommitted_user_edit:
        (ws_dir / "personal" / "recipes.md").write_text(
            "# Recipes\n\n- Use metric measurements in recipes (café notes).\n- Uncommitted draft note: sourdough hydration 72%.\n",
            encoding="utf-8",
        )

    return {
        "workspace_dir": str(ws_dir),
        "workspace_id": workspace_id,
        "format_version": format_version,
        "origin_refs_before": origin_refs_before,
    }


def capture_workspace_fingerprint(ws_dir: Path) -> dict[str, Any]:
    """Capture exact SHA-256 digests of user files, custom hooks, Git branches, and remotes."""
    user_files: dict[str, str] = {}
    for fp in sorted(ws_dir.rglob("*")):
        if not fp.is_file():
            continue
        rel = fp.relative_to(ws_dir).as_posix()
        if rel.startswith(".git/"):
            continue
        user_files[rel] = sha256_file(fp)

    hooks: dict[str, dict[str, Any]] = {}
    hooks_dir = ws_dir / ".git" / "hooks"
    if hooks_dir.is_dir():
        for hp in sorted(hooks_dir.iterdir()):
            if hp.is_file() and not hp.name.endswith(".sample"):
                hooks[hp.name] = {
                    "sha256": sha256_file(hp),
                    "executable": os.access(hp, os.X_OK),
                }

    branches: list[str] = []
    remotes: dict[str, list[str]] = {}
    if (ws_dir / ".git").exists():
        branches = [
            ln.lstrip("* ").strip()
            for ln in _git(ws_dir, "branch", "--list").splitlines()
            if ln.strip()
        ]
        for ln in _git(ws_dir, "remote", "-v").splitlines():
            parts = ln.split()
            if len(parts) >= 3:
                remotes.setdefault(parts[0], []).append(f"{parts[1]} {parts[2]}")

    return {
        "files": user_files,
        "hooks": hooks,
        "branches": sorted(branches),
        "remotes": {k: sorted(v) for k, v in sorted(remotes.items())},
    }
