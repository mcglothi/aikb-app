"""AIKB desktop app (2.0 release candidate)."""
VERSION = "2.0.0-rc.7"
APP_NAME = "AIKB"
BUNDLE_ID = "net.timmcg.aikb"

import os as _os

if _os.name == "nt":
    # Windows looks for programs in the current folder first. An assistant starts AIKB in the project it works on, so a
    # git.exe inside a downloaded project would run instead of Git. This runs before anything else and also reaches our helpers.
    _os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"
