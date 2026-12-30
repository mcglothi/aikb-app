"""Single entry point for the packaged app.

  AIKB                      open the desktop app (first run asks where your AIKB lives)
  AIKB mcp --assistant ID   stdio MCP server for an assistant
  AIKB cli <command> ...    command-line tool
  AIKB --version
"""
from __future__ import annotations

import argparse
from contextlib import suppress
import json
import platform
import sys
import threading
from time import time_ns
from pathlib import Path

_PROCESS_STARTED = time_ns()

from aikb_app import VERSION, connections, platform_dirs as pd

if sys.platform.startswith("linux"):
    from aikb_app.linux_runtime import use_system_gtk_environment
    use_system_gtk_environment()


def _looks_like_aikb(p: Path) -> bool:
    return p.is_dir() and any((p / m).exists() for m in (".aikb", "AGENTS.md", "_index.md", "_agents"))


def candidate_workspaces() -> list[dict]:
    home = Path.home()
    seen, out = set(), []
    for p in (home / "AIKB", home / "code" / "AIKB", home / "Documents" / "AIKB"):
        if _looks_like_aikb(p) and p.resolve() not in seen:
            seen.add(p.resolve())
            out.append({"path": str(p), "existing": True})
    if platform.system() != "Darwin":  # a Mac would first ask whether AIKB may look into Documents
        with suppress(OSError):
            for documents in (home / "Documents", *home.glob("OneDrive*/Documents")):  # where GitHub Desktop puts its copies
                folder = documents / "GitHub"
                for p in sorted(folder.iterdir()) if folder.is_dir() else ():
                    sure = (p / ".aikb/workspace.json").is_file() or (p / "_index.md").is_file() and (p / "_agents").is_dir()
                    if sure and p.resolve() not in seen:
                        seen.add(p.resolve())
                        out.append({"path": str(p), "existing": True})
    return out


class WelcomeBridge:
    """First-run API: pick or create the workspace folder. No other filesystem access."""

    def __init__(self, on_chosen, missing=None, *, explicit=None):
        self._on_chosen = on_chosen
        self._missing = missing
        self._explicit = explicit
        self._window = self._chosen = None
        self._once = threading.Lock()
        self._better_search = None  # nothing was offered

    def better_search(self, wanted: bool) -> dict:
        self._better_search = wanted is True
        return {"status": "ok"}

    def info(self) -> dict:
        from aikb_app import better_search
        return {"version": VERSION, "default": str(pd.default_workspace()), "candidates": candidate_workspaces(),
                "missing": pd.missing_workspace(self._missing) if self._missing else None,
                "os": platform.system(), "git_available": pd.git_setup()["available"], "search_mb": better_search.offer()}

    def github_signin(self, step: str) -> dict:
        from aikb_app import github_signin
        signin = self.__dict__.setdefault("_signin", github_signin.SignIn())
        return {"start": signin.start, "look": signin.look, "cancel": signin.cancel}[step]()

    def install_git(self) -> dict:
        from aikb_app import github_setup
        return github_setup.install_git()

    def git_ready(self) -> bool:
        from aikb_app import github_setup
        return github_setup.git_ready()

    def find_copies(self) -> dict:
        from aikb_app import fetch_copy
        try:
            return fetch_copy.find()
        except (OSError, ValueError, KeyError):
            return {"status": "error", "message": fetch_copy.GITHUB["offline"]}

    def get_copy(self, url: str, destination: str, login: str | None = None) -> dict:
        from aikb_app import fetch_copy
        done = fetch_copy.get(url, destination, login)
        return self.use_workspace(done["path"]) if done["status"] == "ok" else done

    def find_wsl_workspaces(self) -> dict:
        from aikb_app import wsl_importer
        if platform.system() != "Windows":
            return {"status": "error", "message": "WSL import is available on Windows."}
        try:
            return {"status": "ok", **wsl_importer.find_candidates()}
        except wsl_importer.ImportRefused as exc:
            return exc.as_dict()

    def wsl_preflight(self, source: str, destination: str) -> dict:
        from aikb_app import wsl_importer
        from aikb_app.wsl_importer.core import is_wsl_unc
        if platform.system() != "Windows" or not is_wsl_unc(source):
            return {"status": "error", "message": "Choose an AIKB folder inside a WSL distribution."}
        problem = pd.workspace_problem(Path(destination))
        if problem:
            return {"status": "error", "message": problem}
        try:
            return wsl_importer.preflight(source, destination, git=pd.git_setup()["executable"])
        except wsl_importer.ImportRefused as exc:
            return exc.as_dict()

    def import_wsl(self, source: str, destination: str, setup: str, confirmed: bool = False) -> dict:
        from aikb_app import wsl_importer
        if setup not in {"single", "separate"} or confirmed is not True:
            return {"status": "error", "message": "Choose a setup and confirm that the old assistants are stopped."}
        preview = self.wsl_preflight(source, destination)
        if preview.get("status") != "ok":
            return preview
        try:
            result = wsl_importer.run_import(source, destination, git=pd.git_setup()["executable"], require_git=True)
        except wsl_importer.ImportRefused as exc:
            return exc.as_dict()
        imported = Path(result["destination"])
        # Reauthorization is device-local. The original WSL grants stay intact.
        grants = imported / ".aikb" / "grants.json"
        if grants.is_file():
            grants.unlink()
        with pd.edit_config() as cfg:
            cfg["wsl_setup"] = {"mode": setup, "workspace": str(imported.resolve())}
        return self.use_workspace(str(imported))

    def choose_folder(self) -> dict:
        import webview
        res = self._window.create_file_dialog(webview.FileDialog.FOLDER) if self._window else None
        if not res:
            return {"status": "cancelled"}
        return {"status": "ok", "path": res[0] if isinstance(res, (list, tuple)) else str(res)}

    def retry_workspace(self) -> dict:
        from aikb_app.folder_change import UnresolvedMove, recover_move
        try:
            recover_move(self._explicit)
        except UnresolvedMove as exc:
            return {"status": "error", "message": str(exc)}
        path = self._explicit or pd.configured_workspace() or self._missing
        return self.use_workspace(str(path))

    def use_workspace(self, path: str, create: bool = False) -> dict:
        p = Path(path).expanduser()
        problem = pd.workspace_problem(p)
        if problem:
            return {"status": "error", "message": problem}
        if not p.exists():
            if self._missing and p.resolve() == self._missing.resolve():
                return {"status": "error", "message": pd.missing_workspace(self._missing)}
            if not create:
                return {"status": "error", "message": "That folder doesn't exist."}
            p.mkdir(parents=True)
        if not p.is_dir():
            return {"status": "error", "message": "That is not a folder."}
        from aikb_app import new_workspace
        if self._missing and not create:
            problem = None if new_workspace.can_reopen(p) else "Choose a folder that already holds your AIKB."
        else:
            problem = new_workspace.prepare(p)
        if problem:
            return {"status": "error", "message": problem}
        with self._once:  # a second click while this window closes must not open AIKB twice
            if self._chosen:
                return {"status": "ok", "path": str(self._chosen)}
            self._chosen = p.resolve()
        try:
            from aikb_app.folder_change import choose_workspace
            choose_workspace(p)
            if self._better_search is not None:
                from aikb_app import better_search
                better_search.want(self._better_search)
            self._on_chosen(p.resolve())
        except BaseException:
            self._chosen = None
            raise
        return {"status": "ok", "path": str(p.resolve())}


