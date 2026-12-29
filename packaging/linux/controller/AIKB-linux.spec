# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for AIKB 2.0 Milestone 0 Linux (GTK / WebKit2GTK primary)."""

import os

gui_backend = os.environ.get("AIKB_LINUX_GUI", "gtk").strip().lower()
hidden_imports = [
    "src.linux_runtime",
    "webview.platforms.gtk" if gui_backend == "gtk" else "webview.platforms.qt",
]
excludes = [
    "webview.platforms.cocoa",
    "webview.platforms.winforms",
    "webview.platforms.edgechromium",
    "webview.platforms.mshtml",
]
if gui_backend == "gtk":
    excludes.extend(["PyQt5", "PyQt6", "PySide6", "qtpy"])

a = Analysis(
    ["src/app.py"],
    pathex=[],
    binaries=[],
    datas=[
        ("fixtures.json", "."),
        ("src/ui/index.html", "src/ui"),
    ],
    hiddenimports=hidden_imports,
    hookspath=[],
    # Collect one icon/GTK theme and English messages instead of every theme and
    # locale on the build host (about 80 MiB of icons on Ubuntu 24.04).
    hooksconfig={"gi": {"icons": ["Adwaita"], "themes": ["Adwaita"], "languages": ["en_US"],
                        "module-versions": {"Gtk": "3.0"}}},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
    optimize=0,
)

# --- system-gtk prototype -------------------------------------------------
# Use the host's GTK/GLib/WebKit2GTK stack instead of mixing build-host copies
# with the system WebKit2GTK (Ubuntu libs shadowed Arch's: libavif ->
# SharpYuvConvertWithOptions). Keep only Python's own runtime libraries plus
# libgirepository-1.0 (absent on Fedora 44 minimal; _gi links against it).
import re as _re
_KEEP_LIBS = _re.compile(r"^lib(python3|ffi|z|expat|mpdec|bz2|lzma|crypto|ssl|uuid|girepository-1\.0)\b")
def _keep_binary(entry):
    dest = entry[0]
    if "/" in dest or not dest.startswith("lib"):
        return True  # Python extension modules (lib-dynload, gi/_gi*.so)
    return bool(_KEEP_LIBS.match(dest))
_dropped_bins = [b[0] for b in a.binaries if not _keep_binary(b)]
a.binaries = [b for b in a.binaries if _keep_binary(b)]
# Keep gi_typelibs (~1 MiB) as a last-resort fallback after the host dirs
# (Fedora minimal lacks cairo-1.0.typelib without gobject-introspection).
_GI_DATA = ("lib/gdk-pixbuf", "lib/girepository", "share/", "etc/")
a.datas = [d for d in a.datas if not d[0].startswith(_GI_DATA)]
print(f"system-gtk: dropped {len(_dropped_bins)} host GUI libraries")
# ---------------------------------------------------------------------------
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AIKB-Setup",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    target_arch=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="AIKB-Setup",
)
