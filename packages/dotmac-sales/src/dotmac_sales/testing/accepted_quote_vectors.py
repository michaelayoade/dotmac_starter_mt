"""Known-answer vectors for the accepted-quote v1 handoff.

Pure data for consumers (ERP, Sub) to prove, without a Sales database, that
their reader accepts the exact owner wire form and refuses changed content.

The quote is the NGN 241.89 two-line quote used by the Sales unit tests:
2 x 100.005 and 1 x 50, 10% discount, 7.5% tax. Every identifier and the
timestamp are fixed. Quantities and unit prices use the spelling a
PostgreSQL-loaded quote emits (Numeric(18,6)); consumers must not normalise
decimal strings, because the digest covers the exact spelling.

The canonical bytes below are a hand-derived LITERAL (sorted keys, ``(",",":")``
separators, ASCII), the unsigned payload exactly as hashed. Do not generate it
from package code: the independent check is
``sha256(domain + NUL + CANONICAL_BYTES)``.

DIGEST STATUS: ``ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256`` is
TO-BE-FILLED-BY-HOSTED-CI. It could not be computed without executing code.
``tests/unit/test_sales.py`` hashes the literal with hashlib only and fails with
the computed value until the constant is replaced; the placeholder is allowed
only while the package version ends in ``+dev``. Cross-check the filled value
with a second tool (``shasum -a 256``) before the PR leaves draft.
"""

from __future__ import annotations

import copy
import json
from typing import Final, cast

DIGEST_DOMAIN_V1: Final = "dotmac.sales.accepted-quote.v1"

ACCEPTED_QUOTE_VECTOR_EVENT_ID: Final = "0b0a5c8e-6f1d-4c8a-9a52-7d2f1e3b4a01"

ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256: Final = "TO-BE-FILLED-BY-HOSTED-CI"

ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES: Final = (
    b'{"accepted_at":"2026-08-18 12:00:00+00:00",'
    b'"accepted_by":{"kind":"user","opaque_id":"user-1"},'
    b'"currency":"NGN","discount_amount":"25.00",'
    b'"event_id":"0b0a5c8e-6f1d-4c8a-9a52-7d2f1e3b4a01",'
    b'"lead_id":"9c8b7a6d-5e4f-4d3c-8b2a-1f0e9d8c7b6a",'
    b'"lines":['
    b'{"amount":"193.51","catalogue_ref":"offer:dia:v4",'
    b'"description":"Dedicated internet","discount_amount":"20.00",'
    b'"gross_amount":"200.01","line_id":"a1111111-1111-4111-8111-111111111111",'
    b'"position":1,"pricing_snapshot_ref":"price:dia:2026-08-18",'
    b'"quantity":"2.000000","tax_amount":"13.50","unit_price":"100.005000"},'
    b'{"amount":"48.38","catalogue_ref":null,"description":"Installation",'
    b'"discount_amount":"5.00","gross_amount":"50.00",'
    b'"line_id":"b2222222-2222-4222-8222-222222222222","position":2,'
    b'"pricing_snapshot_ref":null,"quantity":"1.000000","tax_amount":"3.38",'
    b'"unit_price":"50.000000"}],'
    b'"quote_id":"7a1b2c3d-4e5f-4a6b-8c7d-9e0f1a2b3c4d",'
    b'"sales_subject":{"kind":"party","opaque_id":"party-9","version":"3"},'
    b'"sales_subject_label":"Example Customer Ltd","schema_version":1,'
    b'"subtotal":"250.01","tax_total":"16.88",'
    b'"tenant_id":"5f0c1a2b-3d4e-4f60-8a71-92b3c4d5e6f7","total":"241.89"}'
)


def valid_payload() -> dict[str, object]:
    """The exact owner wire payload, built from the canonical bytes."""
    payload = cast(
        dict[str, object], json.loads(ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES)
    )
    payload["accepted_snapshot_sha256"] = ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256
    return payload


def changed_content_payload() -> dict[str, object]:
    """Valid shape, one line description changed, original digest kept.

    Must be refused with ``accepted_quote_digest_mismatch``.
    """
    payload = copy.deepcopy(valid_payload())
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
    "ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES",
    "ACCEPTED_QUOTE_VECTOR_EVENT_ID",
    "ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256",
    "DIGEST_DOMAIN_V1",
    "bad_digest_payload",
    "changed_content_payload",
    "valid_payload",
]
