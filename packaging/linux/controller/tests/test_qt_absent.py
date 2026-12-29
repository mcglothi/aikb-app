import json
from pathlib import Path
import subprocess
import sys


def test_qt_probe_without_site_packages():
    result = subprocess.check_output(
        [sys.executable, "-E", "-S", "-c",
         "import json; from src.linux_runtime import _default_qt_probe; "
         "print(json.dumps(_default_qt_probe()))"],
        cwd=Path(__file__).resolve().parents[1],
    )
    probe = json.loads(result)
    assert not probe["available"]
    assert probe["missing"] == ["qtpy", "PyQt6-WebEngine or PySide6"]
