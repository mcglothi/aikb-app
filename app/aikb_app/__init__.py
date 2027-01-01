"""AIKB desktop app (2.0 release candidate)."""
VERSION = "2.0.0-rc.9"
APP_NAME = "AIKB"
BUNDLE_ID = "net.timmcg.aikb"

import os as _os

if _os.name == "nt":
    # Windows looks for programs in the current folder first. An assistant starts AIKB in the project it works on, so a
    # git.exe inside a downloaded project would run instead of Git. This runs before anything else and also reaches our helpers.
    _os.environ["NoDefaultCurrentDirectoryInExePath"] = "1"

# An empty or relative entry in the search path means the current folder too, and Windows often has an empty one at the end.
if _os.environ.get("PATH"):
    _os.environ["PATH"] = _os.pathsep.join(p for p in _os.environ["PATH"].split(_os.pathsep) if _os.path.isabs(p.strip('"')))
