"""Instructions for assistants that AIKB 1.x put in place and that do not work after an upgrade, such as ~/.claude/CLAUDE.md.

It finds the lines, shows them, and takes them out when the person says so. It only ever takes lines out, and can put the file back.
"""
import base64
from contextlib import suppress
from dataclasses import replace
import difflib
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

from aikb_app import archive, filelock, memory_store, messages, note_cache, platform_dirs, restart_hint
from aikb_app.harnesses import Harness, Refused, _action, _read, _save
from aikb_app.legacy_guard import install as guard
from aikb_app.old_guide_lines import KNOWN

LARGEST, LONGEST = 1_000_000, 1000  # bytes in a file, letters in a line
NAMES = {"gemini-cli": "Gemini CLI and Antigravity"}  # both read this file
OWN = ("AGENTS.md", "CLAUDE.md", ".github/copilot-instructions.md", "docs/mind-meld.md")  # in the AIKB itself, with every .md file in these folders:
FOLDERS = ("_agents", "docs/playbooks")

ROOT = r"""(?:\$\{?AIKB_ROOT\}?|(?:~|\$\{?HOME\}?|\$env:USERPROFILE|%USERPROFILE%|[A-Za-z]:|(?<![\w.}])(?=/))[\\/][^\s`'"|&;<>]{0,300}?)"""
TOOLS = "|".join(re.escape(p.rpartition("/")[2]) for p in (*guard.SCRIPTS, *(p for p, how in guard.SHELL.items() if how[3]))
                 if p not in guard.SHARED_HOOKS and not p.endswith("/doctor.py"))  # more text hangs on what the doctor says
SAVES = "AIKB 1.x can no longer save here. Connected apps suggest memories for review or automatic saving."
MELD = r"(?:_runtime[/\\]events[/\\]|docs[/\\](?:playbooks[/\\]cross-agent-)?mind-meld\.md)"
STOP_HOOK = "|".join(re.escape(p.rpartition("/")[2]) for p in sorted(guard.SHARED_HOOKS))
OWNED = re.compile(rf"aikb|_tools/memory-pipeline|runtime_cli\.py|{MELD}|{STOP_HOOK}", re.I)
RULES = (  # (what to look for, why it goes, whether the words are AIKB's own; else AIKB has to be named beside them)
    (re.compile(r"runtime_cli\.py[\"'`]?\s+(?:capture|template-sync|idea\s+(?:add|triage))\b|\bruntime\s+capture\b"), SAVES, True),
    (re.compile(r"runtime_cli\.py[\"'`]?\s+closeout\b"), "Use aikb_progress to wrap up in AIKB 2.0.", True),
    (re.compile(MELD), "Use aikb_mind_meld to see other assistants' progress in AIKB 2.0.", True),
    (re.compile(r"^\s*[-*]?\s*`?--summary`?\s+is\s+required\.?\s*$"), SAVES, False),
    (re.compile(rf"(?:\b(?:python3?|bash|sh)\s[^`|;&]*|\./)(?:{TOOLS})\b"), SAVES, False),
    (re.compile(r"\bwake-up\s+(?:--agent|optional|output\s*(?:->|→))|runtime_cli\.py[\"'`]?\s+wake-up"), "This briefing of 1.x stops when you connect an app. The app searches AIKB instead.", True),
    (re.compile(rf"""git\s+-C\s+["']?{ROOT}["']?\s+(?:add|commit|push)\b"""), "Sync saves and uploads your AIKB. A second way of doing it gets in its way.", False),
    (re.compile(r"MCP mode\b.*\bgithub-aikb\b|\bcreate_or_update_file\b"), "This changes your AIKB on GitHub directly, past AIKB and what you approve.", False),
)
# Lines that are left alone and only shown: reading the files works, but no access rule applies to it, and some say other things too.
OTHER = re.compile(rf"{STOP_HOOK}|_index\.md|_state\.yaml|\bwake-up\b|\bgithub-aikb\b|runtime_cli\.py`?\s+capture\b|(?<![\w-])(?:{TOOLS})\b")
SKIP = {"README.md", "registry.md", "active.md", "onboarding.md", "new-agent-tiered-onboarding.md"}  # for people, not read by assistants
PLACES = re.compile(rf"""({ROOT})[\\/]_(?:tools|agents)[\\/]|["']((?:~|\$\{{?HOME\}}?|\$env:USERPROFILE|%USERPROFILE%|[A-Za-z]:|/)[^"'`\n]{{0,300}}?)[\\/]_(?:tools|agents)[\\/]|git\s+-C\s+(?:["']([^"'`\n]{{2,300}})["']|({ROOT})\s)""")
NAMED = re.compile(r"^.{0,40}\bAIKB\s+Root\b.*", re.M)  # 1.x wrote: **AIKB Root:** `${AIKB_ROOT}` (set per host, e.g. `/Users/ann/AIKB`)
COMMAND = re.compile(r"""`?(?:python3?\s+)?["']?[^\s"'`|;&#<>()]*runtime_cli\.py["']?\s+(?:capture|closeout|wake-up|template-sync|idea\s+(?:add|triage))"""
                     r"""(?:\s+--[\w-]+(?:[\s=]+(?!-)(?:"[^"`$]*"|'[^'`]*'|[^\s"'`|;&#$()]+))?)*\s*`?""")
