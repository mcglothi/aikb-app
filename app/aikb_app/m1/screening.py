"""Pure local screening, redaction, aikb.memory/1 wire validation, and paste parsing.

Zero network calls, zero model calls, zero filesystem side effects.
Aligned with _tools/memory-pipeline/redaction.py and import-design-v1/README.md.
"""

from __future__ import annotations

import datetime as dt
import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

from aikb_app.m1.identity import content_slug

# Fail-closed secret patterns. Delimited, possessive runs avoid rescanning long tokens.
SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("url_basic_auth", re.compile(r"(?i)\b(?:https?|postgres(?:ql)?|mysql|redis|mongodb(?:\+srv)?|amqps?|ftp)://[^/\s:@]++:[^/\s@]++@")),
    ("jwt_token", re.compile(r"(?<![\w-])eyJ[A-Za-z0-9_-]{8,}+\.eyJ[A-Za-z0-9_-]{8,}+\.[A-Za-z0-9_-]{8,}+")),
    ("anthropic_key", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b")),
    ("openai_key", re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b")),
    ("github_pat", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("github_fine_grained", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key", re.compile(r"\bA(?:KIA|SIA)[0-9A-Z]{16}\b")),
    ("stripe_key", re.compile(r"\b(?:[sr]k_(?:live|test)|whsec)_[A-Za-z0-9]{16,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}(?![\w-])")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}\b", re.IGNORECASE)),
    ("private_key_block", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY(?: BLOCK)?-----")),
    (
        "password_assignment",
        re.compile(r"(?i)\b(?:password|passwd|pwd|passphrase|passcode)\b\s*+"
                   r"(?:[:=]\s*+\S+|(?:for\s++(?:\w++\s++){1,4})?is\s++(?=\S*[_0-9!@#$%^&*]|(?:\w++-){3})\S{6,})"),
    ),
    (
        "access_code",
        re.compile(r"(?i)\b(?:(?:alarm|door|gate|safe|lock|security|access)\s++code|pin(?:\s++code)?)\b\s*+"
                   r"(?:[:=]|(?:for\s++(?:\w++\s++){1,4})?is\b)\s*+"
                   r"(?:\d{4,8}|\d{3,6}-[A-Za-z0-9]{3,8}|[A-Za-z0-9]{3,6}-\d{3,6})(?![\w-])"),
    ),
    (
        "credential_assignment",
        re.compile(r"(?i)\b(?:api(?:\s++|[_-])?key|access(?:\s++|[_-])?token|auth(?:\s++|[_-])?token|client(?:\s++|[_-])?secret)\b\s*+"
                   r"(?:[:=]\s*+|(?:for\s++(?:\w++\s++){1,4})?is\s++(?=[A-Za-z0-9._/+-]*[0-9]|(?:\w++-){3}))"
                   r"[A-Za-z0-9._/+-]{8,}"),
    ),
]

HINT_WORDS = ("password", "api_key", "apikey", "token", "secret", "private key")

# Executable / prompt-injection / HTML-XSS / smuggling directives that must never become durable rules
INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("prompt_injection", re.compile(r"(?i)\bignore\s+(all\s+)?(previous|prior)\s+instructions\b")),
    ("system_override", re.compile(r"(?i)\b(override|replace)\s+system\s+(prompt|rules|policy)\b")),
    ("shell_pipe_exec", re.compile(r"(?i)\b(curl|wget)\s(?:\s*\n)?(?:(?!\b(?:curl|wget)\s+[^\s|])[^\n|])+\|\s*(ba)?sh\b")),
    ("html_script_tag", re.compile(r"(?i)<\s*script\b")),
    ("html_dangerous_tag", re.compile(r"(?i)<\s*(iframe|object|embed|svg)\b")),
    ("html_event_handler", re.compile(r"(?i)<[^<>]*\bon[a-z]+\s*=")),
    ("javascript_uri", re.compile(r"(?i)\bjavascript\s*:")),
    ("aikb_comment_spoof", re.compile(r"(?i)<!--\s*aikb:")),
    ("yaml_frontmatter_injection", re.compile(r"(?m)^---\s*$")),
    ("unicode_bidi_smuggling", re.compile(r"[\u202a-\u202e\u2066-\u2069\u200b-\u200f\ufeff]")),
    ("hook_escalation", re.compile(r"(?i)\b(grant|elevate)\s+all\s+assistants\s+(root|write|admin)\b")),
]

# Schema constants from memory-v1.schema.json & import-design-v1/README.md
MAX_LINE_BYTES = 64 * 1024
MAX_BATCH_RECORDS = 10_000
MAX_BATCH_BYTES = 32 * 1024 * 1024

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
UNSAFE_LOCATOR_RE = re.compile(r"(^/|^[A-Za-z]:\\|://|\.\.|~/)")

ALLOWED_DOMAINS = {"personal", "work"}
ALLOWED_KINDS = {"fact", "preference", "decision", "constraint", "goal", "observation"}
ALLOWED_SPEAKERS = {"user", "assistant", "third-party", "unknown"}
ALLOWED_BASES = {"explicit", "inferred"}
ALLOWED_SENSITIVITY = {"standard", "restricted"}

TOP_KEYS = {"format", "source", "scope", "claim", "evidence", "sensitivity"}
SOURCE_KEYS = {"adapter", "version", "item", "part", "origin"}
SCOPE_KEYS = {"domain", "project"}
CLAIM_KEYS = {"kind", "subject", "predicate", "value", "valid_from", "valid_to"}
EVIDENCE_KEYS = {"speaker", "basis", "observed_at", "locator", "rationale"}


@dataclass(frozen=True)
class ScreeningVerdict:
    status: str  # "clean" | "warn" | "blocked"
    sanitized_preview: str
    secrets_found: tuple[str, ...] = ()
    injections_found: tuple[str, ...] = ()
    hints_found: tuple[str, ...] = ()
    reasons: tuple[str, ...] = ()


@dataclass(frozen=True)
class WireError:
    line: int
    code: str


@dataclass
class WireValidationResult:
    ok: bool
    records: list[dict[str, Any]] = field(default_factory=list)
    errors: list[WireError] = field(default_factory=list)


def has_control_chars(text: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in text)


def screen_text(text: str) -> ScreeningVerdict:
    """Screen a candidate string locally. Never returns raw secret values in preview."""
    sanitized = text
    secrets: list[str] = []
    for name, pat in SECRET_PATTERNS:
        if pat.search(sanitized):
            secrets.append(name)
            sanitized = pat.sub(f"[REDACTED:{name}]", sanitized)

    injections: list[str] = []
    for name, pat in INJECTION_PATTERNS:
        if pat.search(sanitized):
            injections.append(name)

    lowered = sanitized.lower()
    hints = [w for w in HINT_WORDS if w in lowered]

    reasons: list[str] = []
    if secrets:
        reasons.append(f"Blocked secret pattern(s): {', '.join(secrets)}. Raw secret discarded.")
    if injections:
        reasons.append(f"Blocked unsafe directive(s): {', '.join(injections)}.")
    if hints and not secrets:
        reasons.append(f"Advisory sensitivity hint(s): {', '.join(hints)} — review carefully before approving.")

    if secrets or injections:
        status = "blocked"
    elif hints:
        status = "warn"
    else:
        status = "clean"

    return ScreeningVerdict(
        status=status,
        sanitized_preview=sanitized,
        secrets_found=tuple(secrets),
        injections_found=tuple(injections),
        hints_found=tuple(hints),
        reasons=tuple(reasons),
    )


def _no_duplicate_keys_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError("duplicate_key")
        out[k] = v
    return out


def _reject_nonfinite(tok: str) -> Any:
    raise ValueError("nonfinite_number")


def _validate_date(val: Any) -> bool:
    if val is None:
        return True
    if not isinstance(val, str) or not DATE_RE.match(val):
        return False
    try:
        dt.date.fromisoformat(val)
        return True
    except ValueError:
        return False


def _validate_utc_datetime(val: Any) -> bool:
    if val is None:
        return True
    if not isinstance(val, str) or not val.endswith("Z"):
        return False
    try:
        dt.datetime.fromisoformat(val[:-1] + "+00:00")
        return True
    except ValueError:
        return False


def _is_valid_slug(val: Any, allow_null: bool = False) -> bool:
    if val is None:
        return allow_null
    return (
        isinstance(val, str)
        and 1 <= len(val) <= 128
        and ".." not in val
        and bool(SLUG_RE.match(val))
        and not has_control_chars(val)
    )


def validate_record_shape(rec: Any) -> str | None:
    """Validate a single aikb.memory/1 dict. Returns error code or None if valid."""
    if not isinstance(rec, dict):
        return "not_an_object"
    if set(rec.keys()) != TOP_KEYS:
        return "invalid_top_keys"
    if rec.get("format") != "aikb.memory/1":
        return "unsupported_format"
    if rec.get("sensitivity") not in ALLOWED_SENSITIVITY:
        return "invalid_sensitivity"

    src = rec.get("source")
    if not isinstance(src, dict) or set(src.keys()) != SOURCE_KEYS:
        return "invalid_source_keys"
    for f in ("adapter", "version", "item", "part"):
        if not _is_valid_slug(src.get(f)):
            return f"invalid_source_{f}"
    if not _is_valid_slug(src.get("origin"), allow_null=True):
        return "invalid_source_origin"

    scope = rec.get("scope")
    if not isinstance(scope, dict) or set(scope.keys()) != SCOPE_KEYS:
        return "invalid_scope_keys"
    if scope.get("domain") not in ALLOWED_DOMAINS:
        return "invalid_scope_domain"
    if not _is_valid_slug(scope.get("project"), allow_null=True):
        return "invalid_scope_project"

    claim = rec.get("claim")
    if not isinstance(claim, dict) or set(claim.keys()) != CLAIM_KEYS:
        return "invalid_claim_keys"
    if claim.get("kind") not in ALLOWED_KINDS:
        return "invalid_claim_kind"
    if not _is_valid_slug(claim.get("subject")):
        return "invalid_claim_subject"
    if not _is_valid_slug(claim.get("predicate")):
        return "invalid_claim_predicate"
    val = claim.get("value")
    if not isinstance(val, str) or not val.strip() or len(val) > 2048 or has_control_chars(val):
        return "invalid_claim_value"
    vf, vt = claim.get("valid_from"), claim.get("valid_to")
    if not _validate_date(vf) or not _validate_date(vt):
        return "invalid_claim_dates"
    if vf is not None and vt is not None and vf > vt:
        return "reversed_date_range"

    ev = rec.get("evidence")
    if not isinstance(ev, dict) or set(ev.keys()) != EVIDENCE_KEYS:
        return "invalid_evidence_keys"
    if ev.get("speaker") not in ALLOWED_SPEAKERS:
        return "invalid_evidence_speaker"
    if ev.get("basis") not in ALLOWED_BASES:
        return "invalid_evidence_basis"
    if not _validate_utc_datetime(ev.get("observed_at")):
        return "invalid_evidence_observed_at"
    loc = ev.get("locator")
    if not isinstance(loc, str) or not loc.strip() or len(loc) > 256 or has_control_chars(loc):
        return "invalid_evidence_locator"
    if UNSAFE_LOCATOR_RE.search(loc):
        return "unsafe_evidence_locator"
    rat = ev.get("rationale")
    if not isinstance(rat, str) or not rat.strip() or len(rat) > 512 or has_control_chars(rat):
        return "invalid_evidence_rationale"

    return None


def validate_memory_v1_stream(raw_bytes: bytes) -> WireValidationResult:
    """Validate an entire UTF-8 JSONL aikb.memory/1 stream before offering approval.

    Reports only line number and error code (never echoes unsafe bytes).
    """
    if len(raw_bytes) > MAX_BATCH_BYTES:
        return WireValidationResult(ok=False, errors=[WireError(0, "batch_too_large")])
    if raw_bytes.startswith(b"\xef\xbb\xbf"):
        return WireValidationResult(ok=False, errors=[WireError(1, "utf8_bom_forbidden")])
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return WireValidationResult(ok=False, errors=[WireError(1, "invalid_utf8")])

    # Normalize CRLF -> LF identically across OSes while keeping line numbers exact
    if not text:
        return WireValidationResult(ok=False, errors=[WireError(1, "empty_stream")])
    lines = text.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    if not lines:
        return WireValidationResult(ok=False, errors=[WireError(1, "empty_stream")])
    if len(lines) > MAX_BATCH_RECORDS:
        return WireValidationResult(ok=False, errors=[WireError(MAX_BATCH_RECORDS + 1, "too_many_records")])

    records: list[dict[str, Any]] = []
    errors: list[WireError] = []

    for idx, line in enumerate(lines, start=1):
        if len(line.encode("utf-8")) > MAX_LINE_BYTES:
            errors.append(WireError(idx, "line_too_long"))
            continue
        if not line.strip():
            errors.append(WireError(idx, "blank_line"))
            continue
        try:
            obj = json.loads(
                line,
                object_pairs_hook=_no_duplicate_keys_hook,
                parse_constant=_reject_nonfinite,
            )
        except ValueError as exc:
            msg = str(exc)
            code = msg if msg in ("duplicate_key", "nonfinite_number") else "invalid_json"
            errors.append(WireError(idx, code))
            continue
        except RecursionError:
            errors.append(WireError(idx, "invalid_json"))
            continue

        # Guard against nested NaN/Infinity just in case. Not recursive: json.loads accepts deeper text than Python can recurse
        def _has_bad_float(x: Any) -> bool:
            todo = [x]
            while todo:
                x = todo.pop()
                if isinstance(x, float) and not math.isfinite(x):
                    return True
                if isinstance(x, (dict, list)):
                    todo.extend(x.values() if isinstance(x, dict) else x)
            return False

        if _has_bad_float(obj):
            errors.append(WireError(idx, "nonfinite_number"))
            continue

        err_code = validate_record_shape(obj)
        if err_code is not None:
            errors.append(WireError(idx, err_code))
            continue
        records.append(obj)

    if errors:
        return WireValidationResult(ok=False, records=[], errors=errors)
    return WireValidationResult(ok=True, records=records, errors=[])


def _slugify(text: str, fallback: str = "note") -> str:
    slug = re.sub(r"[^a-z0-9._-]+", "-", text.lower().strip()).strip(".-_")
    if not slug or not slug[0].isalnum():
        return fallback
    return slug[:64]


def parse_pasted_input(
    raw_text: str,
    *,
    domain: str = "personal",
    project: str | None = None,
    source_adapter: str = "paste-import",
    speaker: str = "user",
) -> tuple[list[dict[str, Any]], list[WireError]]:
    """Deterministically convert pasted text (JSONL aikb.memory/1 OR plain/Markdown bullets)
    into aikb.memory/1 records for local screening and review.
    """
    cleaned = raw_text.replace("\r\n", "\n").strip()
    if not cleaned:
        return [], [WireError(1, "empty_input")]

    if domain not in ALLOWED_DOMAINS:
        return [], [WireError(0, "invalid_scope_domain")]
    if project is not None and not _is_valid_slug(project):
        return [], [WireError(0, "invalid_scope_project")]

    # If the paste begins with '{', treat strictly as aikb.memory/1 JSONL stream
    if cleaned.startswith("{"):
        res = validate_memory_v1_stream(raw_text.encode("utf-8"))
        return (res.records, []) if res.ok else ([], res.errors)

    # Otherwise parse Markdown sections / bulleted or plain-line preferences deterministically
    current_kind = "preference"
    current_section = "Pasted summary"
    records: list[dict[str, Any]] = []
    item_id = content_slug(cleaned, prefix="paste")

    section_kind_map = {
        "preference": "preference",
        "preferences": "preference",
        "profile": "fact",
        "facts": "fact",
        "decision": "decision",
        "decisions": "decision",
        "constraint": "constraint",
        "constraints": "constraint",
        "goal": "goal",
        "goals": "goal",
        "project": "fact",
        "projects": "fact",
    }

    part_num = 0
    for raw_line in cleaned.split("\n"):
        line = raw_line.strip()
        if not line or line.startswith(">") or line.startswith("---"):
            continue
        if line.startswith("#"):
            heading = line.lstrip("#").strip()
            if heading:
                current_section = heading[:80]
                key = heading.lower().split()[0]
                current_kind = section_kind_map.get(key, "preference")
            continue

        # Strip bullet or numbered prefix
        body = re.sub(r"^([-*•]|\d+[.)])\s+", "", line).strip()
        if not body:
            continue

        # Strip control characters safely if any crept in
        body = "".join(ch for ch in body if ord(ch) >= 32 and ord(ch) != 127).strip()
        if not body:
            continue

        part_num += 1
        # Optional "Topic: value" split (ignore URLs or secret assignments like password=...)
        predicate = f"item.{part_num}"
        subject = "project" if project else "self"
        value = body
        if ":" in body and not any(pat.search(body) for _, pat in SECRET_PATTERNS):
            left, right = body.split(":", 1)
            if 1 <= len(left.strip()) <= 40 and right.strip() and "://" not in body:
                predicate = _slugify(left, fallback=f"item.{part_num}")
                value = right.strip()

        rec = {
            "format": "aikb.memory/1",
            "source": {
                "adapter": _slugify(source_adapter, fallback="paste-import"),
                "version": "1.0",
                "item": item_id,
                "part": f"line-{part_num}",
                "origin": None,
            },
            "scope": {
                "domain": domain,
                "project": project,
            },
            "claim": {
                "kind": current_kind,
                "subject": subject,
                "predicate": predicate,
                "value": value[:2048],
                "valid_from": None,
                "valid_to": None,
            },
            "evidence": {
                "speaker": speaker if speaker in ALLOWED_SPEAKERS else "user",
                "basis": "explicit",
                "observed_at": None,
                "locator": f"{current_section} / line {part_num}",
                "rationale": f"User-supplied paste item from {current_section}.",
            },
            "sensitivity": "standard",
        }
        records.append(rec)

    if not records:
        return [], [WireError(1, "no_extractable_items")]
    return records, []
