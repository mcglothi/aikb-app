"""Optional permission to use AIKB in each assistant's own settings."""
from contextlib import suppress
from dataclasses import replace
from fnmatch import fnmatchcase
import json
import re
import tomllib

from aikb_app import agent_messages, first_steps, meld, platform_dirs, restart_hint
from aikb_app.harnesses import BY_ID, Refused, _command, _keep_copy, _look, _ours, _save_json, _settings, _token
from aikb_app.m1.mcp_adapter import TOOL_SPECS
from aikb_app.memory_store import _app_lock


def _file(app, **changes):
    return replace(BY_ID[app], id=app.removesuffix("-code") + "-permissions", edit=True, **changes)


CODEX_KEY = "default_tools_approval_mode"
CODEX_LINE = b'default_tools_approval_mode = "approve"'
HEADER = re.compile(rb"(?m)^\[mcp_servers\.aikb\][ \t]*(?:#[^\r\n]*)?(\r?\n|$)")
SETTINGS = {
    "claude-code": (_file("claude-code", file=".claude/settings.json",
                          env=("CLAUDE_CONFIG_DIR", "settings.json"), key="permissions"), "mcp__aikb__*"),
    "codex": (_file("codex"), CODEX_LINE.decode()),
    "antigravity": (_file("antigravity", file=".gemini/antigravity-cli/settings.json",
                          key="permissions"), "mcp(aikb/*)"),
    "gemini-cli": (_file("gemini-cli"), '"trust": true'),
}
SAME_FILE = {app for app, (h, _) in SETTINGS.items() if h.file == BY_ID[app].file}
LIMIT = 1_000_000
TOOLS = tuple("mcp__aikb__" + spec["name"] for spec in TOOL_SPECS + agent_messages.TOOLS + meld.TOOLS)
ERRORS = (OSError, ValueError, RecursionError)


def _blocks(app, rule):
    if app == "antigravity":
        return rule == "mcp(*)" or bool(re.fullmatch(r"mcp\(aikb/[^)]+\)", rule))
    name = rule.partition("(")[0].strip()
    return (name == "mcp__aikb" or name.startswith("mcp__aikb__")
            or any(fnmatchcase(tool, name) for tool in TOOLS))


def _policy(app, h, raw, rule):
    data, entry = _settings(h, raw)
    if h.key == "permissions":
        policy = data.setdefault(h.key, {})
        for key in ("allow", "deny", "ask"):
            rules = policy.get(key, [])
            if not isinstance(rules, list) or not all(isinstance(item, str) for item in rules):
                raise ValueError
        allow = policy.setdefault("allow", [])
        blocked = any(_blocks(app, item) for key in ("deny", "ask") for item in policy.get(key, []))
        on = rule in allow or (app == "claude-code" and "mcp__aikb" in allow)
        return data, allow, rule in allow, "blocked" if blocked else "on" if on else "off", ""

    if entry is not None and not isinstance(entry, dict):
        raise ValueError
    policy = entry if entry is not None else {}
    key, value = (CODEX_KEY, "approve") if app == "codex" else ("trust", True)
    exact = type(policy.get(key)) is type(value) and policy[key] == value
    state = "on" if exact else "choice" if key in policy else "off"
    note = ""
    if app == "codex":
        if entry is not None and len(list(HEADER.finditer(raw))) != 1:
            state = "choice" if state == "choice" else "manual"
        if any(mode != "approve" for mode in _codex_tool_modes(policy).values()):
            note = "Codex uses your individual tool settings first. Some tools may still ask."
    return data, policy, exact, state, note


def _codex_bytes(raw, expected, wanted):
    headers = list(HEADER.finditer(raw))
    if wanted and len(headers) != 1:
        raise ValueError
    header = headers[0] if len(headers) == 1 else None
    if wanted:
        end = header.end()
        eol = header[1]
        new = raw[:end] + CODEX_LINE + eol + raw[end:] if eol else raw + b"\n" + CODEX_LINE
    else:
        # The app can reformat the table when it reconnects.
        lines = re.finditer(rb"(?m)^[ \t]*default_tools_approval_mode[ \t]*=[^\r\n]*(?:\r?\n|$)", raw)
        for line in lines:
            start = line.start()
            if header and line[0] == CODEX_LINE and start == header.end() == len(raw) - len(CODEX_LINE):
                start -= len(header[1])
            candidate = raw[:start] + raw[line.end():]
            with suppress(ValueError):
                if repr(tomllib.loads(candidate.decode())) == repr(expected):
                    return candidate
        raise ValueError
    parsed = tomllib.loads(new.decode())
    entry = parsed.get("mcp_servers", {}).get("aikb", {})
    if CODEX_KEY not in entry:
        raise ValueError
    entry[CODEX_KEY] = entry.pop(CODEX_KEY)
    if repr(parsed) != repr(expected):
        raise ValueError
    return new


