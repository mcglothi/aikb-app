import os
from pathlib import Path
import subprocess
import time

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/linux/measure_ready.sh"


@pytest.mark.parametrize("mode", ["success", "failure", "hang", "missing"])
def test_ready_launcher(tmp_path, mode):
    app = tmp_path / "mock app"
    app.write_text("""#!/bin/bash
[[ "$*" = "--case fresh --measure-ready" ]] || exit 2
[[ "$MODE" = missing ]] && exit 0
echo '{"first_interactive_ms": 123.0}'
if [[ "$MODE" = hang ]]; then
  sleep 30 &
  echo $! > child
  wait
fi
[[ "$MODE" = success ]]
""")
    app.chmod(0o700)
    result = subprocess.run([SCRIPT, app], cwd=tmp_path, capture_output=True,
                            env=dict(os.environ, AIKB_READY_SECONDS="1", MODE=mode),
                            timeout=5, text=True)
    assert (result.returncode == 0) == (mode == "success")
    assert result.stdout == ('{"first_interactive_ms": 123.0}\n' if mode == "success" else "")
    if mode == "hang":
        child = int((tmp_path / "child").read_text())
        for _ in range(20):
            try:
                os.kill(child, 0)
            except ProcessLookupError:
                break
            time.sleep(0.05)
        else:
            pytest.fail("child survived deadline")
