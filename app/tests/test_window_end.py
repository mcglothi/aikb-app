"""A window that closes must not keep AIKB open."""
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from aikb_app import window_end


def page(answer):
    window = SimpleNamespace(events=SimpleNamespace(closed=threading.Event()), evaluate_js=answer)
    window_end.let_go(window)
    return window


def test_answers_and_errors_pass_through():
    assert page(lambda script, callback=None: (script, callback)).evaluate_js("1", callback="x") == ("1", "x")

    def fail(script):
        raise KeyError(script)
    with pytest.raises(KeyError, match="gone"):
        page(fail).evaluate_js("gone")


def test_a_slow_page_is_still_waited_for():
    assert page(lambda script: time.sleep(0.6) or "late").evaluate_js("1") == "late"


def test_a_window_without_events_is_left_alone():
    window = SimpleNamespace(evaluate_js=len)
    window_end.let_go(window)
    assert window.evaluate_js is len


def test_the_process_ends_although_the_page_never_answers():
    code = """
import threading
from types import SimpleNamespace
from aikb_app import window_end
closed = threading.Event()
window = SimpleNamespace(events=SimpleNamespace(closed=closed), evaluate_js=lambda s: threading.Event().wait())
window_end.let_go(window)
threading.Thread(target=lambda: (window.evaluate_js("reply"), print("action done", flush=True))).start()
closed.set()
"""
    ended = subprocess.run([sys.executable, "-c", code], cwd=Path(__file__).resolve().parents[1],
                           capture_output=True, text=True, timeout=20)
    assert (ended.returncode, ended.stdout.strip()) == (0, "action done"), ended.stderr