HEADING, FENCE, ITEM = re.compile(r"(#{1,6})\s"), re.compile(r"\s*(?:(?:[-*+]|\d+[.)])\s+)?(```+|~~~+)"), re.compile(r"\s*(?:[-*+]|\d+[.)])\s")


def _roots(text):
    """The folders of AIKBs that a text names."""
    text = "\n".join(line for line in text.split("\n") if len(line) <= LONGEST)
    named = [root for line in NAMED.findall(text)[:5] for root in re.findall(r"""[`'"]([^`'"]{2,300})[`'"]""", line)]
    return list(dict.fromkeys([*named, *(next(filter(None, hit)) for hit in PLACES.findall(text))]))


def _indent(line):
    line = line.expandtabs(4)
    return len(line) - len(line.lstrip())


def _fences(lines):
    """[(first, last)] of the code blocks."""
    found, start, mark = [], None, ""
    for i, line in enumerate(lines):
        hit = FENCE.match(line)
        if hit and start is None:
            start, mark = i, hit[1]
        elif hit and not ITEM.match(line) and hit[1].startswith(mark) and not line.strip().strip(mark[0]):
            found.append((start, i))
            start = None
    return found, range(len(lines) if start is None else start, len(lines))  # one that is never closed goes on to the end


def plain(line):
    """A line of 1.x without what differs from one AIKB to the next: its folder, the assistant and the repository."""
    line = re.sub(r"""git -C (?:"[^"$`]*"|'[^'`]*'|[^\s;&|<>()`'"]+)""", "git -C R", line)  # nothing here may hide a second command
    line = re.sub(r"""[^\s;&|<>()`'"]*[\\/]_tools/""", "_tools/", line)
    line = re.sub(r"""(--agent )(?:"[^"$`]*"|'[^'`]*'|[\w.-]+)(?=[\s`)]|$)""", r"\1A", line)
    return " ".join(re.sub(r"repo `[\w./{}-]*`", "repo R", line).split())


def _goes_on(line):
    """Whether the command goes on in the next line, in a shell or in PowerShell."""
    line = line.rstrip()
    if FENCE.match(line):
        return False
    return line.endswith(("\\", "&&", "||")) or line.endswith("|") and not line.lstrip().startswith("|") or line.endswith("`") and line.count("`") % 2 == 1


