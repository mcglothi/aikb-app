"""Linux runtime baseline detection, GTK vs Qt backend preflight, and remediation.

Pure-stdlib module so preflight checks and missing-dependency diagnostics work
before pywebview or GUI bindings are imported.
"""

from __future__ import annotations

import importlib.util
import os
import platform
import subprocess
import shutil
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping
import sys

SUPPORTED_BASELINES: dict[str, dict[str, Any]] = {
    "ubuntu": {
        "name": "Ubuntu 24.04 LTS (Noble Numbat)",
        "id": "ubuntu",
        "min_version": "24.04",
        "primary_gui": "gtk",
        "gtk_packages": [
            "python3-gi",
            "python3-gi-cairo",
            "gir1.2-gtk-3.0",
            "gir1.2-webkit2-4.1",
            "libwebkit2gtk-4.1-0",
        ],
        "install_cmd": (
            "sudo apt-get update && sudo apt-get install -y "
            "python3-gi python3-gi-cairo gir1.2-gtk-3.0 gir1.2-webkit2-4.1"
        ),
        "qt_fallback_cmd": "pip install 'pywebview[qt]' PyQt6 PyQt6-WebEngine",
    },
    "fedora": {
        "name": "Fedora 44 Workstation",
        "id": "fedora",
        "min_version": "44",
        "primary_gui": "gtk",
        "gtk_packages": [
            "python3-gobject",
            "gtk3",
            "webkit2gtk4.1",
            "gobject-introspection",
        ],
        "install_cmd": (
            "sudo dnf install -y "
            "python3-gobject gtk3 webkit2gtk4.1 gobject-introspection"
        ),
        "qt_fallback_cmd": "pip install 'pywebview[qt]' PyQt6 PyQt6-WebEngine",
    },
}

DEFAULT_LINUX_GUI = "gtk"


@dataclass(frozen=True)
class DistroInfo:
    distro_id: str
    version_id: str
    pretty_name: str
    id_like: tuple[str, ...]
    baseline_key: str | None
    baseline_supported: bool


def parse_os_release(content: str) -> DistroInfo:
    """Parse /etc/os-release text into normalized DistroInfo."""
    fields: dict[str, str] = {}
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        fields[key.strip()] = value

    distro_id = fields.get("ID", "unknown").lower()
    version_id = fields.get("VERSION_ID", "")
    pretty_name = fields.get("PRETTY_NAME", distro_id)
    id_like = tuple(p.lower() for p in fields.get("ID_LIKE", "").split() if p.strip())

    baseline_key: str | None = None
    if distro_id in SUPPORTED_BASELINES:
        baseline_key = distro_id
    else:
        for candidate in id_like:
            if candidate in SUPPORTED_BASELINES:
                baseline_key = candidate
                break

    baseline_supported = False
    if baseline_key == "ubuntu":
        baseline_supported = _version_gte(version_id, SUPPORTED_BASELINES["ubuntu"]["min_version"])
    elif baseline_key == "fedora":
        baseline_supported = _version_gte(version_id, SUPPORTED_BASELINES["fedora"]["min_version"])

    return DistroInfo(
        distro_id=distro_id,
        version_id=version_id,
        pretty_name=pretty_name,
        id_like=id_like,
        baseline_key=baseline_key,
        baseline_supported=baseline_supported,
    )


def _version_gte(actual: str, minimum: str) -> bool:
    def _parts(v: str) -> tuple[int, ...]:
        out: list[int] = []
        for token in v.split("."):
            digits = "".join(ch for ch in token if ch.isdigit())
            if not digits:
                break
            out.append(int(digits))
        return tuple(out)

    a, m = _parts(actual), _parts(minimum)
    if not a or not m:
        return False
    length = max(len(a), len(m))
    a_pad = a + (0,) * (length - len(a))
    m_pad = m + (0,) * (length - len(m))
    return a_pad >= m_pad


