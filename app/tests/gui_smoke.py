"""Drive the real GUI once: first-run welcome -> 'Create my AIKB folder' -> main app ready.
Run with AIKB_APP_HOME set to an empty temp dir. Prints one JSON line; exit 0 on success."""
import json, os, sys, threading, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import webview
from aikb_app import main as m, platform_dirs as pd

home = Path(os.environ["AIKB_TEST_HOME"])  # stands in for the user home; must be outside AIKB_APP_HOME
pd.default_workspace = lambda: home / "My AIKB"   # keep the test out of the real home folder
result = {"welcome_ready": False, "clicked": False, "main_ready": False, "config": None}
t0 = time.perf_counter()


def drive():
    deadline = time.time() + 40
    while time.time() < deadline:
        wins = webview.windows
        try:
            if not result["clicked"] and wins and wins[0].evaluate_js("Boolean(window.__aikbWelcomeReady)"):
                result["welcome_ready"] = True
                result["welcome_ms"] = round((time.perf_counter() - t0) * 1000)
                result["clicked"] = True
                # Schedule the click after the JS evaluation finishes. The handler
                # closes the welcome window, so evaluating click() synchronously
                # can leave the test waiting on a window that no longer exists.
                wins[0].evaluate_js("setTimeout(() => document.querySelector('#create').click(), 50); true")
            elif result["clicked"]:
                for w in webview.windows:
                    if w.title == "AIKB" and w.evaluate_js("Boolean(window.__aikbPreviewReady)"):
                        result["main_ready"] = True
                        result["config"] = pd.load_config()
                        result["workspace_exists"] = (home / "My AIKB").is_dir()
                        w.destroy()
                        print(json.dumps(result), flush=True)
                        # A multi-window Cocoa test can leave the Python process
                        # alive after the last window closes. End this test child.
                        os._exit(0 if result.get("workspace_exists") else 1)
        except Exception as exc:
            result["last_error"] = f"{type(exc).__name__}: {exc}"
        time.sleep(0.1)
    for w in list(webview.windows):
        w.destroy()
    print(json.dumps(result), flush=True)
    os._exit(1)


real_start = webview.start
def start(*a, **k):
    threading.Thread(target=drive, daemon=True).start()
    return real_start(*a, **k)
webview.start = start
m.gui([])
print(json.dumps(result))
sys.exit(0 if result["main_ready"] and result.get("workspace_exists") else 1)
