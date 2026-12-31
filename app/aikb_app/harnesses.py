"""Connect AIKB to the harnesses on this computer: the programs assistants run in, such as Claude Code or Codex.

HARNESSES is the only place that knows one harness from another. Add a row to support a new one.
Settings files can hold other servers' passwords, so nothing here returns or reports their content.
"""
from contextlib import suppress
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import tomllib

from aikb_app import archive, platform_dirs, restart_hint
from aikb_app.m1.mcp_adapter import validate_assistant_id

NAME = "aikb"


@dataclass(frozen=True)
class Harness:
    id: str
    name: str
    file: str = ""        # its settings, from the home folder; {config} is the system's folder for app settings
    key: str = "mcpServers"
    env: tuple = ()       # (variable that moves the settings, the file's name there)
    program: str = ""     # what to run
    add: tuple = ()       # its own command that adds a server. Without one AIKB edits the file, if `edit`
    remove: tuple = ()
    edit: bool = False
    style: str = "standard"
    note: str = ""        # for the person
    checked: str = ""
    quirks: tuple = ()
    guide: str = ""       # what the person tells every assistant there, from the home folder
    line: str = ""        # where AIKB's own line goes, see always_line.py
    needs_line: bool = False  # measured: it often does not look in AIKB without the line


# `checked` is the version and day we connected and removed AIKB for real. Without it AIKB only shows what to paste.
# `quirks` are for whoever maintains this table. test_harnesses.py, with AIKB_REAL_HARNESSES=1, tries every installed one again.
HARNESSES = (
    Harness("claude-code", "Claude Code", ".claude.json", env=("CLAUDE_CONFIG_DIR", ".claude.json"), program="claude",
            add=("mcp", "add", "--scope", "user", NAME, "--"), remove=("mcp", "remove", "--scope", "user", NAME),
            checked="2.1.349, 2026-12-22", guide=".claude/CLAUDE.md",
            quirks=("Without --scope user it connects one project only.",
                    "Running sessions rewrite .claude.json, so never edit it: use the command.",
                    "Opens with server/discover (MCP 2026-07-28).")),
    Harness("codex", "Codex", ".codex/config.toml", "mcp_servers", ("CODEX_HOME", "config.toml"), "codex",
            ("mcp", "add", NAME, "--"), ("mcp", "remove", NAME), checked="0.178.0, 2026-12-22", guide=".codex/AGENTS.md",
            quirks=("The settings are TOML, and the key is mcp_servers.",)),
    Harness("antigravity", "Antigravity", ".gemini/config/mcp_config.json", program="agy",
            add=("mcp", "add", NAME, "--"), remove=("mcp", "remove", NAME), checked="1.6.2, 2026-12-22", line=".gemini/GEMINI.md", needs_line=True,
            quirks=("Its settings are in .gemini, next to Gemini CLI's but in another file.",
                    "Options go before the name; one after it is refused.",
                    "The model reads what AIKB says only after it decided to use AIKB, so it needs a line in GEMINI.md.")),
    Harness("copilot-cli", "GitHub Copilot CLI", ".copilot/mcp-config.json", env=("COPILOT_HOME", "mcp-config.json"),
            program="copilot", add=("mcp", "add", NAME, "--"), remove=("mcp", "remove", NAME), checked="1.0.31, 2026-12-22",
            guide=".copilot/copilot-instructions.md"),
    Harness("opencode", "OpenCode", ".config/opencode/opencode.json", "mcp", program="opencode", edit=True, style="opencode",
            checked="1.4.6, 2026-12-22", guide=".config/opencode/AGENTS.md",
            quirks=("Its add command asks questions, so AIKB edits the file.", "command is one list with the arguments in it.",
                    "The file may be opencode.jsonc instead, with comments.")),
    Harness("pi", "Pi", ".pi/agent/mcp.json", env=("PI_CODING_AGENT_DIR", "mcp.json"), program="pi",
            add=("mcp", "add", NAME, "--"), remove=("mcp", "remove", NAME), checked="1.10.0, 2026-12-22", guide=".pi/agent/AGENTS.md",
            quirks=("Opens with the older initialize handshake.",)),
    Harness("claude-desktop", "Claude Desktop", "{config}/Claude/claude_desktop_config.json", edit=True,
            note="Claude Code inside the Claude desktop app may use this connection instead of its own. Give both the same access.",
            quirks=("Has no command to add a server. We checked the file's shape, not that the app loads it.",)),
    Harness("gemini-cli", "Gemini CLI", ".gemini/settings.json", program="gemini",
            add=("mcp", "add", "--scope", "user", NAME), remove=("mcp", "remove", "--scope", "user", NAME),
            note="Google moved personal plans to Antigravity in June 2026. Gemini CLI is for API keys and company plans.",
            checked="0.64.0, 2026-12-22", guide=".gemini/GEMINI.md", line=".gemini/GEMINI.md",
            quirks=("Refuses -- after the name. It passes unknown options on to the server.",
                    "Without --scope user it connects one project only.", "Does not start servers in a folder it does not trust.")),
    Harness("cursor", "Cursor", ".cursor/mcp.json", program="cursor"),
    Harness("vscode", "VS Code", "{config}/Code/User/mcp.json", "servers", program="code",
            quirks=("The key is servers, not mcpServers.",)),
    Harness("windsurf", "Windsurf", ".codeium/windsurf/mcp_config.json", program="windsurf"),
    Harness("hermes", "Hermes", ".hermes/config.yaml", "mcp_servers", ("HERMES_HOME", "config.yaml"), "hermes", style="yaml", guide=".hermes/SOUL.md",
            quirks=("The settings are YAML. AIKB does not write YAML.",)),
)
BY_ID = {h.id: h for h in HARNESSES}