def detect_distro(os_release_path: Path | None = None) -> DistroInfo:
    path = os_release_path or Path("/etc/os-release")
    if not path.exists():
        return DistroInfo(
            distro_id="unknown",
            version_id="",
            pretty_name=platform.platform(),
            id_like=(),
            baseline_key=None,
            baseline_supported=False,
        )
    return parse_os_release(path.read_text(encoding="utf-8", errors="replace"))


def _default_gtk_probe() -> dict[str, Any]:
    """Probe PyGObject, Gtk 3.0, and WebKit2 4.1 (or 4.0) availability."""
    result: dict[str, Any] = {
        "gi": False,
        "gtk3": False,
        "webkit2_version": None,
        "missing": [],
    }
    if importlib.util.find_spec("gi") is None:
        result["missing"] = ["python3-gi", "gir1.2-gtk-3.0", "gir1.2-webkit2-4.1"]
        return result

    try:
        import gi  # type: ignore[import-not-found]
    except Exception:
        result["missing"] = ["python3-gi", "gir1.2-gtk-3.0", "gir1.2-webkit2-4.1"]
        return result

    result["gi"] = True
    try:
        gi.require_version("Gtk", "3.0")
        from gi.repository import Gtk  # type: ignore[import-not-found]  # noqa: F401
        result["gtk3"] = True
    except Exception:
        result["missing"].append("gir1.2-gtk-3.0 / gtk3")

    for ver in ("4.1", "4.0"):
        try:
            gi.require_version("WebKit2", ver)
            from gi.repository import WebKit2  # type: ignore[import-not-found]  # noqa: F401
            result["webkit2_version"] = ver
            break
        except Exception:
            continue

    if result["webkit2_version"] is None:
        result["missing"].append("gir1.2-webkit2-4.1 / webkit2gtk4.1")

    return result


def _system_gtk_probe(roots: tuple[str, ...] | None = None) -> dict[str, Any]:
    """Probe the system GTK/WebKit2GTK stack without importing gi.

    Used by the frozen lifecycle controller, which deliberately ships without
    PyGObject or GTK: the app itself loads the system WebKit2GTK, so the system
    typelibs and shared libraries are what must be present."""
    import ctypes
    import glob

    dirs = [d for d in os.environ.get("GI_TYPELIB_PATH", "").split(":") if d]
    for root in roots or ("/usr/lib64", "/usr/lib", *sorted(glob.glob("/usr/lib/*-linux-gnu*"))):
        dirs.append(f"{root}/girepository-1.0")

    def typelib(name: str) -> bool:
        return any(Path(d, f"{name}.typelib").is_file() for d in dirs)

    def loads(soname: str) -> bool:
        try:
            ctypes.CDLL(soname)
            return True
        except OSError:
            return False

    result: dict[str, Any] = {"gi": typelib("GObject-2.0"), "gtk3": False, "webkit2_version": None,
                              "missing": [], "probe": "system"}
    if not result["gi"]:
        result["missing"].append("python3-gi / gobject-introspection")
    result["gtk3"] = typelib("Gtk-3.0") and loads("libgtk-3.so.0")
    if not result["gtk3"]:
        result["missing"].append("gir1.2-gtk-3.0 / gtk3")
    for ver, soname in (("4.1", "libwebkit2gtk-4.1.so.0"), ("4.0", "libwebkit2gtk-4.0.so.37")):
        if typelib(f"WebKit2-{ver}") and loads(soname):
            result["webkit2_version"] = ver
            break
    if result["webkit2_version"] is None:
        result["missing"].append("gir1.2-webkit2-4.1 / webkit2gtk4.1")
    return result


def _default_qt_probe() -> dict[str, Any]:
    """Probe QtWebEngine fallback availability (PyQt6 / PySide6 + qtpy)."""
    def has_webengine(binding: str) -> bool:
        try:
            return importlib.util.find_spec(f"{binding}.QtWebEngineWidgets") is not None
        except ModuleNotFoundError:
            return False

    qtpy_ok = importlib.util.find_spec("qtpy") is not None
    pyqt6_ok = has_webengine("PyQt6")
    pyside6_ok = has_webengine("PySide6")
    available = qtpy_ok and (pyqt6_ok or pyside6_ok)
    missing: list[str] = []
    if not qtpy_ok:
        missing.append("qtpy")
    if not (pyqt6_ok or pyside6_ok):
        missing.append("PyQt6-WebEngine or PySide6")
    return {
        "available": available,
        "qtpy": qtpy_ok,
        "pyqt6_webengine": pyqt6_ok,
        "pyside6_webengine": pyside6_ok,
        "missing": missing,
    }


