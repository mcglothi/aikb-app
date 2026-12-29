"""Shared WCAG 2.1 AA theme tokens (Dark, Light, High-Contrast) and contrast auditor."""

from __future__ import annotations

from typing import Any

THEMES: dict[str, dict[str, str]] = {
    "dark": {
        "bg": "#05080e",
        "surface": "#0b121c",
        "surface_active": "#10233a",
        "fg": "#f3f7ff",
        "fg_muted": "#afbed0",
        "accent": "#a1d6ff",
        "accent_hover": "#c2e4ff",
        "accent_fg": "#05080e",
        "border": "#55687f",
        "border_subtle": "#4d6076",
        "divider": "#27313e",
        "warn_bg": "#19130a",
        "warn_fg": "#ffdca8",
        "warn_border": "#8c6b36",
        "err_bg": "#1b0c0e",
        "err_fg": "#ffb4b4",
        "err_border": "#9a4444",
        "ok_bg": "#0b1a13",
        "ok_fg": "#b7f0cf",
        "ok_border": "#367a56",
    },
    "light": {
        "bg": "#f6f9fc",
        "surface": "#ffffff",
        "surface_active": "#e3f0fd",
        "fg": "#0b1420",
        "fg_muted": "#3a4c60",
        "accent": "#0a539c",
        "accent_hover": "#08417a",
        "accent_fg": "#ffffff",
        "border": "#5a6d82",
        "border_subtle": "#607388",
        "divider": "#c9d5e2",
        "warn_bg": "#fff7e6",
        "warn_fg": "#663c00",
        "warn_border": "#946200",
        "err_bg": "#fff0f0",
        "err_fg": "#8a151b",
        "err_border": "#b5262e",
        "ok_bg": "#edf9f2",
        "ok_fg": "#115434",
        "ok_border": "#1e754a",
    },
    "high-contrast-dark": {
        "bg": "#000000",
        "surface": "#080d14",
        "surface_active": "#102a47",
        "fg": "#ffffff",
        "fg_muted": "#d6e2f0",
        "accent": "#b8e1ff",
        "accent_hover": "#dff1ff",
        "accent_fg": "#000000",
        "border": "#9fb8d4",
        "border_subtle": "#8aa7c7",
        "divider": "#6c849f",
        "warn_bg": "#1a1100",
        "warn_fg": "#ffe5b4",
        "warn_border": "#ffb94a",
        "err_bg": "#240608",
        "err_fg": "#ffc7c7",
        "err_border": "#ff7878",
        "ok_bg": "#051f12",
        "ok_fg": "#ccf7de",
        "ok_border": "#5cd494",
    },
    "high-contrast-light": {
        "bg": "#ffffff",
        "surface": "#ffffff",
        "surface_active": "#dcebfb",
        "fg": "#000000",
        "fg_muted": "#1f2c3a",
        "accent": "#003f82",
        "accent_hover": "#002c5c",
        "accent_fg": "#ffffff",
        "border": "#1f2c3a",
        "border_subtle": "#2a394a",
        "divider": "#5a6d82",
        "warn_bg": "#fff8e1",
        "warn_fg": "#4d2b00",
        "warn_border": "#7a4900",
        "err_bg": "#fff0f0",
        "err_fg": "#6e0a0f",
        "err_border": "#991219",
        "ok_bg": "#ebfaef",
        "ok_fg": "#083d22",
        "ok_border": "#126139",
    },
}


def relative_luminance(hex_color: str) -> float:
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))

    def _lin(c: float) -> float:
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def contrast_ratio(fg: str, bg: str) -> float:
    l1, l2 = sorted((relative_luminance(fg), relative_luminance(bg)), reverse=True)
    return round((l1 + 0.05) / (l2 + 0.05), 2)


def audit_theme_wcag_aa(theme_name: str) -> dict[str, Any]:
    """Audit every text (>=4.5:1) and non-text UI border/focus (>=3.0:1) pair."""
    t = THEMES[theme_name]
    checks = [
        ("body_fg_on_bg", t["fg"], t["bg"], 4.5),
        ("body_fg_on_surface", t["fg"], t["surface"], 4.5),
        ("body_fg_on_active", t["fg"], t["surface_active"], 4.5),
        ("muted_fg_on_bg", t["fg_muted"], t["bg"], 4.5),
        ("muted_fg_on_surface", t["fg_muted"], t["surface"], 4.5),
        ("muted_fg_on_active", t["fg_muted"], t["surface_active"], 4.5),
        ("accent_on_bg", t["accent"], t["bg"], 4.5),
        ("accent_on_surface", t["accent"], t["surface"], 4.5),
        ("primary_btn_fg_on_accent", t["accent_fg"], t["accent"], 4.5),
        ("primary_btn_fg_on_hover", t["accent_fg"], t["accent_hover"], 4.5),
        ("warn_fg_on_warn_bg", t["warn_fg"], t["warn_bg"], 4.5),
        ("err_fg_on_err_bg", t["err_fg"], t["err_bg"], 4.5),
        ("ok_fg_on_ok_bg", t["ok_fg"], t["ok_bg"], 4.5),
        ("border_on_bg", t["border"], t["bg"], 3.0),
        ("border_on_surface", t["border"], t["surface"], 3.0),
        ("subtle_border_on_bg", t["border_subtle"], t["bg"], 3.0),
        ("focus_outline_on_bg", t["accent"], t["bg"], 3.0),
        ("focus_outline_on_surface", t["accent"], t["surface"], 3.0),
        ("warn_border_on_bg", t["warn_border"], t["bg"], 3.0),
        ("err_border_on_bg", t["err_border"], t["bg"], 3.0),
        ("ok_border_on_bg", t["ok_border"], t["bg"], 3.0),
    ]
    results = []
    failures = []
    for name, fg, bg, minimum in checks:
        ratio = contrast_ratio(fg, bg)
        passed = ratio >= minimum
        row = {"pair": name, "fg": fg, "bg": bg, "ratio": ratio, "min": minimum, "passed": passed}
        results.append(row)
        if not passed:
            failures.append(row)
    return {
        "theme": theme_name,
        "passed": len(failures) == 0,
        "checks_run": len(results),
        "failures": failures,
        "min_text_ratio": min(r["ratio"] for r in results if r["min"] == 4.5),
        "min_ui_ratio": min(r["ratio"] for r in results if r["min"] == 3.0),
    }


def audit_all_themes() -> dict[str, dict[str, Any]]:
    return {name: audit_theme_wcag_aa(name) for name in THEMES}
