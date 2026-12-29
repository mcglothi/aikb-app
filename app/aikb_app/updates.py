"""Is there a newer AIKB? Asked when the person clicks, or as often as they chose. GitHub sees the internet address
and that AIKB asked, and nothing about the person's files."""
import json
import math
import os
import platform
import re
import threading
import time
import uuid
from http.client import HTTPException
from urllib import error, parse, request
import webbrowser

from aikb_app import VERSION, app_settings, platform_dirs

PROJECT = "mcglothi/ai-knowledge-base"
EVERY = {"daily": 86_400, "weekly": 7 * 86_400, "monthly": 30 * 86_400}
FORM = re.compile(r"v?(\d{1,4})\.(\d{1,4})\.(\d{1,4})(?:-rc\.(\d{1,4}))?")


def _key(version):
    found = FORM.fullmatch(version) if isinstance(version, str) else None
    return found and (*map(int, found.groups()[:3]), int(found[4]) if found[4] else 10_000)  # the finished one comes after its betas


def _beats(tag, current):
    """A beta hears about newer betas, a finished version only about finished ones."""
    return bool(_key(tag)) and _key(tag) > _key(current) and ("-rc." in current or "-rc." not in tag)


def look(current=VERSION):
    """(status, tag)."""
    ask = request.Request(f"https://api.github.com/repos/{PROJECT}/releases?per_page=50",
                          headers={"User-Agent": "aikb", "Accept": "application/vnd.github+json"})
    try:
        with request.urlopen(ask, timeout=15) as answer:
            rows = json.loads(answer.read(4_000_000))
    except (OSError, ValueError, HTTPException):
        return "offline", None
    if not isinstance(rows, list):  # a sign-in page of a hotel or company, not GitHub
        return "offline", None
    beta = "-rc." in current
    tags = [r["tag_name"] for r in rows if isinstance(r, dict) and not r.get("draft") and _key(r.get("tag_name")) and (beta or not r.get("prerelease"))]
    newer = [t for t in tags if _beats(t, current)]
    return ("new", max(newer, key=_key)) if newer else ("current", None)


def _file():
    return platform_dirs.state_dir() / "updates.json"


def _last():
    """When GitHub last answered, and the newest version it named."""
    try:
        saved = json.loads(_file().read_text(encoding="utf-8"))
        at, tag = saved["at"], saved["tag"]
        fine = isinstance(at, (int, float)) and not isinstance(at, bool) and math.isfinite(at)
    except (OSError, ValueError, TypeError, KeyError, OverflowError):  # a number too large for a time
        return None, None
    return (at, tag if _key(tag) else None) if fine else (None, None)


def _keep(tag):
    path = _file()
    temp = path.with_name(uuid.uuid4().hex + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(json.dumps({"at": time.time(), "tag": tag}), encoding="utf-8")
        os.replace(temp, path)
    except OSError:
        pass  # it asks again next time
    finally:
        temp.unlink(missing_ok=True)


_ONE = threading.Lock()  # two looks at once would ask GitHub twice


class UpdateOwner:
    """For the window only. The page cannot choose what is opened."""

    def updates_due(self):
        """What the window asks by itself. It reaches GitHub only when the person chose that and the time has come."""
        every = EVERY.get(app_settings.read()["update_check"])
        if not every:
            return dict(status="off")
        with _ONE:
            at, tag = _last()
            if at is None or not 0 <= time.time() - at < every:  # also when the clock was set back
                status, found = look()
                if status != "offline":
                    tag = found
                    _keep(tag)
        if not tag or not _beats(tag, VERSION):  # installed since
            return dict(status="current")
        self.__dict__["_newer"] = tag
        return dict(status="new", version=tag.removeprefix("v"))

    def updates_look(self):
        with _ONE:
            status, tag = look()
            if status != "offline":
                self.__dict__["_newer"] = tag
                _keep(tag)
        words = {"offline": "AIKB could not reach GitHub. Check your connection, then try again.",
                 "current": "You have the newest version.",
                 "new": f"AIKB {(tag or '').removeprefix('v')} is out. Download it and install it over this one. Your AIKB folder stays as it is."}
        return dict(status=status, message=words[status], version=(tag or "").removeprefix("v"))

    def feedback_open(self, kind):
        """Open the form on GitHub. Only the version and the kind of computer go into the address, and the person sends it."""
        ask = {"template": "idea.yml"}
        if kind != "idea":
            system = {"Darwin": "macOS " + platform.mac_ver()[0], "Windows": "Windows " + platform.release()}.get(platform.system(), platform.system())
            ask = {"template": "problem.yml", "setup": f"AIKB {VERSION}, {system}, {platform.machine()}"}
        if webbrowser.open(f"https://github.com/{PROJECT}/issues/new?{parse.urlencode(ask)}"):
            return dict(status="ok")
        return dict(status="error", message=f"Open github.com/{PROJECT}/issues in your browser.")

    def updates_open(self):
        tag = self.__dict__.get("_newer")
        if tag and webbrowser.open(f"https://github.com/{PROJECT}/releases/tag/{parse.quote(tag)}"):
            return dict(status="ok")
        return dict(status="error", message=f"Open github.com/{PROJECT}/releases in your browser.")