def remediation_for_distro(distro: DistroInfo, preferred_gui: str = DEFAULT_LINUX_GUI) -> list[str]:
    """Return actionable, non-destructive remediation steps for missing Linux deps."""
    steps: list[str] = []
    if preferred_gui == "gtk":
        if distro.baseline_key in SUPPORTED_BASELINES:
            base = SUPPORTED_BASELINES[distro.baseline_key]
            steps.append(f"Install GTK/WebKit2GTK runtime ({base['name']}): {base['install_cmd']}")
        else:
            steps.append(
                f"Ubuntu 24.04 LTS: {SUPPORTED_BASELINES['ubuntu']['install_cmd']}"
            )
            steps.append(
                f"Fedora 44 Workstation: {SUPPORTED_BASELINES['fedora']['install_cmd']}"
            )
        steps.append(
            "Verify GTK/WebKit2GTK after install: python3 -c \"import gi; gi.require_version('Gtk','3.0'); "
            "gi.require_version('WebKit2','4.1'); from gi.repository import Gtk, WebKit2; print('ok')\""
        )
        steps.append(
            "Fallback if WebKit2GTK fails accessibility/rendering: re-run with --gui qt after installing QtWebEngine."
        )
    else:
        steps.append(
            "Install QtWebEngine fallback: pip install 'pywebview[qt]' PyQt6 PyQt6-WebEngine"
        )
        steps.append(
            "Prefer primary GTK backend where available for smaller install footprint and OS-patched WebKit2GTK."
        )
    return steps


