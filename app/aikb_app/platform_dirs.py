"""Where AIKB keeps its own state on each OS, and the saved workspace choice."""
from __future__ import annotations

import inspect
import json
import os
import platform
import subprocess
import sys
from pathlib import Path


def base_dir() -> Path:
    override = os.environ.get("AIKB_APP_HOME")
    if override:
        return Path(override).expanduser()
    system = platform.system()
    home = Path.home()
    if system == "Darwin":
        return home / "Library" / "Application Support" / "AIKB"
    if system == "Windows":
        return Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local")) / "AIKB"
    return Path(os.environ.get("XDG_STATE_HOME", home / ".local" / "state")) / "aikb"


def state_dir() -> Path:
    return base_dir() / "state"


def staging_dir() -> Path:
    return base_dir() / "staging"


def config_path() -> Path:
    return base_dir() / "config.json"


def load_config() -> dict:
    try:
        return json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    p = config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def configured_workspace() -> Path | None:
    ws = load_config().get("workspace")
    return Path(ws) if ws else None


def remember_workspace(path: Path) -> None:
    """Open this folder from the next start on."""
    cfg = load_config()
    cfg["workspace"] = str(path.resolve())
    if cfg.get("wsl_setup", {}).get("workspace") != cfg["workspace"]:
        cfg.pop("wsl_setup", None)
    save_config(cfg)


def default_workspace() -> Path:
    return Path.home() / "AIKB"


def is_wsl() -> bool:
    try:
        return "microsoft" in Path("/proc/version").read_text().lower()
    except OSError:
        return False


def workspace_problem(path: Path) -> str | None:
    """Return a reason this folder can't be the workspace, or None if it can."""
    from aikb_app.wsl_importer import shared_workspace_problem
    shared_problem = shared_workspace_problem(str(path), in_wsl=is_wsl())
    if shared_problem:
        return shared_problem + " Import a separate copy or connect to the Windows AIKB service."
    try:
        r = path.expanduser().resolve()
        shared_problem = shared_workspace_problem(str(r), in_wsl=is_wsl())
        if shared_problem:
            return shared_problem
        b = base_dir().resolve()
        if r == b or b in r.parents or r in b.parents:
            return "The workspace can't contain, or be inside, AIKB's own app-data folder."
    except OSError as exc:
        return f"Can't use this folder: {exc}"
    if r.exists() and not r.is_dir():
        return "That path is a file, not a folder."
    return None


def git_setup() -> dict:
    from aikb_app.filelock import git_executable
    executable = git_executable()
    if executable:
        return {"available": True, "executable": executable, "guidance": "Git is installed."}
    system = platform.system()
    guidance = {
        "Windows": "Install Git for Windows from https://git-scm.com/download/win or run: winget install --id Git.Git -e. Then reopen AIKB.",
        "Darwin": "Install Git with xcode-select --install, or install it with Homebrew. Then reopen AIKB.",
        "Linux": "Install Git with your distribution's package manager (Ubuntu: sudo apt install git; Fedora: sudo dnf install git; Arch: sudo pacman -S git). Then reopen AIKB.",
    }.get(system, "Install Git from https://git-scm.com/downloads, then reopen AIKB.")
    return {"available": False, "executable": None, "guidance": guidance, "system": system}


def fill_default_dirs(args) -> None:
    if getattr(args, "workspace", None) is None:
        ws = configured_workspace()
        if ws is None:
            sys.exit("No AIKB workspace is set up yet. Open the AIKB app once to choose one, or pass --workspace.")
        args.workspace = str(ws)
    from aikb_app.wsl_importer import shared_workspace_problem
    path = Path(args.workspace).expanduser()
    problem = shared_workspace_problem(str(path), in_wsl=is_wsl()) or shared_workspace_problem(str(path.resolve()), in_wsl=is_wsl())
    if problem:
        sys.exit(problem)
    if getattr(args, "staging", None) is None:
        args.staging = str(staging_dir())
    if getattr(args, "state", None) is None:
        args.state = str(state_dir())


def mac_translocated() -> bool:
    """macOS runs a downloaded app that was never moved from a random read-only copy (App Translocation)."""
    return sys.platform == "darwin" and "/AppTranslocation/" in sys.executable


def mcp_command(assistant: str) -> list[str]:
    """Command an assistant runs to start AIKB's MCP server (stdio)."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable)
        if mac_translocated():
            exe = Path("/Applications/AIKB.app/Contents/MacOS/AIKB")
        if os.name == "nt":  # AIKB.exe is a GUI-subsystem exe; stdio needs the console twin
            sibling = exe.with_name("aikb-cli.exe")
            if sibling.exists():
                return [str(sibling), "mcp", "--assistant", assistant]
        return [str(exe), "mcp", "--assistant", assistant]
    return [sys.executable, "-m", "aikb_app.main", "mcp", "--assistant", assistant]


def full_speed() -> bool:
    """Ask Windows not to slow this process down to save power. Returns whether it agreed.

    Windows runs a process without a window in front at about a sixth of its speed on recent laptops. An
    assistant's connection never has a window, so every search through it would be that slow. AIKB
    uses no processor time while it waits, so this costs battery only while it works.
    """
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    class State(ctypes.Structure):  # PROCESS_POWER_THROTTLING_STATE
        _fields_ = [("Version", wintypes.ULONG), ("ControlMask", wintypes.ULONG), ("StateMask", wintypes.ULONG)]

    try:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetProcessInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel.SetProcessInformation.restype = wintypes.BOOL
        state = State(1, 1, 0)  # version 1; take control of execution speed; and leave slowing off
        return bool(kernel.SetProcessInformation(kernel.GetCurrentProcess(), 4, ctypes.byref(state), ctypes.sizeof(state)))
    except (AttributeError, OSError):  # before Windows 10 1709
        return False


def quiet_children() -> None:
    """Start every helper, such as Git, without a console window on Windows.

    AIKB's window has no console, so Windows would open one for each helper and it would flash on screen.
    """
    start = subprocess.Popen.__init__
    if sys.platform != "win32" or hasattr(start, "aikb_quiet"):
        return
    place = list(inspect.signature(start).parameters).index("creationflags") - 1  # when given by position
    shown = subprocess.CREATE_NEW_CONSOLE | subprocess.DETACHED_PROCESS

    def quiet(self, *args, **kwargs):
        flags = args[place] if len(args) > place else kwargs.get("creationflags", 0)
        if not flags & shown:
            flags |= subprocess.CREATE_NO_WINDOW
        if len(args) > place:
            args = (*args[:place], flags, *args[place + 1:])
        else:
            kwargs["creationflags"] = flags
        start(self, *args, **kwargs)

    quiet.aikb_quiet = True
    subprocess.Popen.__init__ = quiet  # the class itself stays, so isinstance and early imports keep working