class Refused(Exception):
    """Nothing was changed. The text is for the person."""


def home_as_tilde(path):
    return re.sub(r"^(?:\$\{HOME\}|\$HOME|\$env:USERPROFILE|%USERPROFILE%)(?=[\\/])", "~", path, count=1)


class Computer:
    """Where harnesses keep their settings. Tests pass another home."""

    def __init__(self, home=None, env=None):
        self.home = Path(home or Path.home())
        self.env = dict(os.environ if env is None else env)
        if home:  # the variables point at the real settings
            for h in HARNESSES:
                self.env.pop(h.env[0] if h.env else "", None)
            self.env.pop("AIKB_ROOT", None)
            self.env.update(HOME=str(home), USERPROFILE=str(home), APPDATA=str(self.home / "AppData" / "Roaming"),
                            XDG_CONFIG_HOME=str(self.home / ".config"))

    def config(self):
        if sys.platform == "darwin":
            return self.home / "Library" / "Application Support"
        if os.name == "nt":
            return Path(self.env.get("APPDATA") or self.home / "AppData" / "Roaming")
        return Path(self.env.get("XDG_CONFIG_HOME") or self.home / ".config")

    def file(self, h):
        moved = self.env.get(h.env[0]) if h.env else None
        if moved:
            return Path(moved).expanduser() / h.env[1]
        if h.file.startswith("{config}/"):
            return self.config() / h.file.removeprefix("{config}/")
        return self.home / h.file

    def known(self):
        return HARNESSES

    def exists(self, h):
        return self.file(h).exists() or h.file.startswith("{config}/") and self.file(h).parent.is_dir()

    def read(self, h, limit=None):
        path = self.file(h)
        if limit is None:
            return _read(path)
        try:
            if not stat.S_ISREG(path.stat().st_mode):
                raise ValueError
            with path.open("rb") as file:
                return file.read(limit + 1)
        except FileNotFoundError:
            if path.is_symlink():
                raise ValueError from None
            return None

    def save(self, h, raw, new):
        _save(self.file(h), raw, new)

    def command(self, assistant):
        return platform_dirs.mcp_command(assistant)

    def before(self, assistant):
        """An older command that is still good."""
        return None

    def start(self, command):
        """How to start a command there from here."""
        return command

    tag = ""  # tells the copies of two computers' settings apart

    def path(self):
        """An app started from the desktop does not get the PATH a terminal has."""
        more = [self.home / ".local/bin", self.home / "bin", self.home / ".npm-global/bin", self.home / ".bun/bin", self.home / ".volta/bin"]
        if os.name == "nt":
            more.append(self.config() / "npm")
        else:
            more += map(Path, ("/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"))
        return os.pathsep.join([self.env.get("PATH", ""), *map(str, more)]).strip(os.pathsep)

    def real(self, h):
        """The file itself, if this is a link to it."""
        return os.path.realpath(self.file(h))

    def runs_1x(self, root):
        """Whether there is an AIKB in this folder that was not upgraded."""
        root = home_as_tilde(root)
        root = self.home / root[2:] if root.startswith(("~/", "~\\")) else Path(self.env.get("AIKB_ROOT") or "") if "AIKB_ROOT" in root else Path(root)
        return root.is_absolute() and (root / "_tools/memory-pipeline").is_dir() and before_2(_read(root / ".aikb/workspace.json"))

    def program(self, h):
        return shutil.which(h.program, path=self.path()) if h.program else None

    def run(self, h, args):
        program = self.program(h)
        if not program:
            raise Refused(f"AIKB cannot find the {h.program} command.")
        if program.lower().endswith((".cmd", ".bat")) and any(set(a) & set('&|<>^%"!\r\n') for a in (program, *args)):
            raise Refused(f"A folder name has a character that is not safe here. Change the settings in {h.name} yourself.")
        env = {**self.env, "PATH": self.path()}
        if getattr(sys, "frozen", False) and sys.platform.startswith("linux"):  # ours are for AIKB only
            before = env.pop("LD_LIBRARY_PATH_ORIG", None)
            env.pop("LD_LIBRARY_PATH", None)
            env.update({"LD_LIBRARY_PATH": before} if before else {})
        try:
            return subprocess.run([program, *args], cwd=self.home, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=60).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False