def _ours(rows, in_code=False):
    """Whether AIKB 1.x wrote these lines, or they are one command of 1.x and nothing else. Only these are chosen beforehand: any other line may say more."""
    if not in_code and re.match(r"""\s*["']?(?:(?:python3?|bash|sh|git)\s|[^\s`]*runtime_cli\.py)""", rows[0]):  # it may be a line of a script that only the indent shows
        return False
    if len(rows) == 1 and rows[0].strip() == "See `docs/mind-meld.md`. Load when asked about other agents or avoiding duplicate work.":
        return True
    if all(not row.strip() or _sum(plain(row).encode("utf-8", "surrogatepass"))[:16] in KNOWN for row in rows):
        return True
    return bool(COMMAND.fullmatch(re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", "", " ".join(row.strip().removesuffix("\\") for row in rows)).strip()))


def _written(lines):
    """The lines that a script writes somewhere: from <<EOF to EOF, or to the end if that is missing."""
    found, word = set(), None
    for i, line in enumerate(lines):
        if word is not None:
            found.add(i)
            if line.strip(" \t\r>") == word:
                word = None
        elif len(line) <= LONGEST and (hit := re.search(r"""<<-?\s*(["']?)\\?([A-Za-z_]\w*)\1""", line)):
            word = hit[2]
    return found


def _set_apart(lines, i):
    """Whether line i is so far in that Markdown shows it as code: four columns or more, and not as a list below a list item."""
    here = _indent(lines[i])
    if here < 4:
        return False
    above = next((line for line in reversed(lines[max(0, i - 100):i]) if line.strip() and _indent(line) < here), "")
    return not ITEM.match(above) or here - _indent(above) > 4


def _under(lines, i, fences):
    """The lines that belong to line i, which ends with a colon."""
    after = i + 1
    while after < len(lines) and not lines[after].strip():
        after += 1
    for first, last in fences:
        if first == after:
            return range(first, last + 1)
    if after < len(lines) and ITEM.match(lines[after]) and not ITEM.match(lines[i]) and _indent(lines[after]) >= _indent(lines[i]):  # a list right below
        end = after
        while end < len(lines) and lines[end].strip() and (ITEM.match(lines[end]) or _indent(lines[end]) > _indent(lines[after])):
            end += 1
        return range(i + 1, end)
    end = i + 1
    while end < len(lines) and (not lines[end].strip() or _indent(lines[end]) > _indent(lines[i])):
        end += 1
    return range(i + 1, end)


def _one_sentence(lines, i):
    """Whether this line is part of a sentence that runs over several lines. Taking out half of it would leave nonsense."""
    if re.match(r"\s*(?:(?:python3?|bash|sh|git)\s|\S*runtime_cli\.py\s)", lines[i]):
        return False
    def runs_on(a, b):
        if a < 0 or b >= len(lines) or not lines[a].strip() or not lines[b].strip() or HEADING.match(lines[a]) or FENCE.match(lines[a]) or FENCE.match(lines[b]):
            return False
        return lines[a].rstrip()[-1] not in ".:!?`)|>*\"\\" and bool(re.match(r"\s*[`*_(\"./]*[a-z]", lines[b]))
    return runs_on(i - 1, i) or runs_on(i, i + 1)


def find(text, own=False, stay=()):
    """({line number: why}, [other lines that are worth a look], {lines whose words are not from 1.x}). Counts from 0.
    `own`: a file of the AIKB itself. `stay`: lines that the person wants to keep."""
    lines, stay = text.split("\n"), frozenset(stay)
    (fences, unclosed), gone, mixed = _fences(lines), {}, set()
    block = {i: (first, last) for first, last in fences for i in range(first, last + 1)}
    in_code, written = {*block, *unclosed}, _written(lines)
    own_file = own or bool(OWNED.search(text))
    def named(i):
        first, last = block.get(i, (i, i))
        if lines[i].lstrip().startswith("`--") or lines[i].lstrip(" -*").startswith("`--"):
            return any(RULES[0][0].search(line[:LONGEST]) for line in lines[max(0, i - 6):i])  # more about the command before it
        return own or any(OWNED.search(line[:LONGEST]) for line in lines[first:last + 1])
    for i, line in enumerate(lines):
        if not own_file:
            break
        why = next((why for rule, why, sure in RULES if len(line) <= LONGEST and rule.search(line) and (sure or named(i))), None)
        if why and i not in gone and i not in stay and not HEADING.match(line) and (i in in_code or not _one_sentence(lines, i)):
            rows = [i]
            while rows[0] and _goes_on(lines[rows[0] - 1]):  # one command over several lines
                rows.insert(0, rows[0] - 1)
            while _goes_on(lines[rows[-1]]) and rows[-1] + 1 < len(lines):
                rows.append(rows[-1] + 1)
            if not stay.isdisjoint(rows):
                continue
            gone.update(dict.fromkeys(rows, why))
            after = rows[-1] + 1  # words right below belong to it
            more = after < len(lines) and after not in in_code and re.match(r"\s*[a-z(]", lines[after]) and not any(rule.search(lines[after][:LONGEST]) for rule, _, _ in RULES)
            if more or not written.isdisjoint(rows) or i not in in_code and _set_apart(lines, i) or not _ours([lines[r] for r in rows], i in in_code):
                mixed.update(rows)
    def all_gone(rows):
        rows = [r for r in rows if lines[r].strip()]
        return rows and all(r in gone for r in rows)
    for first, last in [*fences, (unclosed.start, unclosed.stop)]:  # part of a script may mean something else without the rest
        inside = [r for r in range(first + 1, last) if lines[r].strip()]
        if not all(r in gone and r not in mixed for r in inside) or first < len(lines) and _indent(lines[first]) > 3:  # an indented fence may be text in a script
            mixed.update(r for r in inside if r in gone)
    for first, last in fences:
        if not {first, last} & set(stay) and all_gone(range(first + 1, last)):
            gone[first] = gone[last] = next(gone[r] for r in range(first + 1, last) if r in gone)
            if not mixed.isdisjoint(range(first, last)):
                mixed |= {first, last}
    def above(i, rows):
        """Line i has nothing left below it."""
        gone[i] = next(gone[r] for r in rows if r in gone)
        if not mixed.isdisjoint(rows) or not _ours([lines[i]]):
            mixed.add(i)
    for i in reversed(range(len(lines))):  # what only introduced them
        if i not in gone and i not in stay and i not in in_code and lines[i].rstrip().rstrip("*_").endswith(":") and all_gone(_under(lines, i, fences)):
            above(i, _under(lines, i, fences))
    for i in reversed(range(len(lines))):
        level = i not in in_code and i not in stay and HEADING.match(lines[i])
        if level:
            end = next((j for j in range(i + 1, len(lines)) if j not in in_code and (h := HEADING.match(lines[j])) and len(h[1]) <= len(level[1])), len(lines))
            if all_gone(range(i + 1, end)):
                above(i, range(i + 1, end))
    return gone, [dict(line=i + 1, text=line.strip()) for i, line in enumerate(lines) if i not in gone and own_file and len(line) <= LONGEST and OTHER.search(line)], mixed


def without(text, gone):
    return "".join(line for i, line in enumerate(re.findall(r"[^\n]*\n|[^\n]+$", text)) if i not in gone)


def _changes(text, gone, mixed):
    """The lines to take out, in groups that stand together and have one reason."""
    lines, groups = text.split("\n"), []
    for i in sorted(gone):
        last = groups[-1] if groups else None
        if last and last["why"] == gone[i] and last["mixed"] == (i in mixed) and not any(line.strip() for line in lines[last["rows"][-1] + 1:i]):
            last["rows"].append(i)
        else:
            groups.append(dict(why=gone[i], mixed=i in mixed, rows=[i]))
    return [dict(why=g["why"], line=g["rows"][0] + 1, rows=g["rows"], mixed=g["mixed"], text="\n".join(lines[i].rstrip("\r") for i in range(g["rows"][0], g["rows"][-1] + 1))) for g in groups]


class Folder:
    """The AIKB's own folder, asked the way a Computer is."""

    def __init__(self, root):
        self.root = Path(root).resolve()
        self.origin = memory_store.local_origin(self.root)
        self.tag = "-" + hashlib.sha256(str(self.origin).encode("utf-8", "surrogatepass")).hexdigest()[:16]

    def file(self, h):
        return self.root / h.file

    def read(self, h):
        file = self.file(h)
        if any(note_cache.is_link(p.lstat()) for p in (file, *file.parents) if p != self.root and self.root in p.parents and os.path.lexists(p)):
            raise OSError("a link")
        return _read(file)

    def real(self, h):
        return str(self.file(h))  # read() refuses links

    def save(self, h, raw, new):
        with messages._locked(self.root):
            self.read(h)
            _save(self.file(h), raw, new, make_parent=False)


def _guide(h):
    moved = (h.env[0], h.guide.rpartition("/")[2]) if h.env else ()
    return replace(h, id=h.id + "-instructions", name=NAMES.get(h.id, h.name), file=h.guide, env=moved)


def _own(root):
    root = Path(root)
    found = [p for p in OWN if (root / p).is_file()]
    for folder in FOLDERS:
        for here, folders, files in os.walk(root / folder):
            folders[:] = [f for f in folders if not f.startswith(".")]
            found += [(Path(here) / f).relative_to(root).as_posix() for f in files if f.endswith(".md") and f not in SKIP and not f.startswith("_")]
    return sorted(found)


def _sum(raw):
    return hashlib.sha256(raw).hexdigest()


def _kept(real, computer):
    """Where AIKB keeps what it took out of this file. `real` is the file itself: a link may point to another one later."""
    if isinstance(computer, Folder):
        real = computer.origin / Path(real).relative_to(computer.root)
    return platform_dirs.state_dir() / "old-instructions" / (hashlib.sha256(f"{computer.tag}\0{real}".encode("utf-8", "surrogatepass")).hexdigest()[:32] + ".json")


def _steps(path):
    """[(the file before, the file after)] for each time that AIKB took lines out."""
    with suppress(OSError, ValueError, KeyError, TypeError):
        return [(base64.b64decode(s["was"], validate=True), base64.b64decode(s["now"], validate=True)) for s in json.loads(path.read_text(encoding="utf-8"))["steps"]]
    return []


def _keep(path, steps, name="", file=""):
    if not steps:
        return path.unlink(missing_ok=True)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(dir=path.parent)  # mkstemp gives 0600
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dict(name=name, file=file, steps=[{k: base64.b64encode(v).decode() for k, v in (("was", was), ("now", now))} for was, now in steps]), f)
            f.flush()
            os.fsync(f.fileno())
        archive.retry_io(os.replace, temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _undone(raw, steps):
    """The file with the lines in it again, and with what the person changed since. None if both changed the same place."""
    for was, now in reversed(steps):
        if raw == now:
            raw = was
            continue
        with tempfile.TemporaryDirectory() as folder:
            files = [Path(folder) / name for name in ("mine", "base", "other")]
            for file, data in zip(files, (raw, now, was)):
                file.write_bytes(data)
            try:
                done = subprocess.run([filelock.git_executable() or "git", "merge-file", "-p", "-q", *map(str, files)], cwd=folder, stdin=subprocess.DEVNULL, capture_output=True,
                                      timeout=60, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except (OSError, subprocess.SubprocessError):
                return None
        if done.returncode:
            return None
        raw = done.stdout
    return raw


def _taken(steps):
    """The lines that AIKB took out, for a person who has to put them back by hand."""
    rows = []
    for was, now in steps:
        before, after = (x.decode("utf-8", "replace").splitlines() for x in (was, now))
        rows += [line[2:] for line in difflib.ndiff(before, after) if line.startswith("- ")]
    return "\n".join(rows)


def _look(h, computer, elsewhere=None):
    """(what to show, the bytes, the text, the file itself), or None if there is nothing to say about this file."""
    try:
        raw = computer.read(h)
        if len(raw) > LARGEST:
            return None
        text = raw.decode("utf-8")
        gone, others, mixed = find(text, own=isinstance(computer, Folder))
        keeps = (platform_dirs.state_dir() / "old-instructions").is_dir()
        hook = any(re.search(STOP_HOOK, one["text"]) for one in others)
        if not gone and not hook and not keeps:
            return None
        real = computer.real(h)
    except (OSError, ValueError):
        return None
    steps = _steps(_kept(real, computer)) if keeps else []
    if not gone and not hook and not steps:
        return None
    other = elsewhere(text) if elsewhere and gone else None
    return dict(id=h.id, name=h.name, file=str(computer.file(h)), changes=_changes(text, gone, mixed), others=others[:20], changed=bool(steps), taken=_taken(steps),
                elsewhere=other, token=_sum(real.encode("utf-8", "surrogatepass") + b"\0" + raw)), raw, text, real


class GuideOwner:
    """Window only. Assistants have no way to call these."""

    def _from_1x(self):
        with suppress(OSError, ValueError, AttributeError):
            meta = json.loads((Path(self.workspace_dir) / ".aikb/workspace.json").read_text(encoding="utf-8"))
            return meta.get("migrated_from_format") == 1 and bool(meta.get("upgrade_base"))
        return False

    def _guides(self, place):
        computer = self._computer(place)
        def elsewhere(text):
            """Another AIKB that these instructions are for and that still runs on 1.x."""
            return next((root for root in _roots(text)[:8] if computer.runs_1x(root)), None)
        found = [(_guide(h), computer, elsewhere) for h in computer.known() if h.guide]
        if not place:
            here = Folder(self.workspace_dir)
            inside = [g for g in found if here.root in Path(os.path.realpath(computer.file(g[0]))).parents]  # a link to the AIKB's own file
            found = [g for g in found if g not in inside]
            found += [(Harness("aikb:" + p, p, p), here, None) for p in _own(here.root)]
        return found

    def _one(self, guide, place):
        for h, computer, elsewhere in self._guides(place):
            if h.id == guide:
                return h, computer
        raise Refused("AIKB cannot find that file.")

    @_action
    def guides_look(self, place=None):
        """The files with instructions that no longer work, or that AIKB changed."""
        old = self._from_1x()
        seen = [look[0] for g in self._guides(place) if (look := _look(*g))]
        return dict(status="ok", files=[f for f in seen if old or f["changed"]])

    @_action
    def guides_change(self, guide, token, place=None, stay=()):
        """Take out the lines that were shown, but for the ones in `stay`."""
        if not self._from_1x():
            raise Refused("This AIKB does not come from 1.x, so there is nothing to change.")
        h, computer = self._one(guide, place)
        look = _look(h, computer)
        if not look or token != look[0]["token"]:
            raise Refused("This file has changed. Look at it again first.")
        shown, raw, text, real = look
        gone = find(text, own=isinstance(computer, Folder), stay={int(i) for i in stay})[0]
        if not gone:
            return dict(status="ok", message=f"Nothing taken out of {h.name}.")
        new, path = without(text, gone).encode("utf-8"), _kept(real, computer)
        steps = _steps(path)
        _keep(path, [*steps, (raw, new)], h.name, real)  # first, so that there is always a way back
        try:
            computer.save(h, raw, new)
        except BaseException:
            _keep(path, steps, h.name, real)
            raise
        if not isinstance(computer, Folder):
            restart_hint.changed(computer, h.id.removesuffix("-instructions"))
        return dict(status="ok", message=f"Took the old lines out of {h.name}. New chats use the new version.")

    @_action
    def guides_put_back(self, guide, place=None):
        h, computer = self._one(guide, place)
        return self._put_back(h, computer)

    def _put_back(self, h, computer):
        raw, path = computer.read(h), _kept(computer.real(h), computer)
        steps = _steps(path)
        if not steps:
            raise Refused("AIKB has nothing to put back there.")
        was = _undone(raw, steps)
        if was is None:
            raise Refused(f"You changed {h.name} in the same place, so AIKB leaves it alone. The lines it took out are listed there: copy the ones you need.")
        computer.save(h, raw, was)
        with suppress(OSError):
            _keep(path, [])
        if was != raw and not isinstance(computer, Folder):
            restart_hint.changed(computer, h.id.removesuffix("-instructions"))
        return dict(status="ok", message=f"Put the lines back in {h.name}.")

    def guides_all_back(self):
        """Going back to 1.x needs its instructions again. Returns how many files were put back, and the names of those that were not."""
        count, left, folder = 0, [], platform_dirs.state_dir() / "old-instructions"
        if not folder.is_dir() or not any(folder.iterdir()):
            return 0, []
        places, seen = [None], set()
        with suppress(Exception):
            places += self.harness_places().get("places", [])
        for place in places:
            with suppress(Refused, OSError):
                for h, computer, _ in self._guides(place):
                    try:
                        path = _kept(computer.real(h), computer)
                        if path.exists():
                            seen.add(path.name)
                            self._put_back(h, computer)
                            count += 1
                    except (Refused, OSError):
                        left.append(h.name + (f" ({place})" if place else ""))
        for path in sorted(folder.glob("*.json")):  # a link that points elsewhere now, or a WSL that is gone
            if path.name not in seen:
                with suppress(OSError, ValueError, AttributeError):
                    kept = json.loads(path.read_text(encoding="utf-8"))
                    left.append(f"{kept.get('name') or 'a file'} ({kept.get('file') or 'unknown'})")
        return count, left
