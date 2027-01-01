"""Settings of this computer that change what AIKB does. Only the window can change them.

secret_check: what happens when text looks like a password or key.
  refuse  it cannot be saved
  ask     the person can save it after a warning (the default)
  off     no check
update_check: how often AIKB asks GitHub for a newer version by itself. "ask" means nobody chose yet, so it does not.
keep_history: keep a compressed copy of the assistants' sessions on this computer (session_history.py).
Hidden instructions are refused whatever this says, and an assistant can only suggest a password when the check is off.
"""
from contextlib import contextmanager
from dataclasses import replace
import json
import os
import time
import uuid

from aikb_app import filelock, platform_dirs
from aikb_app.m1.screening import screen_text

CHOICES = {"secret_check": ("ask", "refuse", "off"), "advanced": (False, True),
           "update_check": ("ask", "daily", "weekly", "monthly", "off"),
           "keep_history": (False, True)}  # the first is the default
WARNING = ("This looks like a password or key. If you save it, it stays readable in your files, in their history and in your repository, "
           "even after you delete it, and every app that may read this place can see it.")
OFF = ("AIKB will save passwords and keys without a word, also when they get into a note or a memory by accident. They stay readable in your files, "
       "in their history and in your repository, even after you delete them. Every app that may read them can see them.")


def _file():
    return platform_dirs.state_dir() / "settings.json"


def read():
    try:
        saved = json.loads(_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        saved = {}
    saved = saved if isinstance(saved, dict) else {}
    return {name: next((c for c in choices if c is saved.get(name) or (isinstance(c, str) and c == saved.get(name))), choices[0])
            for name, choices in CHOICES.items()}


def judge(text, *, owner=True):
    """screen_text, with the person's choice about passwords and keys. In the verdict, "blocked" cannot be saved and "warn" needs a yes."""
    verdict = screen_text(text)
    if verdict.injections_found or not (verdict.secrets_found or verdict.hints_found):
        return verdict
    mode = read()["secret_check"]
    if mode == "off":
        return replace(verdict, status="clean", sanitized_preview=text, reasons=())
    if verdict.secrets_found and mode == "ask" and owner:
        return replace(verdict, status="warn", sanitized_preview=text, reasons=(WARNING,))
    return verdict


def together(text, topic):
    """How a topic and its text read as one: a secret as "door code is 4829", a directive run on.
    Not with a colon, which makes "JavaScript: ..." or "API key: remember to ..." look like code or a key."""
    return f"{topic} is {text}", f"{topic} {text}"


def judge_memory(text, topic="", *, owner=True):
    """judge, for a memory and its topic, also read together: neither half may hide what the whole says."""
    verdict = judge(text, owner=owner)
    if not topic:
        return verdict
    every = [verdict, *(judge(t, owner=owner) for t in (topic, *together(text, topic)))]
    status = next((s for s in ("blocked", "warn") if any(v.status == s for v in every)), "clean")
    return replace(verdict, status=status, reasons=tuple(dict.fromkeys(r for v in every for r in v.reasons)))


@contextmanager
def _one_at_a_time(path):
    """Another window that changes a setting now must not put the old value of this one back."""
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        for turn in range(100):
            try:
                filelock.lock_nb(fd)
                break
            except filelock.LockHeld:
                time.sleep(0.02)
        else:
            raise OSError("another AIKB is changing a setting")
        try:
            yield
        finally:
            filelock.unlock(fd)
    finally:
        os.close(fd)


class SettingsOwner:
    def set_app_setting(self, name, value, sure=False):
        if name not in CHOICES or not any(value is c or (isinstance(c, str) and value == c) for c in CHOICES[name]):
            return {"status": "error", "message": "AIKB does not know that setting."}
        if (name, value) == ("secret_check", "off") and sure is not True:
            return {"status": "confirm", "message": OFF}
        path = _file()
        temp = path.with_name(uuid.uuid4().hex + ".tmp")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with _one_at_a_time(path.with_name("settings.lock")):
                temp.write_text(json.dumps({**read(), name: value}), encoding="utf-8")
                os.replace(temp, path)
        except OSError:
            return {"status": "error", "message": "The setting was not changed. Try again."}
        finally:
            temp.unlink(missing_ok=True)
        return {"status": "ok", "settings": read()}


def _window_preferences(path):
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return saved if isinstance(saved, dict) else {}


@contextmanager
def edit_local_state(path):
    from aikb_app.memory_store import _atomic_write

    path.parent.mkdir(parents=True, exist_ok=True)
    with _one_at_a_time(path.with_suffix(".lock")):
        saved = _window_preferences(path)
        before = json.dumps(saved)
        yield saved
        after = json.dumps(saved)
        if after != before:
            _atomic_write(path, after.encode("utf-8"))


class WindowPreferencesOwner:
    """Window presentation, stored locally and keyed by workspace identity."""

    def window_preferences(self):
        saved = _window_preferences(self.state_dir / "window-preferences.json").get(self.m1.workspace_id)
        return saved if isinstance(saved, dict) else {}

    def set_window_preference(self, name, value):
        if name == "notes-fold":
            valid = (isinstance(value, list) and len(value) == 2 and isinstance(value[0], bool)
                     and isinstance(value[1], list) and all(isinstance(folder, str) for folder in value[1]))
        elif name == "shortcuts":
            valid = (isinstance(value, list) and len(value) == 2 and isinstance(value[0], str) and len(value[0]) <= 20
                     and isinstance(value[1], dict) and len(value[1]) <= 40
                     and all(len(action) <= 20 and (combo is None or isinstance(combo, str) and len(combo) <= 40)
                             for action, combo in value[1].items()))
        else:
            sections = {"inbox", "msg", "meld", "past", "mem", "note", "bot", "sync", "set", "help"}
            valid = (isinstance(name, str) and name.startswith("hide-hint:")
                     and name.removeprefix("hide-hint:") in sections and isinstance(value, bool))
        if not valid:
            return {"status": "error", "message": "AIKB does not know that window preference."}

        path = self.state_dir / "window-preferences.json"
        temp = path.with_name(uuid.uuid4().hex + ".tmp")
        try:
            with _one_at_a_time(path.with_suffix(".lock")):
                saved = _window_preferences(path)
                workspace = self.m1.workspace_id
                current = saved.get(workspace)
                saved[workspace] = {**(current if isinstance(current, dict) else {}), name: value}
                fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(saved, handle)
                os.replace(temp, path)
        except OSError:
            return {"status": "error", "message": "AIKB could not remember this window preference."}
        finally:
            temp.unlink(missing_ok=True)
        return {"status": "ok"}