def before_2(marker):
    """Whether .aikb/workspace.json, as bytes, says that 1.x may still save there."""
    try:
        return not marker or json.loads(marker.decode("utf-8-sig")).get("format_version") == 1
    except (ValueError, AttributeError):
        return False


def _once(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError  # we would drop one of them
    return dict(pairs)


def _exact(text):
    if repr(float(text)) != text or text in ("nan", "inf"):
        raise ValueError  # we would write it differently
    return float(text)


def _settings(h, raw):
    """The settings and AIKB's entry in them. ValueError if this file is not plain JSON or TOML."""
    if h.style == "yaml":
        raise ValueError
    if h.file.endswith(".toml"):
        data = tomllib.loads(raw.decode("utf-8"))
    else:
        strict = dict(object_pairs_hook=_once, parse_float=_exact, parse_constant=_exact) if h.edit else {}
        data = json.loads(raw.decode("utf-8"), **strict) if raw.strip() else {}
    if not isinstance(data, dict) or not isinstance(data.get(h.key, {}), dict):
        raise ValueError
    return data, data.get(h.key, {}).get(NAME)


def _entry(h, command):
    if h.style == "opencode":
        return {"type": "local", "command": list(command), "enabled": True}
    return {"command": command[0], "args": list(command[1:])}


def _command(entry):
    """What an entry runs, or None."""
    if not isinstance(entry, dict):
        return None
    command, args = entry.get("command"), entry.get("args", [])
    command = command if isinstance(command, list) else [command, *args] if isinstance(args, list) else None
    return command if command and all(isinstance(c, str) for c in command) else None


def _ours(entry, assistant):
    command = _command(entry) or []
    return command[-2:] == ["--assistant", assistant] and (
        command[-3:-2] == ["mcp"] or command[-5:-3] == ["mcp", "--wsl-place"])


def _read(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return b""


def _look(h, computer, command):
    """(state, the file's bytes, AIKB's entry there)."""
    try:
        raw = computer.read(h)
        entry = _settings(h, raw)[1]
    except (OSError, ValueError):
        return "unreadable", b"", None
    if entry is None:
        return "ready", raw, None
    on = entry.get("enabled", True) if isinstance(entry, dict) else True
    actual = _command(entry)
    previous = computer.before(h.id)
    matches = actual == command or (previous is not None and actual == previous)
    return ("connected" if command and matches and on else "different"), raw, entry


def _old_search(h, raw, computer):
    """The name of a search of AIKB 1.x that is still connected here. After the upgrade it only refuses, and looks broken."""
    with suppress(ValueError):
        for name, entry in _settings(h, raw)[0].get(h.key, {}).items():
            found = next(filter(None, (re.fullmatch(r"(.+)/_tools/aikb-search/server\.py", part.replace("\\", "/")) for part in _command(entry) or [])), None)
            if found and name != NAME and re.match(r"/|[A-Za-z]:/", found[1]) and re.fullmatch(r"\w[\w.-]*", name) and not computer.runs_1x(found[1]):
                return name
    return None


def _token(h, raw, command, computer):
    return hashlib.sha256(json.dumps([h.id, command, computer.tag]).encode() + b"\0" + raw).hexdigest()


def snippet(h, command):
    if h.style == "yaml":
        return "\n".join([f"{h.key}:", f"  {NAME}:", f"    command: {json.dumps(command[0])}", f"    args: {json.dumps(command[1:])}"])
    if h.file.endswith(".toml"):
        return f"[{h.key}.{NAME}]\ncommand = {json.dumps(command[0])}\nargs = {json.dumps(command[1:])}"
    return json.dumps({h.key: {NAME: _entry(h, command)}}, indent=2)


def _known(harness_id):
    if harness_id not in BY_ID:
        raise Refused("AIKB does not know this app. Choose Other.")
    return BY_ID[harness_id]


def installed(h, computer):
    return bool(computer.program(h) or computer.exists(h))


def listing(computer):
    """Every harness AIKB knows, and how it stands."""
    result = []
    for h in computer.known():
        here = installed(h, computer)
        command = computer.command(h.id)
        state, raw, entry = _look(h, computer, command) if here else ("not_found", b"", None)
        result.append(dict(id=h.id, name=h.name, note=h.note, state=state,
                           old_search=_old_search(h, raw, computer) if raw else None,
                           reconnect=state == "connected" and _command(entry) != command,
                           can_connect=here and state != "unreadable" and bool(h.edit or h.add and computer.program(h))))
    return result


def preview(harness_id, computer):
    """What Connect would do. Shows AIKB's own entry and nothing else from the file."""
    h = _known(harness_id)
    command = computer.command(h.id)
    state, raw, entry = _look(h, computer, command)
    auto = state != "unreadable" and bool(h.edit or h.add and computer.program(h)) and not platform_dirs.mac_translocated()
    how = "" if not auto else " ".join([h.program, *h.add]) if h.add else "AIKB adds this entry to the file."
    return dict(status="ok", id=h.id, name=h.name, state=state, file=str(computer.file(h)), snippet=snippet(h, command), how=how, note=h.note,
                can_connect=auto, replaces=state == "different", reconnect=state == "connected" and _command(entry) != command,
                foreign=entry is not None and not _ours(entry, h.id),
                token=_token(h, raw, command, computer) if auto else "",
                message="Move AIKB to your Applications folder first, then open it again." if platform_dirs.mac_translocated() else "")


def other(name, computer):
    """Settings for a harness AIKB does not know."""
    try:
        assistant = validate_assistant_id("-".join(name.lower().split()))
    except ValueError:
        raise Refused("Use letters, numbers, dots and dashes for the name.") from None
    if assistant in BY_ID:
        raise Refused(f"{BY_ID[assistant].name} is in the list already.")
    command = computer.command(assistant)
    return dict(status="ok", id=assistant, command=subprocess.list2cmdline(command) if os.name == "nt" and not computer.tag else shlex.join(command),
                snippet=json.dumps({"mcpServers": {NAME: {"command": command[0], "args": command[1:]}}}, indent=2))


def _keep_copy(h, raw, computer):
    """One copy of the settings as they were, for this person's eyes only."""
    if not raw:
        return
    folder = platform_dirs.state_dir() / "harness-backups"
    folder.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=folder)  # mkstemp gives 0600
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    archive.retry_io(os.replace, temp, folder / (h.id + computer.tag + Path(h.file).suffix))


def _save(path, raw, new, *, make_parent=True):
    """Put new bytes in place of raw, all or nothing, if the file still holds raw."""
    path = path.resolve() if path.is_symlink() else path
    if make_parent:
        path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=".aikb-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            os.chmod(temp, stat.S_IMODE(path.stat().st_mode))
        if _read(path) != raw:
            raise Refused("The settings changed just now. Try again.")
        archive.retry_io(os.replace, temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _edit(h, computer, raw, change):
    """Change AIKB's entry in a JSON file. The other settings keep their values, order, indent and line ends."""
    data = _settings(h, raw)[0]
    change(data.setdefault(h.key, {}))
    _save_json(h, computer, raw, data)


def _save_json(h, computer, raw, data, *, limit=None):
    text = raw.decode("utf-8")
    lines = [line for line in text.split("\n")[1:] if line.strip()]
    first = lines[0][:len(lines[0]) - len(lines[0].lstrip(" \t"))] if lines else ""
    new = json.dumps(data, indent=first or 2, ensure_ascii=False) + ("\n" if text.endswith("\n") or not text else "")
    new = new.replace("\n", "\r\n" if "\r\n" in text else "\n").encode("utf-8")
    if limit is not None and len(new) > limit:
        raise Refused("That file is too large for AIKB to change.")
    try:
        matches = json.loads(new, parse_constant=_exact) == data
    except (ValueError, RecursionError):
        matches = False
    if not matches:
        raise Refused("AIKB could not verify the new JSON settings.")
    computer.save(h, raw, new)


def connect(harness_id, token, computer):
    h = _known(harness_id)
    command = computer.command(h.id)
    if platform_dirs.mac_translocated():
        raise Refused("Move AIKB to your Applications folder first, then open it again.")
    state, raw, entry = _look(h, computer, command)
    if state == "connected" and _command(entry) == command:
        return dict(status="ok", message=f"{h.name} is connected already.")
    if state == "unreadable" or not (h.edit or h.add):
        raise Refused(f"AIKB cannot change these settings safely. Copy them into {h.name} yourself.")
    if token != _token(h, raw, command, computer):
        raise Refused(f"{h.name}'s settings have changed. Look at them again before you connect.")
    _keep_copy(h, raw, computer)
    if h.add:
        computer.run(h, [*h.add, *command])
        saved, _, actual = _look(h, computer, command)
        if entry is not None and (saved != "connected" or _command(actual) != command):
            # Some apps refuse to add the same name twice.
            computer.run(h, h.remove)
            left = computer.read(h)
            computer.run(h, [*h.add, *command])
            if _look(h, computer, command)[2] is None:  # the old entry is gone and ours is not there
                _put_back(h, computer, left, raw)
    else:
        _edit(h, computer, raw, lambda servers: servers.update({NAME: _entry(h, command)}))
    saved, _, actual = _look(h, computer, command)
    if saved != "connected" or _command(actual) != command:
        raise Refused(f"{h.name} did not save the connection. Copy the settings into it yourself.")
    restart_hint.changed(computer, h.id)
    return dict(status="ok", message=f"Added to {h.name}. Restart {h.name} to load it.")


def _put_back(h, computer, left, raw):
    try:
        computer.save(h, left, raw)
    except (Refused, OSError):
        raise Refused(f"{h.name} removed its old aikb entry but did not save the new one. "
                      f"Its settings from before are in {platform_dirs.state_dir() / 'harness-backups'}.") from None


def disconnect(harness_id, computer):
    h = _known(harness_id)
    state, raw, entry = _look(h, computer, computer.command(h.id))
    if state == "ready":
        return dict(status="ok", message=f"{h.name} has no AIKB connection.")
    if state == "unreadable":
        raise Refused(f"AIKB cannot read these settings. Remove aikb in {h.name}.")
    if not _ours(entry, h.id):
        raise Refused(f"AIKB did not add this entry. Remove it in {h.name}.")
    if not (h.edit or h.remove and computer.program(h)):
        raise Refused(f"AIKB cannot remove this entry. Remove it in {h.name}.")
    _keep_copy(h, raw, computer)
    if h.remove:
        computer.run(h, h.remove)
    else:
        _edit(h, computer, raw, lambda servers: servers.pop(NAME))
    state, _, entry = _look(h, computer, [])
    if state == "unreadable" or entry is not None:
        raise Refused(f"{h.name} did not remove the connection. Remove it in {h.name}.")
    return dict(status="ok", message=f"Removed from {h.name}.")


def remove_old_search(harness_id, shown, computer):
    """Remove the 1.x search. It was added with the app's own command, or by hand."""
    h = _known(harness_id)
    raw = computer.read(h)
    name = _old_search(h, raw, computer)
    if not name:
        return dict(status="ok", message=f"{h.name} has no 1.x search.")
    if name != shown:
        raise Refused(f"The settings of {h.name} have changed. Look again first.")
    if not (h.edit or h.remove and computer.program(h)):
        raise Refused(f"AIKB cannot remove it. Remove {name} in {h.name}.")
    _keep_copy(h, raw, computer)
    if h.remove:
        computer.run(h, [*h.remove[:-1], name])
    else:
        _edit(h, computer, raw, lambda servers: servers.pop(name))
    if _old_search(h, computer.read(h), computer) == name:
        raise Refused(f"{h.name} did not remove it. Remove {name} in {h.name}.")
    restart_hint.changed(computer, h.id)
    return dict(status="ok", message=f"Removed the 1.x search from {h.name}. Restart {h.name}.")


def answers(command, timeout=30):
    """Whether AIKB answers when started the way the harness will start it. Says nothing about the harness itself."""
    try:
        server = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=Path.home(),
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except OSError:
        return False
    lines = queue.Queue()
    threading.Thread(target=lambda: lines.put(server.stdout.readline()), daemon=True).start()
    meta = {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientCapabilities": {}}
    try:
        server.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "server/discover", "params": {"_meta": meta}}).encode() + b"\n")
        server.stdin.flush()
        return "supportedVersions" in json.loads(lines.get(timeout=timeout))["result"]
    except (OSError, ValueError, KeyError, TypeError, queue.Empty):
        return False
    finally:
        with suppress(OSError):
            server.stdin.close()
        try:
            server.wait(5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait()


def check(harness_id, computer):
    h = _known(harness_id)
    command = computer.command(h.id)
    if _look(h, computer, command)[0] != "connected":
        raise Refused(f"{h.name} is not connected yet.")
    if not answers(computer.start(command)):
        raise Refused(f"{h.name} has the right settings, but AIKB does not answer.")
    return dict(status="ok", message=f"AIKB answers. If {h.name} was open, restart it to load AIKB.")


def _action(method):
    def action(self, *args):
        try:
            return method(self, *args)
        except (Refused, platform_dirs.WorkspaceChanged) as no:
            return dict(status="error", message=str(no))
        except (OSError, ValueError):  # no details: they could quote the file
            return dict(status="error", message="AIKB could not read or change these settings. Nothing else was touched.")
    return action


class HarnessOwner:
    """Window-only. Connecting gives no access: the person grants that separately."""

    computer = None

    def _computer(self, place=None):
        if place:
            from aikb_app import wsl_harnesses
            return wsl_harnesses.computer(place)
        return self.computer or Computer()

    @_action
    def harness_places(self):
        """The Linux systems in WSL. Asking does not start them."""
        from aikb_app import wsl_harnesses
        return dict(status="ok", places=wsl_harnesses.places())

    @_action
    def harness_list(self, place=None):
        from aikb_app import always_line, tool_permission
        computer = self._computer(place)
        rows = listing(computer)
        for row in rows:
            row["line"] = always_line.look(row["id"], computer) if row["state"] == "connected" else None
            if row["id"] in tool_permission.SETTINGS and row["state"] == "connected":
                row["permission"] = tool_permission.look(row["id"], computer)
        return dict(status="ok", harnesses=rows)

    @_action
    def harness_permission(self, wanted, token, place=None):
        from aikb_app import tool_permission
        computer = self._computer(place)
        if isinstance(wanted, list):
            results = [self.harness_permission(dict(id=row["id"], enable=True), row["token"], place)
                       for row in wanted]
            return dict(status="ok" if all(row["status"] == "ok" for row in results) else "error",
                        message=" ".join(row["message"] for row in results), results=results)
        app = wanted["id"]
        try:
            return tool_permission.change(app, computer, wanted["enable"], token)
        except Refused as error:
            return dict(status="error", message=f'{_known(app).name}: {error}')
        except tool_permission.ERRORS:
            return dict(status="error", message=f"AIKB could not save the permission in {_known(app).name}'s settings.")

    @_action
    def restart_hints(self):
        rows = restart_hint.waiting()
        return dict(status="ok", waiting=[dict(row, name=BY_ID[row["id"]].name, since=str(row["since"]))
                                         for row in rows if row.get("id") in BY_ID])

    @_action
    def restart_dismiss(self, rows):
        for row in rows:
            if row["id"] in BY_ID:
                restart_hint.clear(row.get("place"), row["id"], since=int(row["since"]))
        return self.restart_hints()

    @_action
    def harness_preview(self, harness_id, place=None):
        from aikb_app import always_line, tool_permission
        computer = self._computer(place)
        result = preview(harness_id, computer)
        if result["can_connect"] and harness_id in tool_permission.SETTINGS:
            result["permission"] = tool_permission.look(harness_id, computer)
        if result["can_connect"] and _known(harness_id).needs_line:
            line = always_line.look(harness_id, computer)
            if line and line["state"] == "missing":
                result["line"] = line
        return result

    @_action
    def harness_connect(self, harness_id, token, place=None):
        from aikb_app import own_words, tool_permission
        computer = self._computer(place)
        selection = token.get("permission") if isinstance(token, dict) else None
        defer = isinstance(token, dict) and token.get("defer_permission", False)
        if isinstance(token, dict):
            token = token["connection"]
        try:
            before = tool_permission.before_connect(harness_id, computer, selection)
        except (*tool_permission.ERRORS, Refused):
            before = None
        res = connect(harness_id, token, computer)
        permission, pending = tool_permission.after_connect(harness_id, computer, selection, before, defer=defer)
        words = own_words.after_connect(harness_id, computer, getattr(self, "workspace_dir", None), quiet=defer)
        if defer:
            return dict(res, permission_token=pending, permission_failed=bool(permission.strip()),
                        permission_message=permission.strip(),
                        words_failed=bool(words.strip()))
        return dict(res, message=res["message"] + permission + words)

    @_action
    def harness_disconnect(self, harness_id, place=None):
        from aikb_app import always_line, own_words, tool_permission
        computer = self._computer(place)
        had_permission = (harness_id in tool_permission.SAME_FILE
                          and tool_permission.look(harness_id, computer).get("removable"))
        res = disconnect(harness_id, computer)
        if res["status"] != "ok":
            return res
        workspace = getattr(self, "workspace_dir", None)
        message = res["message"] + always_line.after_disconnect(harness_id, computer, workspace)
        message += own_words.after_disconnect(harness_id, computer, workspace)
        message += tool_permission.after_disconnect(harness_id, computer, had_permission)
        restart_hint.clear(place, harness_id)
        h = _known(harness_id)
        words = own_words._place(h)
        with suppress(OSError, ValueError, Refused):
            shared = {other.id for other in own_words._sharing(h, computer)} if words else set()
            for other in computer.known():
                same_line = h.line and other.id != h.id and other.line == h.line
                if (same_line or other.id in shared) and _look(other, computer, computer.command(other.id))[0] != "connected":
                    restart_hint.clear(place, other.id)
        return dict(res, message=message)

    @_action
    def harness_line(self, harness_id, wanted, place=None):
        """Put AIKB's line in the app's own instructions, or take it out."""
        from aikb_app import always_line
        computer = self._computer(place)
        return (always_line.add if wanted else always_line.remove)(harness_id, computer, getattr(self, "workspace_dir", None))

    @_action
    def harness_remove_old(self, harness_id, shown, place=None):
        return remove_old_search(harness_id, shown, self._computer(place))

    @_action
    def harness_check(self, harness_id, place=None):
        return check(harness_id, self._computer(place))

    @_action
    def harness_other(self, name, place=None):
        return other(name, self._computer(place))
