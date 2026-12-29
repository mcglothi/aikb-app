# -*- mode: python ; coding: utf-8 -*-
"""AIKB release candidate for Windows x64: AIKB.exe (window) + aikb-cli.exe (console: MCP server and CLI)."""
import os
RC = os.environ["AIKB_RC_ROOT"]
ICON = os.path.join(RC, "packaging", "icons", "aikb.ico")
common = dict(pathex=[os.path.join(RC, "app")], binaries=[],
              datas=[(os.path.join(RC, "app", "aikb_app", "ui"), "aikb_app/ui")],
              hookspath=[], hooksconfig={}, runtime_hooks=[], noarchive=False, optimize=0,
              excludes=["webview.platforms.cocoa", "webview.platforms.gtk", "webview.platforms.qt", "gi",
                        "PyQt5", "PyQt6", "PySide6", "qtpy", "tkinter", "pytest", "sitecustomize"])
gui = Analysis([os.path.join(RC, "packaging", "aikb_entry.py")],
               hiddenimports=["aikb_app.storage", "webview.platforms.edgechromium", "webview.platforms.winforms"], **common)
cli = Analysis([os.path.join(RC, "packaging", "aikb_cli_entry.py")], hiddenimports=["aikb_app.storage"], **common)
gui_exe = EXE(PYZ(gui.pure), gui.scripts, [], exclude_binaries=True, name="AIKB", console=False, upx=False, icon=ICON)
cli_exe = EXE(PYZ(cli.pure), cli.scripts, [], exclude_binaries=True, name="aikb-cli", console=True, upx=False, icon=ICON)
coll = COLLECT(gui_exe, cli_exe, gui.binaries, gui.datas, cli.binaries, cli.datas, upx=False, name="AIKB")
