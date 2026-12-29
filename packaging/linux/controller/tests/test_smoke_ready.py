import json
import sys
from unittest.mock import Mock

import pytest

from src import app


@pytest.mark.parametrize("args,key", [
    (["--measure-ready"], "first_interactive_ms"),
    (["--idle-seconds", "1"], "ready_ms"),
])
@pytest.mark.parametrize("ready", [True, False])
def test_smoke_requires_ready(monkeypatch, capsys, args, key, ready):
    webview = Mock()
    monkeypatch.setitem(sys.modules, "webview", webview)
    monkeypatch.setattr(app, "check_linux_runtime", lambda **kwargs: {"ready": True})
    clock = Mock()
    clock.perf_counter.side_effect = [0, 0, 0, 0.1, 0.1] if ready else [0, 0, 0, 11]
    monkeypatch.setattr(app, "time", clock)
    window = Mock()
    window.evaluate_js.return_value = ready
    monkeypatch.setattr(webview, "create_window", lambda **kwargs: window)
    monkeypatch.setattr(webview, "start", lambda callback, win, **kwargs: callback(win))
    monkeypatch.setattr(app, "detect_rendering_engine", lambda: {})
    status = app.main(args)
    output = capsys.readouterr()
    window.destroy.assert_called_once_with()
    if ready:
        assert status == 0
        assert json.loads(output.out)[key] == 100
    else:
        assert status == 1
        assert not output.out
        assert "timed out" in output.err
