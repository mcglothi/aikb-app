"""Deterministic SHA-256 identity keys per import-design-v1/README.md.

Keys are computed over compact UTF-8 JSON arrays of NFC-normalized strings
and literal nulls (no case folding, no whitespace collapsing), prefixed by
key version. Lowercase hex digests guarantee identical IDs across LF/CRLF
and across macOS, Linux, and Windows.
"""

from __future__ import annotations

import hashlib
import json
import unicodedata
from typing import Any


def _nfc(value: str | None) -> str | None:
    if value is None:
        return None
    return unicodedata.normalize("NFC", value)


def _hash_array(prefix: str, *components: str | None) -> str:
    arr: list[Any] = [prefix, *(_nfc(c) for c in components)]
    payload = json.dumps(arr, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def item_key(workspace: str, connection: str, item: str, part: str) -> str:
    return _hash_array("item-v1", workspace, connection, item, part)


def slot_key(
    workspace: str,
    domain: str,
    project: str | None,
    subject: str,
    predicate: str,
) -> str:
    return _hash_array("slot-v1", workspace, domain, project, subject, predicate)


def claim_key(
    slot_k: str,
    kind: str,
    value: str,
    valid_from: str | None,
    valid_to: str | None,
) -> str:
    return _hash_array("claim-v1", slot_k, kind, value, valid_from, valid_to)


def statement_key(
    workspace: str,
    domain: str,
    project: str | None,
    kind: str,
    value: str,
    valid_from: str | None,
    valid_to: str | None,
) -> str:
    """Statement-scoped identity invariant to paste ordering, line position, or source doc.

    Normalizes NFC, collapses internal whitespace, and casefolds so a rejected statement
    remains suppressed when pasted alone, reordered, mixed with other lines, or retyped
    within the same workspace/domain/project scope.
    """
    norm_val = " ".join(unicodedata.normalize("NFC", value).split()).casefold()
    return _hash_array("statement-v1", workspace, domain, project, kind, norm_val, valid_from, valid_to)


def revision_key(
    item_k: str,
    claim_k: str,
    speaker: str,
    basis: str,
    observed_at: str | None,
    locator: str,
    rationale: str,
    origin: str | None,
    sensitivity: str,
) -> str:
    return _hash_array(
        "revision-v1",
        item_k,
        claim_k,
        speaker,
        basis,
        observed_at,
        locator,
        rationale,
        origin,
        sensitivity,
    )


def content_slug(text: str, prefix: str = "paste") -> str:
    digest = hashlib.sha256(unicodedata.normalize("NFC", text).encode("utf-8")).hexdigest()[:16]
    return f"{prefix}-{digest}"