def gui(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="AIKB")
    ap.add_argument("--workspace", default=None)
    ap.add_argument("--measure-ready", action="store_true")
    ap.add_argument("--reset-workspace", action="store_true", help="forget the saved workspace and ask again")
    ap.add_argument("--missing-packages", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    if args.missing_packages:  # for install.sh: prints the command that installs them, and says so with exit code 3
        from aikb_app.linux_runtime import check_linux_runtime, packages_command, packages_missing
        if platform.system() != "Linux" or not packages_missing(check_linux_runtime(preferred_gui="gtk")):
            return 0
        print(packages_command())
        return 3
    if args.reset_workspace:
        with pd.edit_config() as cfg:
            cfg.pop("workspace", None)

    if platform.system() == "Linux":
        from aikb_app.linux_runtime import check_linux_runtime, packages_command, packages_missing, tell_missing
        pre = check_linux_runtime(preferred_gui="gtk")
        if not pre["ready"]:
            print(json.dumps(pre, indent=2), file=sys.stderr)
            if packages_missing(pre) and pre["display"]["available"] and not args.measure_ready:
                tell_missing(packages_command())
            return 3
    from aikb_app import better_search, update_install
    from aikb_app.folder_change import UnresolvedMove, recover_move
    from aikb_app.app import launch_desktop
    from aikb_app.backend import Aikb2PreviewBackend

    update_result = None if args.measure_ready else update_install.finish()

    def make_backend(ws: Path) -> Aikb2PreviewBackend:
        if not args.measure_ready:
            better_search.begin()
        backend = Aikb2PreviewBackend(ws, pd.staging_dir(), pd.state_dir(), create=False)
        backend._update_result = update_result
        backend._explicit_workspace = args.workspace is not None
        if not args.measure_ready:
            backend.start_history()
        return backend

    explicit = Path(args.workspace).expanduser() if args.workspace else None
    try:
        recover_move(explicit)
    except UnresolvedMove as exc:
        ws, unresolved = exc.path, True
    else:
        ws, unresolved = explicit or pd.configured_workspace(), False
    if not unresolved and ws is not None and ws.is_dir():
        problem = pd.workspace_problem(ws)
        if problem:
            print(f"Error: {problem}", file=sys.stderr)
            return 2
        try:
            return launch_desktop(make_backend(ws), measure_ready=args.measure_ready)
        except pd.MissingWorkspace:
            pass  # The folder disappeared after the first check.

    # First run (or the saved folder is gone): show the welcome screen, then the app.
    import webview
    from aikb_app import window_end
    from aikb_app.app import Aikb2JsBridge, _ui_path

    backends = []

    def on_chosen(path: Path) -> None:
        backend = make_backend(path)
        main_win = webview.create_window("AIKB", url=_ui_path(path).as_uri(), js_api=Aikb2JsBridge(backend),
                                         width=1280, height=860, background_color="#05080e")
        backend.attach_backup_window(main_win)
        backends.append(backend)
        welcome._window.destroy()
        return main_win

    welcome = WelcomeBridge(on_chosen, missing=ws, explicit=explicit)
    welcome._window = webview.create_window("Welcome to AIKB", url=(Path(__file__).parent / "ui" / "welcome.html").as_uri(),
                                           js_api=welcome, width=820, height=760, background_color="#05080e")
    window_end.let_go(welcome._window)
    welcome._window.events.closing += lambda *args: welcome.github_signin("cancel") and None
    kwargs = {"gui": "gtk"} if platform.system() == "Linux" else {}
    if not args.measure_ready:
        try:
            webview.start(**kwargs)
            return 0
        finally:
            for backend in backends:
                backend.close_backup_work()
                backend.m1.note_warmup.close()
    # --measure-ready on first run: report when the welcome screen is usable, list what it offers, exit.
    import time
    t0, out = time.perf_counter(), {}

    def probe(win):
        deadline = time.perf_counter() + 15
        while time.perf_counter() < deadline:
            try:
                if win.evaluate_js("Boolean(window.__aikbWelcomeReady)"):
                    out.update(welcome_ready_ms=round((time.perf_counter() - t0) * 1000, 2), os=platform.system(),
                               offers_existing=len(welcome.info()["candidates"]))
                    break
            except Exception as exc:  # WebKitGTK may refuse JS while loading; retry until the deadline
                out["last_error"] = f"{type(exc).__name__}: {exc}"[:200]
            time.sleep(0.02)
        win.destroy()

    webview.start(probe, welcome._window, **kwargs)
    print(json.dumps(out or {"error": "welcome screen not ready"}), flush=True)
    return 0 if "welcome_ready_ms" in out else 1


def mcp(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="AIKB mcp")
    ap.add_argument("--assistant", required=True)
    ap.add_argument("--wsl-place", default=None)
    ap.add_argument("--workspace", default=None)
    args = ap.parse_args(argv)
    from aikb_app.folder_change import recover_move
    client = "assistant" if args.workspace is None else None
    try:
        recover_move(Path(args.workspace).expanduser() if args.workspace else None)
        pd.fill_default_dirs(args)
        pd.require_workspace(Path(args.workspace).expanduser())
    except pd.MissingWorkspace as exc:
        print(exc, file=sys.stderr)
        return 2
    from aikb_app.m1.mcp_adapter import main as mcp_main
    token = pd.workspace_client.set(client)
    try:
        from aikb_app import restart_hint
        return mcp_main(["--workspace", args.workspace, "--staging", args.staging, "--assistant", args.assistant],
                        tools_listed=lambda assistant: restart_hint.clear(args.wsl_place, assistant, started=_PROCESS_STARTED))
    finally:
        pd.workspace_client.reset(token)


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if argv[:1] == ["--version"]:
        print(json.dumps({"app": "AIKB", "version": VERSION}))
        return 0
    if sys.platform == "linux" and argv[:1] == ["--prepare-linux-update"] and len(argv) == 3:
        from aikb_app.update_install import prepare_linux_update
        return prepare_linux_update(*argv[1:])
    connections.use_system_certificates()
    if argv[:1] == ["--check-connection"]:
        print(json.dumps(connections.check()))
        return 0
    pd.full_speed()
    pd.quiet_children()
    if argv[:1] == ["--semantic-worker"]:
        from aikb_app.semantic import _cli
        return _cli(["--serve", *argv[1:]])
    if argv[:1] == ["mcp"]:
        return mcp(argv[1:])
    if argv[:1] == ["cli"]:
        from aikb_app.cli import main as cli_main
        return cli_main(argv[1:])
    return gui(argv)


if __name__ == "__main__":
    raise SystemExit(main())
