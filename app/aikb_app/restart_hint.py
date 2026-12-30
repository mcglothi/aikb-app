"""Remember which assistants are waiting for a restart on each computer."""
from contextlib import suppress
import time

from aikb_app import first_steps, platform_dirs
from aikb_app.memory_store import _app_lock


def _folder():
    return platform_dirs.state_dir() / "restart-hints"


def _path(place, assistant):
    return _folder() / (first_steps._short(f"{place or ''}\0{assistant}") + ".json")


def changed(computer, assistant):
    since = time.time_ns()
    with suppress(OSError, ValueError):
        place = getattr(computer, "place", None)
        if place:
            from aikb_app.harnesses import Refused, _command, _known, _settings
            try:
                previous = computer.before(assistant)
                if previous is not None:
                    h = _known(assistant)
                    if _command(_settings(h, computer.read(h))[1]) == previous:
                        return
            except Refused:
                return
        folder = _folder()
        folder.mkdir(parents=True, exist_ok=True)
        with _app_lock(folder, wait=True):
            path = _path(place, assistant)
            pending = first_steps._read(path).get("since")
            if not isinstance(pending, int) or pending < since:
                first_steps._write(path, dict(place=place, id=assistant, since=since))


def waiting():
    return [row for path in sorted(_folder().glob("*.json"))
            if isinstance((row := first_steps._read(path)).get("since"), int)]


def clear(place, assistant, *, started=None, since=None):
    with suppress(OSError, ValueError):
        folder = _folder()
        if not folder.is_dir():
            return
        with _app_lock(folder, wait=True):
            path = _path(place, assistant)
            pending = first_steps._read(path).get("since")
            if isinstance(pending, int) and (started is None or pending < started) and (since is None or pending == since):
                path.unlink(missing_ok=True)
