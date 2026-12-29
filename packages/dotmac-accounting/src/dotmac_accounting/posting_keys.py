"""The idempotency key and journal number of a source's entry."""

from __future__ import annotations

import hashlib
from typing import Any


def _identity_digest(owner: str, kind: str, document_id: str, version: str) -> str:
    return hashlib.sha256(
        "|".join((owner, kind, document_id, version)).encode()
    ).hexdigest()


def idempotency_key(source: Any, step: str) -> str:
    """``post:<owner>:<kind>:<id>:<version>:<step>``, at most 200 characters (a
    longer identity is replaced by its digest, which is still unique)."""
    parts = (source.owner, source.document_kind, source.document_id, source.version)
    raw = "post:" + ":".join(parts) + f":{step}"
    if len(raw) <= 200:
        return raw
    return f"post:{_identity_digest(*parts)}:{step}"


def journal_number(prefix: str, source: Any, *, reversal: bool = False) -> str:
    digest = _identity_digest(
        source.owner, source.document_kind, source.document_id, source.version
    )[:20].upper()
    return f"{prefix}{'R' if reversal else ''}{digest}"