def check_linux_runtime(
    preferred_gui: str = DEFAULT_LINUX_GUI,
    *,
    system_name: str | None = None,
    env: Mapping[str, str] | None = None,
    os_release_text: str | None = None,
    gtk_probe: Callable[[], dict[str, Any]] | None = None,
    qt_probe: Callable[[], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate Linux runtime readiness without launching a GUI window."""
    sys_name = system_name or platform.system()
    environ = env if env is not None else os.environ
    gui = preferred_gui.lower().strip()
    if gui not in ("gtk", "qt"):
        gui = DEFAULT_LINUX_GUI

    if sys_name != "Linux":
        return {
            "status": "skipped_non_linux",
            "host_os": sys_name,
            "preferred_gui": gui,
            "ready": False,
            "display_available": False,
            "missing_dependencies": [],
            "warnings": [f"Host OS is {sys_name}; native Linux GTK/WebKit2GTK validation is pending a Linux runner."],
            "remediation": [],
            "baselines": SUPPORTED_BASELINES,
        }

    distro = parse_os_release(os_release_text) if os_release_text is not None else detect_distro()
    import sys

    default_gtk = _system_gtk_probe if getattr(sys, "frozen", False) else _default_gtk_probe
    gtk_res = (gtk_probe or default_gtk)()
    qt_res = (qt_probe or _default_qt_probe)()

    wayland = bool(environ.get("WAYLAND_DISPLAY"))
    x11 = bool(environ.get("DISPLAY"))
    display_available = wayland or x11

    dbus_addr = environ.get("DBUS_SESSION_BUS_ADDRESS", "")
    session_type = environ.get("XDG_SESSION_TYPE", "").lower().strip()
    xdg_runtime = environ.get("XDG_RUNTIME_DIR", "")
    user_bus_socket = bool(xdg_runtime) and (Path(xdg_runtime) / "bus").exists()
    headless_user_bus_risk = (
        display_available
        and session_type not in ("wayland", "x11")
        and ("/run/user/" in dbus_addr or (not dbus_addr and user_bus_socket))
    )

    missing: list[str] = []
    warnings: list[str] = []
    selected_gui: str | None = None

    if headless_user_bus_risk:
        warnings.append(
            "Headless/non-graphical session shares systemd --user D-Bus without imported DISPLAY/WAYLAND_DISPLAY; "
            "xdg-desktop-portal-gtk may stall WebKit startup. Wrap launches with 'dbus-run-session --' inside "
            "the display session."
        )

    if not distro.baseline_supported:
        warnings.append(
            f"Distribution '{distro.pretty_name}' is outside declared Milestone 0 baselines "
            "(Ubuntu 24.04 LTS, Fedora 44 Workstation)."
        )

    gtk_ready = bool(gtk_res.get("gi") and gtk_res.get("gtk3") and gtk_res.get("webkit2_version"))
    qt_ready = bool(qt_res.get("available"))

    if gui == "gtk":
        if gtk_ready:
            selected_gui = "gtk"
        else:
            missing.extend(gtk_res.get("missing", ["gir1.2-webkit2-4.1"]))
            if qt_ready:
                warnings.append("Primary GTK/WebKit2GTK backend missing; QtWebEngine fallback is present (--gui qt).")
    else:
        if qt_ready:
            selected_gui = "qt"
        else:
            missing.extend(qt_res.get("missing", ["PyQt6-WebEngine"]))

    if not display_available:
        missing.append("WAYLAND_DISPLAY or DISPLAY (active graphical session)")

    ready = (selected_gui is not None) and display_available
    remediation = [] if ready else remediation_for_distro(distro, preferred_gui=gui)
    if not display_available:
        remediation.append("Run inside a desktop session (Wayland/X11) or under xvfb-run for headless CI.")

    return {
        "status": "ok" if ready else "missing_dependencies",
        "host_os": "Linux",
        "distro": asdict(distro),
        "preferred_gui": gui,
        "selected_gui": selected_gui,
        "ready": ready,
        "display": {"wayland": wayland, "x11": x11, "available": display_available},
        "dbus": {
            "session_bus_env": bool(dbus_addr),
            "session_type": session_type or None,
            "headless_user_bus_risk": headless_user_bus_risk,
        },
        "gtk": gtk_res,
        "qt": qt_res,
        "missing_dependencies": missing,
        "warnings": warnings,
        "remediation": remediation,
    }


def use_system_gtk_environment() -> None:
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


# The window needs these from the system. (package manager, command that installs them)
PACKAGES = (
    ("dnf", "sudo dnf install -y webkit2gtk4.1 gtk3 python3-gobject"),
    ("apt-get", "sudo apt-get install -y gir1.2-webkit2-4.1 gir1.2-gtk-3.0"),
    ("pacman", "sudo pacman -S --needed --noconfirm webkit2gtk-4.1 gtk3 gobject-introspection-runtime"),
)


def packages_missing(report: Mapping[str, Any]) -> bool:
    """Whether a package is missing. No screen, as over SSH, is not a missing package."""
    return any("DISPLAY" not in name for name in report["missing_dependencies"])


def packages_command(which=shutil.which) -> str:
    """The one command that installs what the window needs, or "" when this system has none we know."""
    return next((command for program, command in PACKAGES if which(program)), "")


def tell_missing(command: str, run=subprocess.run, which=shutil.which) -> bool:
    """Show why AIKB can't open. Started from the app menu there is no terminal to print to."""
    text = "AIKB needs a few system packages before it can open."
    text += f" Run this in a terminal, then open AIKB again:\n\n{command}" if command else \
        " Install WebKitGTK 4.1 and GTK 3 with your package manager, then open AIKB again."
    for program, args in (("kdialog", ["--title", "AIKB", "--error", text]),
                          ("zenity", ["--error", "--no-markup", "--title=AIKB", f"--text={text}"]),
                          ("notify-send", ["AIKB", text])):
        if which(program):
            try:
                if run([program, *args], check=False).returncode in (0, 1):
                    return True
            except OSError:
                pass
    return False