def _aikb_entry(entry):
    command = _command(entry)
    return bool(command) and _ours(entry, command[-1])


def _codex_tool_modes(policy):
    tools = policy.get("tools", {})
    return {name: tool["approval_mode"] for name, tool in tools.items()
            if isinstance(tool, dict) and "approval_mode" in tool} if isinstance(tools, dict) else {}


def _restore_codex_choices(computer, real, default, modes):
    h, _ = SETTINGS["codex"]
    with _locked(h):
        raw, checked_real, (data, policy, _, _, _) = _read("codex", computer)
        if checked_real != real:
            raise ValueError
        current_modes = _codex_tool_modes(policy)
        if policy.get(CODEX_KEY) == "approve" and (default != "approve"
                or any(current_modes.get(name) != mode for name, mode in modes.items())):
            del policy[CODEX_KEY]
            without_approval = _codex_bytes(raw, data, False)
            computer.save(h, raw, without_approval)
            raw = without_approval
        lines = []
        if default not in (None, "approve") and CODEX_KEY not in policy:
            policy[CODEX_KEY] = default
            lines.append(f"{CODEX_KEY} = {json.dumps(default, ensure_ascii=False)}")
        for name, mode in modes.items():
            tools = policy.setdefault("tools", {})
            if not isinstance(tools, dict) or not isinstance(mode, str):
                raise ValueError
            tool = tools.setdefault(name, {})
            if not isinstance(tool, dict):
                raise ValueError
            if "approval_mode" not in tool:
                tool["approval_mode"] = mode
                lines.append(f"tools.{json.dumps(name, ensure_ascii=False)}.approval_mode = {json.dumps(mode, ensure_ascii=False)}")
        if not lines:
            return
        headers = list(HEADER.finditer(raw))
        if len(headers) != 1 or not headers[0][1]:
            raise ValueError
        header = headers[0]
        eol = header[1]
        end = header.end()
        new = raw[:end] + eol.join(line.encode() for line in lines) + eol + raw[end:]
        if len(new) > LIMIT or tomllib.loads(new.decode()) != data or computer.real(h) != real:
            raise ValueError
        computer.save(h, raw, new)


def _owner(computer, h, real):
    place = getattr(computer, "place", None)
    return platform_dirs.state_dir() / h.id / (first_steps._short(f"{place or ''}\0{real}") + ".json")


def _read(app, computer):
    h, rule = SETTINGS[app]
    raw = computer.read(h, limit=LIMIT)
    if raw is not None and (len(raw) > LIMIT or (app != "codex" and not raw.strip())):
        raise ValueError
    raw = raw or b""
    real = computer.real(h)
    return raw, real, _policy(app, h, raw, rule)


def look(app, computer):
    h, rule = SETTINGS[app]
    result = dict(file=str(computer.file(h)), text=json.dumps(rule) if h.key == "permissions" else rule)
    try:
        raw, real, (_, _, exact, state, note) = _read(app, computer)
        return dict(result, state=state, note=note, removable=exact and _owned(computer, h, real),
                    token=_token(h, raw, real, computer))
    except (*ERRORS, Refused):
        return dict(result, state="unreadable")


def _owned(computer, h, real):
    return bool(first_steps._read(_owner(computer, h, real)).get("added"))


def _locked(h):
    folder = platform_dirs.state_dir() / h.id
    folder.mkdir(parents=True, exist_ok=True)
    return _app_lock(folder, wait=True)


def _edit(app, computer, wanted, token=None, *, disconnecting=False):
    h, rule = SETTINGS[app]
    name = BY_ID[app].name
    with _locked(h):
        real = computer.real(h)
        owner = _owner(computer, h, real)
        owned = _owned(computer, h, real)
        if not wanted and not owned:
            return False
        try:
            raw, checked_real, (data, policy, exact, state, _) = _read(app, computer)
            if checked_real != real or (not disconnecting and token != _token(h, raw, real, computer)):
                raise Refused(f"{name}'s settings changed. Look at them again first.")
            if wanted and state != "off":
                if state == "on":
                    return False
                if state == "choice":
                    raise Refused(f"You already chose an AIKB permission in {name}'s settings.")
                if state == "blocked":
                    raise Refused(f"{name}'s settings already ask or block AIKB.")
                raise ValueError
            if not wanted and not exact:
                owner.unlink(missing_ok=True)
                return False
            if h.key == "permissions":
                (policy.append if wanted else policy.remove)(rule)
            else:
                key, value = (CODEX_KEY, "approve") if app == "codex" else ("trust", True)
                if wanted:
                    policy[key] = value
                else:
                    del policy[key]
            new = _codex_bytes(raw, data, wanted) if app == "codex" else None
            if new is not None and len(new) > LIMIT:
                raise ValueError
            if computer.real(h) != real:
                raise Refused(f"{name}'s settings changed. Look at them again first.")
            _keep_copy(h, raw, computer)
            if wanted and not owned:
                first_steps._write(owner, {"added": True})
            try:
                if new is None:
                    _save_json(h, computer, raw, data, limit=LIMIT)
                else:
                    computer.save(h, raw, new)
            except Exception:
                if wanted and not owned:
                    owner.unlink(missing_ok=True)
                raise
            restart_hint.changed(computer, app)
            if not wanted:
                owner.unlink(missing_ok=True)
            return True
        except (ValueError, RecursionError):
            raise Refused(f"AIKB cannot change {name}'s permission safely. Copy the line from its settings panel.") from None


