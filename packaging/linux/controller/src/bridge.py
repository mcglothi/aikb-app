"""Narrow pywebview JS bridge exposing ONLY approved operations.

The browser UI has no shell, arbitrary file I/O, or network access through Python.
Every mutating call is validated by AikbBackend and bound to a current preview_id.
"""

from __future__ import annotations

import platform
from typing import Any

from .backend import AikbBackend


def detect_rendering_engine() -> dict[str, str]:
    """Report the selected pywebview rendering engine on the current OS."""
    system = platform.system()
    if system == "Darwin":
        return {
            "os": "macOS",
            "gui": "cocoa",
            "engine": "Apple WebKit (WKWebView via PyObjC)",
        }
    if system == "Windows":
        return {
            "os": "Windows",
            "gui": "edgechromium",
            "engine": "Microsoft Edge WebView2 (Chromium)",
        }
    return {
        "os": system,
        "gui": "gtk",
        "engine": "WebKit2GTK 4.1 (GTK3 primary; QtWebEngine fallback)",
    }


class AikbBridge:
    """Narrow API surface exposed to pywebview `js_api`."""

    def __init__(self, backend: AikbBackend, initial_case: str = "fresh") -> None:
        self._backend = backend
        self._initial_case = initial_case
        self._engine_info = detect_rendering_engine()

    # Approved contract operations
    def inspect(self, case_id: str, choices: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._backend.handle(
            {"operation": "inspect", "case_id": case_id, "choices": choices or {}}
        )

    def preview(self, case_id: str, choices: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._backend.handle(
            {"operation": "preview", "case_id": case_id, "choices": choices or {}}
        )

    def apply(
        self,
        case_id: str,
        choices: dict[str, Any] | None = None,
        preview_id: str | None = None,
    ) -> dict[str, Any]:
        return self._backend.handle(
            {
                "operation": "apply",
                "case_id": case_id,
                "choices": choices or {},
                "preview_id": preview_id,
            }
        )

    def verify(self, case_id: str, choices: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._backend.handle(
            {"operation": "verify", "case_id": case_id, "choices": choices or {}}
        )

    def restore(
        self,
        case_id: str,
        choices: dict[str, Any] | None = None,
        preview_id: str | None = None,
    ) -> dict[str, Any]:
        return self._backend.handle(
            {
                "operation": "restore",
                "case_id": case_id,
                "choices": choices or {},
                "preview_id": preview_id,
            }
        )

    def get_runtime_info(self) -> dict[str, Any]:
        """Return read-only runtime metadata (initial case, rendering engine, Python version)."""
        return {
            "initial_case": self._initial_case,
            "engine": self._engine_info,
            "python_version": platform.python_version(),
            "platform": platform.platform(),
            "machine": platform.machine(),
            "allowed_cases": sorted(self._backend.allowed_cases.keys()),
        }
