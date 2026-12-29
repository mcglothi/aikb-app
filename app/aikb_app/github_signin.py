"""Signing in to GitHub through the tool that keeps the sign-in: Git Credential Manager, or GitHub's own `gh`.

AIKB starts the tool, the person signs in on github.com in their browser, and the tool stores the result. AIKB never sees a password.
"""
import os
import re
import subprocess
import threading
import time
import webbrowser

from aikb_app import filelock, remote_privacy

CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4}\b")
DEVICE = "https://github.com/login/device"  # the only page AIKB opens for this, whatever a tool prints
LIMIT = 15 * 60
WORDS = {
    "waiting": "Finish signing in on the GitHub page in your browser. AIKB goes on by itself.",
    "code": "Enter this code on the GitHub page in your browser: {code}",
    "signed_in": "Signed in.",
    "failed": "The sign-in did not finish. Nothing was changed. You can try again.",
    "cancelled": "Sign-in cancelled.",
    "no_tool": "AIKB has no way to sign in to GitHub on this computer yet. Install GitHub's command-line tool from https://cli.github.com, "
               "or connect with an address below if Git already knows your sign-in.",
}


def _quiet(**more):
    return dict(creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **more)


def manager():
    """The Git command for Git Credential Manager, if this Git has it."""
    git = filelock.git_executable()
    if not git:
        return None
    try:
        done = subprocess.run([git, "credential-manager", "--version"], capture_output=True, timeout=20, stdin=subprocess.DEVNULL, **_quiet())
    except (OSError, subprocess.SubprocessError):
        return None
    return [git, "credential-manager"] if done.returncode == 0 else None


def command():
    tool = manager()
    if tool:
        return [*tool, "github", "login", "--browser", "--force"], False
    gh = remote_privacy._tool("gh")
    if gh:
        return [gh, "auth", "login", "--hostname", "github.com", "--web", "--git-protocol", "https", "--skip-ssh-key"], True
    return None, False


def _tools_under(rows, top):
    """Of the running programs [(pid, parent, name)], {pid: parent} of those of Git that `top` started, parents first.
    The browser that they opened is the person's."""
    found, look = {}, [top]
    while look:
        parent = look.pop()
        for pid, above, name in rows:
            if above == parent and pid != top and pid not in found and name.lower().startswith("git"):
                found[pid] = parent
                look.append(pid)
    return found


def _stop_tools(top):
    import ctypes
    from ctypes import wintypes

    class Entry(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("usage", wintypes.DWORD), ("pid", wintypes.DWORD), ("heap", ctypes.c_void_p), ("module", wintypes.DWORD),
                    ("threads", wintypes.DWORD), ("parent", wintypes.DWORD), ("priority", wintypes.LONG), ("flags", wintypes.DWORD), ("name", wintypes.WCHAR * 260)]

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateToolhelp32Snapshot.restype = k.OpenProcess.restype = wintypes.HANDLE
    k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(Entry)]
    k.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4

    def opened(pid):
        """(handle, when it started): Windows gives the number of a program that ended to a new one."""
        handle, times = k.OpenProcess(0x1001, False, pid), [wintypes.FILETIME() for _ in range(4)]  # may end it and ask its times
        if not handle or not k.GetProcessTimes(handle, *map(ctypes.byref, times)):
            return handle, None
        return handle, times[0].dwHighDateTime << 32 | times[0].dwLowDateTime

    listed = int((time.time() + 11644473600) * 10**7)  # now, as Windows counts
    shot = k.CreateToolhelp32Snapshot(2, 0)  # all programs
    if shot in (None, ctypes.c_void_p(-1).value):
        return
    rows, one = [], Entry(size=ctypes.sizeof(Entry))
    more = k.Process32FirstW(shot, ctypes.byref(one))
    while more:
        rows.append((one.pid, one.parent, one.name))
        more = k.Process32NextW(shot, ctypes.byref(one))
    k.CloseHandle(shot)
    first, began = opened(top)
    if first:
        k.CloseHandle(first)
    started = {top: began}
    for pid, parent in _tools_under(rows, top).items():
        handle, when = opened(pid)
        if handle:
            # Started after its parent and before the list was made: then it is the program in the list.
            if when and started.get(parent) and started[parent] <= when <= listed:
                started[pid] = when
                k.TerminateProcess(handle, 1)
            k.CloseHandle(handle)


class SignIn:
    """One sign-in at a time. `look` never waits."""

    def __init__(self):
        self._lock = threading.Lock()
        self._process = self._code = None
        self._cancelled = False
        self._started = 0

    def start(self):
        with self._lock:
            if self._process and self._process.poll() is None:
                return self._waiting()
            line, by_code = command()
            if not line:
                return {"status": "no_tool", "message": WORDS["no_tool"]}
            env = {k: v for k, v in os.environ.items() if k.upper() not in (*remote_privacy.TOKENS, "GH_HOST", "GCM_INTERACTIVE", "GCM_TRACE", "GH_DEBUG")}
            try:
                self._process = subprocess.Popen(line, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                 stderr=subprocess.PIPE if by_code else subprocess.DEVNULL, **_quiet())
            except OSError:
                self._process = None
                return {"status": "failed", "message": WORDS["failed"]}
            self._code, self._cancelled, self._started = None, False, time.monotonic()
            if by_code:
                threading.Thread(target=self._read, args=(self._process,), daemon=True).start()
            return self._waiting()

    def _read(self, process):
        with process.stderr:
            for raw in process.stderr:
                found = CODE.search(raw.decode(errors="replace"))
                if found and not self._code and process is self._process:
                    self._code = found.group()
                    webbrowser.open(DEVICE)

    def _waiting(self):
        text = WORDS["code"].format(code=self._code) if self._code else WORDS["waiting"]
        return {"status": "waiting", "code": self._code, "message": text}

    def look(self):
        with self._lock:
            process = self._process
            if process is None:
                return {"status": "failed", "message": WORDS["failed"]}
            ended = process.poll()
            if ended is None:
                if time.monotonic() - self._started < LIMIT:
                    return self._waiting()
                self._stop()
                ended = 1
            status = "cancelled" if self._cancelled else "signed_in" if ended == 0 else "failed"
            return {"status": status, "message": WORDS[status]}

    def _stop(self):
        if self._process and self._process.poll() is None:
            if os.name == "nt":  # Git starts the sign-in tool as a program of its own, and Windows would leave that running
                try:
                    _stop_tools(self._process.pid)
                except Exception:  # the sign-in itself is still ended below
                    pass
            self._process.terminate()
            try:
                self._process.wait(5)
            except subprocess.TimeoutExpired:
                self._process.kill()

    def cancel(self):
        with self._lock:
            if self._process and self._process.poll() is None:
                self._cancelled = True
                self._stop()
        return {"status": "cancelled", "message": WORDS["cancelled"]}