def change(app, computer, wanted, token):
    if app not in SETTINGS:
        raise Refused("AIKB cannot set permissions for this app.")
    h = BY_ID[app]
    if _look(h, computer, computer.command(app))[0] != "connected":
        raise Refused(f"Connect {h.name} first.")
    changed = _edit(app, computer, wanted, token)
    note = look(app, computer).get("note", "") if wanted else ""
    message = (note or f"{h.name} can use AIKB without asking.") if wanted else (
        f"Took AIKB's permission out of {h.name}'s settings." if changed else
        f"No AIKB-added permission to remove from {h.name}.")
    return dict(status="ok", message=message)


def before_connect(app, computer, selection):
    if app not in SETTINGS:
        return None
    h, _ = SETTINGS[app]
    raw, real, (_, policy, exact, state, _) = _read(app, computer)
    owned = _owned(computer, h, real)
    if selection is not None or owned or app == "codex":
        modes = _codex_tool_modes(policy) if app == "codex" and selection is None else {}
        default = policy.get(CODEX_KEY) if app == "codex" else None
        mine = app != "codex" or _aikb_entry(policy)
        if not mine:  # another program under our name: what it was allowed is not for AIKB
            modes = {name: mode for name, mode in modes.items() if mode != "approve"}
            default = None if default == "approve" else default
        restore = app == "codex" and mine and owned and exact and not modes
        stale = owned and (not exact or bool(modes))
        return _token(h, raw, real, computer), real, state, restore, stale, default, modes
    return None


def after_connect(app, computer, selection, before, *, defer=False):
    name = BY_ID[app].name
    asked = selection is not None
    if before is None:
        return (f" AIKB could not check the permission in {name}'s settings." if asked else ""), None
    previous_token, real, previous_state, restore, stale_owner, default, modes = before
    h, _ = SETTINGS[app]
    try:
        if computer.real(h) != real:
            raise Refused(f"{name}'s permission settings changed. Open its row and look again.")
        if stale_owner:
            with _locked(h):
                _, checked_real, (_, _, exact, _, _) = _read(app, computer)
                if checked_real == real and not exact:
                    _owner(computer, h, real).unlink(missing_ok=True)
        if asked and selection != previous_token:
            raise Refused(f"{name}'s permission settings changed. Open its row and look again.")
        if app == "codex" and not asked and not restore:
            try:
                _restore_codex_choices(computer, real, default, modes)
            except (*ERRORS, Refused, TypeError):
                return " AIKB could not restore your Codex tool approval settings. It did not add automatic approval.", None
        current = look(app, computer)
        if not asked and (not restore or current["state"] != "off"):
            return "", None
        if previous_state in ("choice", "blocked", "unreadable", "manual") or (
                previous_state == "on" and not restore and current["state"] != "on"):
            if previous_state == "choice":
                raise Refused(f"You already chose an AIKB permission in {name}'s settings.")
            if previous_state == "blocked":
                raise Refused(f"{name}'s settings already ask or block AIKB.")
            raise Refused(f"Open {name}'s row to see the permission line.")
        token = current.get("token") if app in SAME_FILE else previous_token
        if asked and defer:
            if token is None:
                raise Refused(f"AIKB cannot read {name}'s permission settings.")
            return "", token
        message = change(app, computer, True, token)["message"]
        return ("" if defer else " " + message), None
    except Refused as error:
        return f" AIKB could not set the permission. {error}", None
    except ERRORS:
        return f" AIKB could not save the permission in {name}'s settings.", None


def after_disconnect(app, computer, had_permission):
    if app not in SETTINGS:
        return ""
    try:
        h, _ = SETTINGS[app]
        if _owned(computer, h, computer.real(h)):
            removed = _edit(app, computer, False, disconnecting=True)
            if removed or had_permission:
                return " AIKB's permission is gone too."
        return ""
    except (*ERRORS, Refused):
        return f" AIKB could not take its permission out of {BY_ID[app].name}'s settings."
