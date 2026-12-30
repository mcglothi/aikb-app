"""The apps inside WSL, seen from AIKB on Windows. They start the Windows AIKB, so both sides share one memory and the same access.

Everything goes to a plain `sh` in there through its input, because Windows and WSL do not agree on how to quote arguments.
"""
import base64
from pathlib import PurePosixPath
import re
import shlex
import subprocess
import sys

from aikb_app import harnesses, platform_dirs
from aikb_app.harnesses import HARNESSES, Refused
from aikb_app.wsl_importer import core

WINDOWS_ONLY = {"claude-desktop", "cursor", "vscode", "windsurf"}  # their settings are on the Windows side
VARIABLES = sorted({h.env[0] for h in HARNESSES if h.env} | {"XDG_CONFIG_HOME", "AIKB_ROOT"})
MORE = (".local/bin", "bin", ".npm-global/bin", ".bun/bin", ".volta/bin", ".claude/local")
MISSING, CHANGED = 44, 45
QUIET = dict(creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def places():
    if sys.platform != "win32":
        return []
    try:
        return core.list_distros(lambda *a, **k: subprocess.run(*a, **k, **QUIET))
    except core.ImportRefused:
        return []


def computer(place):
    if place not in places():
        raise Refused("AIKB cannot find that Linux system in WSL.")
    return WslComputer(place)


class WslComputer:
    """Answers the same questions as harnesses.Computer."""

    def __init__(self, distro, starter=None):
        self.place = distro
        self.tag = "-wsl-" + re.sub(r"[^A-Za-z0-9.-]", "_", distro)
        self.starter = starter or ["wsl.exe", "-d", distro, "-e"]
        self.about, self.programs, self.exe = {}, {}, None

    def _sh(self, script, timeout=90):
        try:
            done = subprocess.run([*self.starter, "sh"], input=script.encode(), capture_output=True, timeout=timeout, **QUIET)
        except (OSError, subprocess.SubprocessError):
            raise Refused("WSL does not answer. Start your Linux system once, then try again.") from None
        return done.returncode, done.stdout

    def _ask(self):
        """Where things are in there, as the person's own terminal sees them."""
        if self.about:
            return self.about
        tell = " ".join(["printf 'aikb:%s=%s\\n'", *(f'{v} "${v}"' for v in ("HOME", "PATH", *VARIABLES))])
        exe = platform_dirs.mcp_command("any")[0]
        ask = [f"{who} -lic {shlex.quote(tell)} </dev/null 2>/dev/null" for who in ('"${SHELL:-/bin/bash}"', "/bin/bash")]
        shell = f"""said=$({ask[0]})
case "$said" in *aikb:HOME=/*) ;; *) said=$({ask[1]}) ;; esac
printf '%s\\n' "$said\""""
        code, out = self._sh(f"{shell}\nprintf 'aikb:EXE=%s\\n' \"$(wslpath -u {shlex.quote(exe)})\"\n")
        found = dict(re.findall(r"^aikb:([A-Z_]+)=(.*?)\r?$", out.decode("utf-8", "replace"), re.M))
        if not found.get("HOME", "").startswith("/") or not found.get("EXE", "").startswith("/"):
            raise Refused("AIKB could not look inside WSL. Start your Linux system once, then try again.")
        here = [p for p in found.get("PATH", "").split(":") if p.startswith("/") and not p.startswith("/mnt/")]  # not the Windows programs
        found["PATH"] = ":".join(dict.fromkeys([*here, *(f"{found['HOME']}/{m}" for m in MORE), "/usr/local/bin", "/usr/bin", "/bin"]))
        self.about, self.exe = found, found["EXE"]
        names = sorted({h.program for h in self.known() if h.program})
        out = self._sh(self._env() + "\n".join(f'printf "aikb:%s=%s\\n" {n} "$(command -v {n})"' for n in names) + "\n")[1]
        self.programs = {n: p for n, p in re.findall(r"^aikb:([a-z-]+)=(/.*?)\r?$", out.decode("utf-8", "replace"), re.M)}
        return found

    def _env(self):
        about = self._ask()
        return "".join(f"export {v}={shlex.quote(about[v])}\n" for v in ("PATH", *VARIABLES) if about.get(v)) + "cd ~ || exit 1\n"

    def known(self):
        return [h for h in HARNESSES if h.id not in WINDOWS_ONLY]

    def file(self, h):
        about = self._ask()
        moved = about.get(h.env[0]) if h.env else None
        if moved:
            return PurePosixPath(moved) / h.env[1]
        return PurePosixPath(about["HOME"]) / h.file

    def real(self, h):
        file = shlex.quote(str(self.file(h)))
        code, out = self._sh(f"readlink -f {file} || printf '%s\\n' {file}\n")
        if code or not out.strip():
            raise OSError("cannot read")
        return out.decode("utf-8", "surrogateescape").rstrip("\r\n")

    def runs_1x(self, root):
        if "AIKB_ROOT" in root:
            root = self._ask().get("AIKB_ROOT", "")
        root = harnesses.home_as_tilde(root)
        if not root.startswith(("/", "~/")):
            return False
        folder = shlex.quote(self._ask()["HOME"] + root[1:] if root.startswith("~") else root)
        code, out = self._sh(f"[ -d {folder}/_tools/memory-pipeline ] || exit {MISSING}\n[ ! -e {folder}/.aikb/workspace.json ] || cat {folder}/.aikb/workspace.json\n")
        return code == 0 and harnesses.before_2(out)

    def program(self, h):
        self._ask()
        return self.programs.get(h.program)

    def exists(self, h):
        return self._sh(f"[ -e {shlex.quote(str(self.file(h)))} ]\n")[0] == 0

    def read(self, h, limit=None):
        file = shlex.quote(str(self.file(h)))
        if limit is not None:
            code, out = self._sh(f"[ -e {file} ] || {{ [ ! -L {file} ] && exit {MISSING}; exit 1; }}\n"
                                 f"[ -f {file} ] || exit 1\nhead -c {limit + 1} {file}\n")
        else:
            code, out = self._sh(f"[ -e {file} ] || exit {MISSING}\ncat {file}\n")
        if code not in (0, MISSING):
            raise OSError("cannot read")
        return out if code == 0 else None if limit is not None else b""

    def save(self, h, raw, new):
        """Put new bytes in place of raw, all or nothing, if the file still holds raw. In one go, so nothing comes between."""
        code, _ = self._sh(f"""set -e
umask 077
f={shlex.quote(str(self.file(h)))}
mkdir -p "$(dirname "$f")"
[ ! -L "$f" ] || f=$(readlink -f "$f")
t="$f.aikb-$$"
trap 'rm -f "$t" "$t.was"' EXIT
printf %s {base64.b64encode(new).decode()} | base64 -d > "$t"
printf %s '{base64.b64encode(raw).decode()}' | base64 -d > "$t.was"
if [ -e "$f" ]; then
  mode=$(stat -c %a "$f" 2>/dev/null || stat -f %Lp "$f")
  chmod "$mode" "$t"
  cmp -s "$f" "$t.was" || exit {CHANGED}
else
  [ ! -s "$t.was" ] || exit {CHANGED}
fi
mv -f "$t" "$f"
""")
        if code == CHANGED:
            raise Refused("The settings changed just now. Try again.")
        if code:
            raise OSError("cannot write")

    def run(self, h, args):
        program = self.program(h)
        if not program:
            raise Refused(f"AIKB cannot find the {h.program} command in WSL.")
        return self._sh(self._env() + shlex.join([program, *args]) + " </dev/null\n")[0] == 0

    def command(self, assistant):
        self._ask()
        return [self.exe, *platform_dirs.mcp_command(assistant)[1:-2], "--wsl-place", self.place, "--assistant", assistant]

    def before(self, assistant):
        """What AIKB wrote until 2.0.0-rc.3. It works the same, so nobody has to connect again."""
        return [self.exe, *platform_dirs.mcp_command(assistant)[1:]]

    def start(self, command):
        return [*self.starter, *command]
