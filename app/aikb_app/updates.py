"""Is there a newer AIKB? Asked when the person clicks, or as often as they chose. GitHub sees the internet address
and that AIKB asked, and nothing about the person's files."""
import json
import math
import os
import platform
import re
import shutil
import subprocess
import sys
import threading
import time
import uuid
from contextlib import suppress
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


_INSTALL = threading.Lock()


def _install_error(message):
    return dict(status="error", message=message)


class UpdateOwner:
    """For the window only. The page cannot choose what is opened."""

    def updates_due(self):
        """What the window asks by itself. It reaches GitHub only when the person chose that and the time has come."""
        from aikb_app import update_install
        can_install = update_install.kind() is not None
        every = EVERY.get(app_settings.read()["update_check"])
        if not every:
            return dict(status="off", can_install=can_install)
        with _ONE:
            at, tag = _last()
            if at is None or not 0 <= time.time() - at < every:  # also when the clock was set back
                status, found = look()
                if status != "offline":
                    tag = found
                    _keep(tag)
            if not tag or not _beats(tag, VERSION):  # installed since
                self.__dict__["_newer"] = None
                return dict(status="current", can_install=can_install)
            self.__dict__["_newer"] = tag
            return dict(status="new", version=tag.removeprefix("v"), can_install=can_install)

    def updates_look(self):
        from aikb_app import update_install
        with _ONE:
            status, tag = look()
            if status != "offline":
                self.__dict__["_newer"] = tag
                _keep(tag)
        can_install = update_install.kind() is not None
        how = ("AIKB can download it, close, and open again by itself." if can_install
               else "Download it and install it over this one.")
        words = {"offline": "AIKB could not reach GitHub. Check your connection, then try again.",
                 "current": "You have the newest version.",
                 "new": f"AIKB {(tag or '').removeprefix('v')} is out. {how} Your AIKB folder stays as it is."}
        return dict(status=status, message=words[status], version=(tag or "").removeprefix("v"),
                    can_install=can_install)

    def _update_busy(self):
        from aikb_app import filelock, folder_change, memory_store, upgrade

        if self._backup_state()["busy"]:
            return True
        workspace = self.workspace_dir
        if memory_store.upgrading(workspace):
            return True
        git = workspace / ".git"
        locks = [folder_change._move_record().with_suffix(".lock"), self.state_dir / "m2/migration.lock"]
        if git.is_dir():
            locks.append(upgrade.lock_path(workspace, git))
        if memory_store._format3_marker(workspace):
            locks.append(memory_store.local_dir(workspace) / "sync.lock")
        for path in locks:
            try:
                with path.open("rb") as handle:
                    filelock.lock_nb(handle.fileno())
                    filelock.unlock(handle.fileno())
            except FileNotFoundError:
                continue
            except (filelock.LockHeld, OSError):
                return True
        return False

    def updates_install(self):
        from aikb_app import update_install

        with _INSTALL:
            if getattr(self, "_update_job", {}).get("step") in ("download", "check", "ready"):
                return _install_error("An update is already in progress.")
            if not update_install.kind():
                return _install_error("This copy of AIKB cannot update itself.")
            tag = getattr(self, "_newer", None)
            if not tag or not _beats(tag, VERSION):
                return _install_error("Check for a newer version before installing an update.")
            if self._update_busy():
                return _install_error("Wait for AIKB to finish its current work, then try again.")
            if self._backup_state()["closing"].is_set():
                return _install_error("The AIKB window is closing.")
            self._update_job = dict(step="download", done=0, total=0, message="Downloading the AIKB update.")
            self._update_cancel = threading.Event()
            self._update_folder = None
            worker = threading.Thread(target=self._download_update, args=(tag,), name="aikb-update")
            worker.start()
            return dict(status="ok")

    def _download_update(self, tag):
        from aikb_app import update_install

        def progress(done, total):
            with _INSTALL:
                self._update_job.update(done=done, total=total)

        folder = None
        try:
            folder = update_install.download(tag, progress=progress, cancelled=self._update_cancel.is_set)
            with _INSTALL:
                self._update_job.update(step="check", message="Checking the AIKB update.")
            version = tag.removeprefix("v")
            if sys.platform == "darwin":
                update_install.check_mac(folder, version)
            with _INSTALL:
                if self._update_cancel.is_set():
                    raise update_install.Cancelled
                self._update_folder, self._update_version = folder, version
                self._update_job.update(step="ready", message="The update is ready to install when AIKB restarts.")
                return
        except update_install.Cancelled:
            step, message = "cancelled", "The update was cancelled."
        except update_install.Refused as exc:
            step, message = "error", str(exc)
        except (OSError, ValueError, RuntimeError, HTTPException, subprocess.SubprocessError):
            step, message = "error", "AIKB could not prepare the update."
        if folder is not None:
            with suppress(OSError):
                shutil.rmtree(folder)
        with _INSTALL:
            if self._update_cancel.is_set():
                step, message = "cancelled", "The update was cancelled."
            self._update_job.update(step=step, message=message)

    def _update_in_use(self):
        """Names of the assistants at work, so that an update can wait for them. A failed look never blocks an update."""
        from aikb_app import harnesses, meld

        with suppress(Exception):
            return [harnesses.BY_ID[key].name if key in harnesses.BY_ID else key for key in meld.in_use(self.workspace_dir)]
        return []

    def updates_install_state(self):
        with _INSTALL:
            job = getattr(self, "_update_job", {}).copy()
        if job:
            return dict(job, in_use=self._update_in_use()) if job["step"] == "ready" else job
        with _INSTALL:
            messages = {"updated": "AIKB was updated. Restart your assistants so they use the new version.", "failed": "AIKB could not install the update. Try again, or use the download page."}
            result = getattr(self, "_update_result", None)
            return dict(step=None, done=0, total=0, result=result,
                        message=messages.get(result, "No update is in progress."))

    def updates_install_cancel(self):
        with _INSTALL:
            step = getattr(self, "_update_job", {}).get("step")
            if step in ("download", "check", "ready") and not getattr(self, "_update_restarting", False):
                self._update_cancel.set()
                if step == "ready":
                    with suppress(OSError):
                        shutil.rmtree(self._update_folder)
                    self._update_folder = None
                    self._update_job.update(step="cancelled", message="The update was cancelled.")
            return dict(status="ok")

    def updates_install_restart(self):
        from aikb_app import update_install

        with _INSTALL:
            if (getattr(self, "_update_job", {}).get("step") != "ready"
                    or getattr(self, "_update_restarting", False)):
                return _install_error("Wait until the update is ready before restarting AIKB.")
            window = self._backup_state()["window"]
            if window is None or self._backup_state()["closing"].is_set():
                return _install_error("Restart the update from the AIKB window.")
            if self._update_busy():
                return _install_error("Wait for AIKB to finish its current work, then try again.")
            try:
                update_install.start(self._update_folder, self._update_version)
            except update_install.Refused as exc:
                return _install_error(str(exc))
            except OSError:
                return _install_error("AIKB could not start the update helper.")
            self._update_restarting = True
        window.destroy()
        return dict(status="ok")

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
