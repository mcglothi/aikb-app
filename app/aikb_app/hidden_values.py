"""Values in a note that look like a password or key, left out before an assistant gets the note.

The rules in screening hide a whole section and also decide what a search finds, so they stay narrow. These only take
out the value itself, so they can be wider: a table cell, a line below its label, a login pair, a command line.
"""
import re

MARK = "[hidden by AIKB: may be a password or key]"

_STRONG = r"(?:pass(?:word|wd|phrase|code|wort)?s?|pwd?|psk|api[ _-]?keys?|secret[ _-]?keys?|access[ _-]?keys?|auth[ _-]?keys?|private[ _-]?keys?|client[ _-]?secrets?)"
_WEAK = r"(?:tokens?|secrets?|keys?|creds?|credentials?|pins?)"
_NAME = re.compile(rf"(?:[A-Za-z0-9]{{1,40}}[ _.-]){{0,4}}(?:(?P<strong>{_STRONG})|(?P<weak>{_WEAK}))(?:[ _-](?:value|string|\d{{1,3}}))?", re.I)
_CAMEL = re.compile(r"[a-z][A-Za-z0-9]{0,40}(?:(?P<strong>Password|Passwd|Passphrase|ApiKey|SecretKey|AccessKey|ClientSecret)|(?P<weak>Token|Secret|Key))")
# label, separator, value. The label is looked at again with the names above.
_PAIR = re.compile(r"(?<![\w-])(?P<label>[A-Za-z][\w.-]{0,60}(?: [\w.-]{1,30}){0,3})(?P<gap>[ \t*_`\"']{0,6}(?:[:=]|=>|\bis\b)[ \t*_`\"']{0,6}|[ \t]{1,3}[`\"'])(?P<value>[^\s|`\"']{3,200})")
_LOGIN = re.compile(r"(?i)\b(?:creds?|credentials?|log[- ]?in|sign[- ]?in|user(?:name)?[ ]?/[ ]?pass(?:word)?|account)\b[ \t:=*_`]{1,6}[\w.@\\-]{1,60}[ \t`*]{0,3}[:/][ \t`*]{0,3}(?P<value>[^\s|`]{4,200})")
_COMMANDS = [re.compile(p) for p in (
    r"\b(?:mysql\w{0,10}|mariadb\w{0,10})\b[^\n]{0,300}?[ \t]-p(?P<value>[^\s-][^\s]{2,200})",
    r"\bsshpass[ \t]+-p[ \t]*(?P<value>[^\s]{3,200})",
    r"(?<![\w-])(?:-u|--user)[ =][\"']?[\w.@\\-]{1,60}:(?!\d{1,7}(?:\s|$))(?P<value>[^\s\"']{3,200})",
    r"(?i)(?<![\w-])--(?:[a-z]{1,20}-){0,2}(?:password|passwd|pass|token|api-key|secret)[ =][\"']?(?P<value>[^\s\"']{3,200})",
)]
_BARE = re.compile(r"(?<![\w/:.+=-])(?=[A-Za-z0-9_-]{0,200}\d)(?=[A-Za-z0-9_-]{0,200}[A-Za-z])[A-Za-z0-9_-]{32,200}(?![\w/.=-])")
_POINTER = re.compile(r"(?i)(?:\$|<|\{|%|\[|\*{3}|x{4}|\.{3}|https?:|~?/|(?:see|in|from|stored|saved|none|null|true|false|yes|no|not|required|optional|bitwarden|1password|vault|keychain|keepass|rotated?|changed?|expired?|unknown|same|the|a|an|your|my|and|or|with|for|to|on|file|env|set|unset|todo|tbd|redacted|hidden|empty|default)\b)")


def _looks(value, strong, alone):
    """Whether this can be the value itself, and not a word about it."""
    value = value.strip(".,;:()")
    if len(value) < 3 or _POINTER.match(value):
        return False
    mixed = bool(re.search(r"[A-Za-z]", value) and re.search(r"[\d!@#$%^&*+?~]", value))
    if strong:
        return mixed and len(value) >= 5 or alone or value.isdigit() and len(value) >= 4
    return mixed and len(value) >= 8 and any(c.isdigit() for c in value) or value.isdigit() and 4 <= len(value) <= 12


def _label(text):
    """None, or whether the name is one that only passwords and keys have."""
    text = text.strip(" \t*_`#>:-\"'")
    found = _NAME.fullmatch(text) or _CAMEL.fullmatch(text)
    return None if not found else bool(found["strong"])


def _cells(line):
    return line.strip().strip("|").split("|")


def _in_pairs(line):
    done, copied, at = [], 0, 0
    while match := _PAIR.search(line, at):
        words = match["label"].split(" ")
        strong = next((s for i in range(len(words)) if (s := _label(" ".join(words[i:]))) is not None), None)
        if strong is not None and _looks(match["value"], strong, not line[match.end():match.end() + 200].strip(" \t*_`\"'|.,;)")):
            done += line[copied:match.start("value")], MARK
            copied = at = match.end()
        else:
            at = match.end("gap")  # what follows can be a pair of its own: "the login is pw: ..."
    return "".join([*done, line[copied:]]), len(done) // 2


def hide(text, heading=""):
    """(the text without such values, how many were taken out)."""
    lines, count = text.split("\n"), 0
    above = _label(heading) if heading else None  # a line of its own, or a heading, that names what comes next
    columns = {}
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        plain = line.strip(" \t*_`>-\"'")
        ruled = "|" in line and i + 1 < len(lines) and "|" in lines[i + 1] and re.fullmatch(r"[\s|:-]+", lines[i + 1])
        if line.count("|") >= 2 or ruled or columns and "|" in line:
            cells = _cells(line)
            if all(re.fullmatch(r"\s*:?-+:?\s*", cell) for cell in cells):
                continue
            if ruled:
                columns = {n: s for n, cell in enumerate(cells) if (s := _label(cell)) is not None}
            else:
                named = None
                for n, cell in enumerate(cells):
                    strong = columns.get(n, named)
                    value = cell.strip(" \t*_`\"'")
                    if strong is not None and value and " " not in value and _looks(value, strong, True):
                        cells[n] = f" {MARK} "
                        count += 1
                    named = _label(cell)
                if any(MARK in cell for cell in cells):
                    line = "|" + "|".join(cells) + "|"
        else:
            columns = {}
            if above is not None and " " not in plain and _looks(plain, above, False):
                lines[i], count, above = MARK, count + 1, None
                continue
        above = _label(plain) if len(plain) <= 80 else None
        line, found = _in_pairs(line)
        count += found
        for pattern in (_LOGIN, *_COMMANDS):
            for match in reversed(list(pattern.finditer(line))):
                value = match["value"]
                if MARK not in value and "[hidden" not in value and (pattern is not _LOGIN and not _POINTER.match(value) or _looks(value, True, False)):
                    line = line[:match.start("value")] + MARK + line[match.end("value"):]
                    count += 1

        def bare(match):
            nonlocal count
            token = match[0]
            if re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}", token) or "-" in token and re.fullmatch(r"[0-9a-fA-F-]{36}", token) or re.search(r"[A-Za-z]{12}", token) or max(map(len, re.split(r"[-_]", token))) < 16:
                return token  # a commit, a checksum, a UUID or words joined together
            count += 1
            return MARK

        lines[i] = _BARE.sub(bare, line)
    return "\n".join(lines), count
