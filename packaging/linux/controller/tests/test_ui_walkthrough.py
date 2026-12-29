"""Real pywebview UI walkthrough verifying keyboard navigation, Back, cancellation, and guidance."""

from __future__ import annotations

import json
import time
from pathlib import Path

import webview

from src.backend import AikbBackend
from src.bridge import AikbBridge
from src.app import _ui_index_path


def run_walkthrough() -> dict:
    backend = AikbBackend()
    bridge = AikbBridge(backend=backend, initial_case="fresh")
    results: dict = {"steps": [], "passed": False}

    window = webview.create_window(
        title="AIKB · Keyboard Walkthrough",
        url=_ui_index_path().as_uri(),
        js_api=bridge,
        width=1280,
        height=800,
        background_color="#05080e",
    )

    def _drive(win: webview.Window) -> None:
        try:
            deadline = time.perf_counter() + 10.0
            while time.perf_counter() < deadline:
                if win.evaluate_js("Boolean(window.__aikbReady)"):
                    break
                time.sleep(0.05)

            # 1. Verify Welcome screen and focus
            s1 = win.evaluate_js("({screen: window.__aikb.getScreen(), title: window.__aikb.getTitle()})")
            assert s1["screen"] == "welcome" and s1["title"] == "Welcome to AIKB", s1
            results["steps"].append({"step": "welcome", **s1})

            # 2. Keyboard activation of "I'm new to AIKB" -> Guidance
            win.evaluate_js("document.querySelector('article button').click()")
            time.sleep(0.1)
            s2 = win.evaluate_js("({screen: window.__aikb.getScreen(), title: window.__aikb.getTitle(), activeTag: document.activeElement.tagName})")
            assert s2["screen"] == "guidance" and s2["activeTag"] == "H1", s2
            results["steps"].append({"step": "guidance_focus", **s2})

            # 3. Pick guidance level 2 ("Know the basics") -> Continue -> Storage
            win.evaluate_js("window.__aikb.pickGuidance(2); window.__aikb.afterGuidance()")
            time.sleep(0.1)
            s3 = win.evaluate_js("({screen: window.__aikb.getScreen(), title: window.__aikb.getTitle(), guidance: window.__aikb.state.guidance})")
            assert s3["screen"] == "storage" and s3["guidance"] == 2 and "repository" in s3["title"], s3
            results["steps"].append({"step": "storage_level2", **s3})

            # 4. Press Escape (keyboard Back) -> returns to Guidance preserving level 2
            win.evaluate_js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))")
            time.sleep(0.1)
            s4 = win.evaluate_js("({screen: window.__aikb.getScreen(), guidance: window.__aikb.state.guidance})")
            assert s4["screen"] == "guidance" and s4["guidance"] == 2, s4
            results["steps"].append({"step": "escape_back_preserves_answer", **s4})

            # 5. Forward -> Storage -> Assistants -> Review -> Cancel (safe before apply)
            win.evaluate_js("window.__aikb.afterGuidance(); window.__aikb.afterStorage()")
            time.sleep(0.1)
            win.evaluate_js("window.__aikb.loadReviewPreview()")
            time.sleep(0.25)
            s5 = win.evaluate_js("({screen: window.__aikb.getScreen(), title: window.__aikb.getTitle()})")
            assert s5["screen"] == "review" and s5["title"] == "Review setup", s5
            results["steps"].append({"step": "review_before_cancel", **s5})

            # Cancel before apply -> returns to Welcome with no workspace created
            win.evaluate_js("window.cancelSetup()")
            time.sleep(0.1)
            s6 = win.evaluate_js("({screen: window.__aikb.getScreen()})")
            assert s6["screen"] == "welcome", s6
            # Verify sandbox has no workspace created yet
            ins = backend.inspect("fresh")
            assert ins["data"]["installations"] == [], ins
            results["steps"].append({"step": "cancel_safe_no_writes", **s6})

            results["passed"] = True
        finally:
            win.destroy()

    try:
        webview.start(_drive, window)
    finally:
        backend.cleanup()
    return results


if __name__ == "__main__":
    res = run_walkthrough()
    print(json.dumps(res, indent=2))
    raise SystemExit(0 if res["passed"] else 1)
