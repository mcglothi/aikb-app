# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for the AIKB release candidate on Linux (system GTK / WebKit2GTK 4.1)."""
import os, re

RC = os.environ["AIKB_RC_ROOT"]
a = Analysis(
    [os.path.join(RC, "packaging", "aikb_entry.py")],
    pathex=[os.path.join(RC, "app")],
    binaries=[],
    datas=[(os.path.join(RC, "app", "aikb_app", "ui"), "aikb_app/ui")],
    hiddenimports=["aikb_app.linux_runtime", "aikb_app.storage", "webview.platforms.gtk"],
    hookspath=[],
    hooksconfig={"gi": {"icons": ["Adwaita"], "themes": ["Adwaita"], "languages": ["en_US"],
                        "module-versions": {"Gtk": "3.0"}}},
    runtime_hooks=[],
    excludes=["webview.platforms.cocoa", "webview.platforms.winforms", "webview.platforms.edgechromium",
              "webview.platforms.mshtml", "PyQt5", "PyQt6", "PySide6", "qtpy", "tkinter", "pytest"],
    noarchive=False,
    optimize=0,
)
# Use the host's GTK/WebKit2GTK stack (see M0 system-gtk REPORT): keep only Python's own runtime
# libraries plus libgirepository-1.0, and drop bundled GTK data so the host's wins.
_KEEP_LIBS = re.compile(r"^lib(python3|ffi|z|expat|mpdec|bz2|lzma|crypto|ssl|uuid|girepository-1\.0)\b")
def _keep_binary(entry):
    dest = entry[0]
    if "/" in dest or not dest.startswith("lib"):
        return True
    return bool(_KEEP_LIBS.match(dest))
a.binaries = [b for b in a.binaries if _keep_binary(b)]
a.datas = [d for d in a.datas if not d[0].startswith(("lib/gdk-pixbuf", "lib/girepository", "share/", "etc/"))]
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="AIKB", debug=False, bootloader_ignore_signals=False,
          strip=False, upx=False, console=False, disable_windowed_traceback=False, target_arch=None)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="AIKB")
