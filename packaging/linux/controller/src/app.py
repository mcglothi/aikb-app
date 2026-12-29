"""pywebview desktop entrypoint for the AIKB 2.0 onboarding prototype.

Supports:
  --case <case_id>           Launch directly into one of the 15 fixture cases (default: fresh)
  --sandbox <dir>            Optional isolated sandbox directory (otherwise a temp dir is created)
  --width <px> --height <px> Window dimensions (default: 1280x800)
  --measure-ready            Print time-to-first-interactive-ms and exit immediately after UI ready
  --idle-seconds <sec>       Stay open for N seconds after ready, then exit (for memory benchmark)
  --print-engine             Print selected rendering engine JSON and exit
"""

from __future__ import annotations

import argparse
import json
import platform
import sys
import time
from pathlib import Path

from src.backend import AikbBackend, _resource_path
from src.bridge import AikbBridge, detect_rendering_engine
from src.linux_runtime import DEFAULT_LINUX_GUI, check_linux_runtime


def _use_system_gtk_environment() -> None:
    """Undo PyInstaller gi/gtk/gdk-pixbuf runtime-hook paths into the bundle.

    The system-gtk package ships no GTK data, typelibs or pixbuf loaders, so
    those variables must not redirect the host stack into the bundle."""
    import os
    meipass = getattr(sys, "_MEIPASS", None)
    if not (getattr(sys, "frozen", False) and meipass and sys.platform.startswith("linux")):
        return
    for var in ("GI_TYPELIB_PATH", "GDK_PIXBUF_MODULE_FILE", "GTK_DATA_PREFIX", "GTK_EXE_PREFIX", "GTK_PATH", "GTK_THEME"):
        value = os.environ.get(var)
        if value is not None and meipass in value:
            os.environ.pop(var, None)
    # The bundled libgirepository-1.0 keeps its build host's compiled typelib
    # directory (Ubuntu multiarch). Point it at the host's typelib directories,
    # the same ones the dependency probe checks (Fedora: /usr/lib64).
    if not os.environ.get("GI_TYPELIB_PATH"):
        import glob
        roots = ["/usr/lib64", "/usr/lib", *sorted(glob.glob("/usr/lib/*-linux-gnu*"))]
        dirs = [f"{r}/girepository-1.0" for r in roots if os.path.isdir(f"{r}/girepository-1.0")]
        bundled = os.path.join(meipass, "gi_typelibs")
        if os.path.isdir(bundled):
            dirs.append(bundled)  # fallback only: host typelibs win
        if dirs:
            os.environ["GI_TYPELIB_PATH"] = ":".join(dirs)
    xdg = os.environ.get("XDG_DATA_DIRS")
    if xdg:
        kept = [p for p in xdg.split(":") if p and meipass not in p]
        os.environ["XDG_DATA_DIRS"] = ":".join(kept) or "/usr/local/share:/usr/share"


_use_system_gtk_environment()


def _ui_index_path() -> Path:
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        candidate = Path(sys._MEIPASS) / "src" / "ui" / "index.html"
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent / "ui" / "index.html"


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AIKB 2.0 pywebview desktop onboarding prototype")
    parser.add_argument("--case", default="fresh", help="Fixture case ID to launch")
    parser.add_argument("--sandbox", default=None, help="Isolated sandbox root path")
    parser.add_argument("--width", type=int, default=1280, help="Window width in px")
    parser.add_argument("--height", type=int, default=800, help="Window height in px")
    parser.add_argument(
        "--measure-ready",
        action="store_true",
        help="Measure time from process start to first interactive UI and exit",
    )
    parser.add_argument(
        "--idle-seconds",
        type=float,
        default=0.0,
        help="Stay idle for N seconds after UI ready, then exit",
    )
    parser.add_argument(
        "--print-engine",
        action="store_true",
        help="Print detected rendering engine and exit",
    )
    parser.add_argument(
        "--check-linux-deps",
        action="store_true",
        help="Check Linux GTK/WebKit2GTK or Qt runtime dependencies and exit",
    )
    parser.add_argument(
        "--gui",
        choices=("auto", "gtk", "qt"),
        default="auto",
        help="GUI backend override on Linux (default: gtk)",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    t_start = time.perf_counter()
    args = parse_args(argv)

    if args.print_engine:
        print(json.dumps(detect_rendering_engine(), indent=2))
        return 0

    preferred_gui = DEFAULT_LINUX_GUI if args.gui == "auto" else args.gui
    if args.check_linux_deps:
        report = check_linux_runtime(preferred_gui=preferred_gui)
        print(json.dumps(report, indent=2))
        return 0 if report["status"] in ("ok", "skipped_non_linux") else 3

    if platform.system() == "Linux":
        preflight = check_linux_runtime(preferred_gui=preferred_gui)
        if not preflight["ready"]:
            print(json.dumps(preflight, indent=2), file=sys.stderr)
            return 3

    import webview

    backend = AikbBackend(sandbox_root=Path(args.sandbox) if args.sandbox else None)
    if args.case not in backend.allowed_cases:
        print(f"Error: invalid case '{args.case}'.", file=sys.stderr)
        backend.cleanup()
        return 2

    bridge = AikbBridge(backend=backend, initial_case=args.case)
    ui_file = _ui_index_path()

    window = webview.create_window(
        title="AIKB · Setup",
        url=ui_file.as_uri(),
        js_api=bridge,
        width=args.width,
        height=args.height,
        background_color="#05080e",
        resizable=True,
    )

    smoke_ok = False

    def _on_loaded(win: webview.Window) -> None:
        nonlocal smoke_ok
        # Poll briefly until JS boot sets window.__aikbReady
        deadline = time.perf_counter() + 10.0
        while time.perf_counter() < deadline:
            try:
                ready = win.evaluate_js("Boolean(window.__aikbReady)")
            except Exception as exc:
                print(f"Error: UI readiness probe failed ({type(exc).__name__})", file=sys.stderr, flush=True)
                win.destroy()
                return
            if ready is True and time.perf_counter() < deadline:
                break
            time.sleep(0.02)
        else:
            print("Error: UI readiness timed out after 10 seconds", file=sys.stderr, flush=True)
            win.destroy()
            return
        elapsed_ms = round((time.perf_counter() - t_start) * 1000.0, 2)
        if args.measure_ready:
            print(
                json.dumps(
                    {
                        "first_interactive_ms": elapsed_ms,
                        "engine": detect_rendering_engine(),
                        "case": args.case,
                    }
                ),
                flush=True,
            )
            smoke_ok = True
            win.destroy()
            return
        if args.idle_seconds > 0:
            print(json.dumps({"ready_ms": elapsed_ms, "pid": __import__("os").getpid()}), flush=True)
            time.sleep(args.idle_seconds)
            smoke_ok = True
            win.destroy()
    start_kwargs: dict[str, object] = {}
    if platform.system() == "Linux":
        start_kwargs["gui"] = preferred_gui

    try:
        if args.measure_ready or args.idle_seconds > 0:
            webview.start(_on_loaded, window, **start_kwargs)
            return 0 if smoke_ok else 1
        else:
            webview.start(**start_kwargs)
    finally:
        backend.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
