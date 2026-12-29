"""Recognize explicit credential fields without trying to parse their values.

An assignment can have a multiline, quoted or escaped value. The caller must
withhold ambiguous text instead of guessing where the value ends.
"""
import re

FIELD = re.compile(
    r"(?i)(?<![\w-])(?:\\?[\"'])?"
    r"(?:password|passwd|pwd|passphrase|db[_-]password|api[_-]?key|access[_-]?token|"
    r"auth[_-]?token|client[_-]?secret|token|secret|authorization|cookie|"
    r"set[_-]cookie|ssh[_-]?key|private[_-]?key|credentials?)"
    r"(?:\\?[\"'])?(?![\w-])(?:\s|\\[nrt]|\\u000[9aAdD])*+[:=]"
)
PRIVATE_KEY = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
MARKER = "[REDACTED:credential_field]"


def contains(value: object) -> bool:
    """Check original structured strings, before JSON escaping can hide a field."""
    stack = [value]
    seen = set()
    while stack:
        current = stack.pop()
        if isinstance(current, dict):
            if id(current) in seen:
                continue
            seen.add(id(current))
            for key, item in current.items():
                if FIELD.search(f"{key}:"):
                    return True
                stack.append(item)
        elif isinstance(current, (list, tuple)):
            if id(current) in seen:
                continue
            seen.add(id(current))
            stack.extend(current)
        elif isinstance(current, str):
            if FIELD.search(current) or PRIVATE_KEY.search(current):
                return True
    return False
