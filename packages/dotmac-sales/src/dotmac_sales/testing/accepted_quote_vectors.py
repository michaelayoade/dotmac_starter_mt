"""Known-answer vectors for the accepted-quote v1 handoff.

Pure data for consumers (ERP, Sub) to prove, without a Sales database, that
their reader accepts the exact owner wire form and refuses changed content.

The quote is the NGN 241.89 two-line quote used by the Sales unit tests:
2 x 100.005 and 1 x 50, 10% discount, 7.5% tax. Every identifier and the
timestamp are fixed.

DIGEST STATUS: ``ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256`` is
TO-BE-FILLED-BY-HOSTED-CI. It could not be computed reliably without
executing code. ``tests/unit/test_sales.py`` recomputes it independently with
``hashlib`` and fails with the computed value until the constant is replaced
by it. A reviewer must confirm the replaced value against that independent
recomputation, not against the parser alone.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Final, cast

DIGEST_DOMAIN_V1: Final = "dotmac.sales.accepted-quote.v1"

ACCEPTED_QUOTE_VECTOR_EVENT_ID: Final = "0b0a5c8e-6f1d-4c8a-9a52-7d2f1e3b4a01"

ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256: Final = "TO-BE-FILLED-BY-HOSTED-CI"

_UNSIGNED: Final[dict[str, object]] = {
    "schema_version": 1,
    "event_id": ACCEPTED_QUOTE_VECTOR_EVENT_ID,
    "tenant_id": "5f0c1a2b-3d4e-4f60-8a71-92b3c4d5e6f7",
    "quote_id": "7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",
    "lead_id": "9c8b7a6d-5e4f-4d3c-8b2a-1f0e9d8c7b6a",
    "accepted_at": "2026-08-18 12:00:00+00:00",
    "accepted_by": {"kind": "user", "opaque_id": "user-1"},
    "sales_subject": {"kind": "party", "opaque_id": "party-9", "version": "3"},
    "sales_subject_label": "Example Customer Ltd",
    "currency": "NGN",
    "subtotal": "250.01",
    "discount_amount": "25.00",
    "tax_total": "16.88",
    "total": "241.89",
    "lines": [
        {
            "line_id": "a1111111-1111-4111-8111-111111111111",
            "position": 1,
            "description": "Dedicated internet",
            "quantity": "2",
            "unit_price": "100.005",
            "gross_amount": "200.01",
            "discount_amount": "20.00",
            "tax_amount": "13.50",
            "amount": "193.51",
            "catalogue_ref": "offer:dia:v4",
            "pricing_snapshot_ref": "price:dia:2026-08-18",
        },
        {
            "line_id": "b2222222-2222-4222-8222-222222222222",
            "position": 2,
            "description": "Installation",
            "quantity": "1",
            "unit_price": "50",
            "gross_amount": "50.00",
            "discount_amount": "5.00",
            "tax_amount": "3.38",
            "amount": "48.38",
            "catalogue_ref": None,
            "pricing_snapshot_ref": None,
        },
    ],
}


def recompute_snapshot_sha256(payload: dict[str, object]) -> str:
    """Independent v1 digest: sha256(domain NUL canonical-json(unsigned))."""
    unsigned = {k: v for k, v in payload.items() if k != "accepted_snapshot_sha256"}
    encoded = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(DIGEST_DOMAIN_V1.encode() + b"\x00" + encoded).hexdigest()


def valid_payload() -> dict[str, object]:
    """The exact owner wire payload, carrying the known-answer digest."""
    payload = copy.deepcopy(_UNSIGNED)
    payload["accepted_snapshot_sha256"] = ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256
    return payload


def changed_content_payload() -> dict[str, object]:
    """Valid shape, one line description changed, original digest kept.

    Must be refused with ``accepted_quote_digest_mismatch``.
    """
    payload = valid_payload()
    line = cast(list[dict[str, object]], payload["lines"])[0]
    line["description"] = "Dedicated internet (changed)"
    return payload


def bad_digest_payload() -> dict[str, object]:
    """Unchanged content with a well-formed but wrong digest.

    Must be refused with ``accepted_quote_digest_mismatch``.
    """
    payload = valid_payload()
    payload["accepted_snapshot_sha256"] = "0" * 64
    return payload


__all__ = [
    "ACCEPTED_QUOTE_VECTOR_EVENT_ID",
    "ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256",
    "DIGEST_DOMAIN_V1",
    "bad_digest_payload",
    "changed_content_payload",
    "recompute_snapshot_sha256",
    "valid_payload",
]
