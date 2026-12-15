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

DIGEST STATUS: ``ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256`` was filled from the
hashlib-only test in hosted CI (Starter PR #1242, run 49461574946), which
imports no Sales code. ``test_sales_serialisation_agrees_with_the_literal_vector``
independently checks that Sales produces the same bytes and digest.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Final, cast

DIGEST_DOMAIN_V1: Final = "dotmac.sales.accepted-quote.v1"

ACCEPTED_QUOTE_VECTOR_EVENT_ID: Final = "0b0a5c8e-6f1d-4c8a-9a52-7d2f1e3b4a01"

ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256: Final = (
    "e486a829d3042d9e305d5d769a4ccf49bfedbceec7a2b68b12d8db5a5986840a"
)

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
    payload = cast(dict[str, object], json.loads(ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES))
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


# --------------------------------------------------------------------------
# V2: cross-product fixture (both lines carry explicit references).
#
# A NEW quote (own tenant, quote, lead, event and line ids) with the same
# prices as V1: 2 x 100.005 "Dedicated internet" and 1 x 50 "Installation",
# 10% discount, 7.5% tax, NGN, total 241.89.
#
# References are OPAQUE, product-owned strings. They are NOT a Starter
# catalogue format: the Starter service catalogue owns no offer or price
# (packages/dotmac-service-catalog/README.md:5-7) and products "hold offers and
# prices and reference catalogue ids opaquely"
# (packages/dotmac-service-catalog/EXTRACTION.toml:33). A receiver seeds its own
# ref -> offer mapping (its find_offer) for ``offer:dia:v5`` and
# ``offer:install:v1``, and leaves it unseeded to exercise refusal.
#
# Subject lookup: a receiver passes sales_subject.kind as party_system and
# sales_subject.opaque_id as party_reference, with role ACCOUNT_HOLDER, to
# dotmac_customers.get_account_by_party_reference. sales_subject.version is
# not part of the link. Seed Customers with V2_PARTY_SYSTEM /
# V2_PARTY_REFERENCE for V2; leave it unseeded for the unresolved-party case.
#
# Tax is single-rate: the producer stores one tax_rate per Quote
# (models.py:221) and computes one tax total over the whole Quote
# (service.py:632), so it can never emit a multi-rate quote.
#
# Line arithmetic (HALF_UP, 2 dp), identical to V1:
#   gross: 2 x 100.005 = 200.010 -> 200.01 ; 1 x 50 = 50.00 ; subtotal 250.01
#   discount 10% = 25.001 -> 25.00, split 25.00 x 200.01/250.01 = 20.0002
#     -> 20.00 and the remainder 5.00 (both lines have a non-zero share,
#     each <= its gross, so the capped allocation is exercised)
#   taxable: 200.01-20.00 = 180.01 ; 50.00-5.00 = 45.00 ; sum 225.01
#   tax 7.5% = 16.87575 -> 16.88, split 16.88 x 180.01/225.01 = 13.50415
#     -> 13.50 and the remainder 3.38
#   amounts: 200.01-20.00+13.50 = 193.51 ; 50.00-5.00+3.38 = 48.38
#   total = 193.51 + 48.38 = 241.89 = 250.01 - 25.00 + 16.88
#
# DIGEST STATUS: ACCEPTED_QUOTE_VECTOR_V2_SNAPSHOT_SHA256 was filled from the
# hashlib-only test in hosted CI (run 49487155964), which imports no Sales code.
# The independent cross-check is the V2 parse test: from_payload verifies the
# same value through Sales' own canonical_digest, a separate implementation from
# hashlib. The producer-agreement test shows the literal bytes equal what
# accept_quote emits.
# --------------------------------------------------------------------------

ACCEPTED_QUOTE_VECTOR_V2_PARTY_SYSTEM: Final = "party"
ACCEPTED_QUOTE_VECTOR_V2_PARTY_REFERENCE: Final = "party-v2-0001"
ACCEPTED_QUOTE_VECTOR_V2_PARTY_ROLE: Final = "ACCOUNT_HOLDER"

ACCEPTED_QUOTE_VECTOR_V2_TENANT_ID: Final = "6a1d2e3f-4b5c-4d6e-8f70-81920a3b4c5d"
ACCEPTED_QUOTE_VECTOR_V2_QUOTE_ID: Final = "c3d4e5f6-0718-4a29-8b3c-4d5e6f708192"
ACCEPTED_QUOTE_VECTOR_V2_EVENT_ID: Final = "e5f60718-293a-4c4b-8d5e-6f7081920314"
ACCEPTED_QUOTE_VECTOR_V2_OTHER_EVENT_ID: Final = "f6071829-3a4b-4d5c-8e6f-708192031425"

ACCEPTED_QUOTE_VECTOR_V2_SNAPSHOT_SHA256: Final = (
    "3fc1a2b720457a0192f1f71efd0ce102c295470fb166458c86e6488555c3364e"
)

ACCEPTED_QUOTE_VECTOR_V2_CANONICAL_BYTES: Final = (
    b'{"accepted_at":"2026-12-15 12:00:00+00:00",'
    b'"accepted_by":{"kind":"user","opaque_id":"user-v2"},'
    b'"currency":"NGN","discount_amount":"25.00",'
    b'"event_id":"e5f60718-293a-4c4b-8d5e-6f7081920314",'
    b'"lead_id":"d4e5f607-1829-4b3a-9c4d-5e6f70819203",'
    b'"lines":['
    b'{"amount":"193.51","catalogue_ref":"offer:dia:v5",'
    b'"description":"Dedicated internet","discount_amount":"20.00",'
    b'"gross_amount":"200.01","line_id":"a3333333-3333-4333-8333-333333333333",'
    b'"position":1,"pricing_snapshot_ref":"price:dia:2026-12-15",'
    b'"quantity":"2.000000","tax_amount":"13.50","unit_price":"100.005000"},'
    b'{"amount":"48.38","catalogue_ref":"offer:install:v1",'
    b'"description":"Installation","discount_amount":"5.00",'
    b'"gross_amount":"50.00","line_id":"b4444444-4444-4444-8444-444444444444",'
    b'"position":2,"pricing_snapshot_ref":"price:install:2026-12-15",'
    b'"quantity":"1.000000","tax_amount":"3.38","unit_price":"50.000000"}],'
    b'"quote_id":"c3d4e5f6-0718-4a29-8b3c-4d5e6f708192",'
    b'"sales_subject":{"kind":"party","opaque_id":"party-v2-0001","version":"1"},'
    b'"sales_subject_label":"Example Customer V2 Ltd","schema_version":1,'
    b'"subtotal":"250.01","tax_total":"16.88",'
    b'"tenant_id":"6a1d2e3f-4b5c-4d6e-8f70-81920a3b4c5d","total":"241.89"}'
)


def _v2_unsigned() -> dict[str, object]:
    return cast(dict[str, object], json.loads(ACCEPTED_QUOTE_VECTOR_V2_CANONICAL_BYTES))


def _resigned(unsigned: dict[str, object]) -> dict[str, object]:
    """Sign with hashlib only (no Sales code), for variants that must verify."""
    encoded = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()
    payload = dict(unsigned)
    payload["accepted_snapshot_sha256"] = hashlib.sha256(
        DIGEST_DOMAIN_V1.encode() + b"\x00" + encoded
    ).hexdigest()
    return payload


def v2_valid_payload() -> dict[str, object]:
    """The V2 owner wire payload, built from the canonical bytes."""
    payload = _v2_unsigned()
    payload["accepted_snapshot_sha256"] = ACCEPTED_QUOTE_VECTOR_V2_SNAPSHOT_SHA256
    return payload


def v2_changed_content_stale_digest_payload() -> dict[str, object]:
    """Same event id, one line description changed, ORIGINAL digest kept.

    Must be refused with ``accepted_quote_digest_mismatch``.
    """
    payload = v2_valid_payload()
    line = cast(list[dict[str, object]], payload["lines"])[0]
    line["description"] = "Dedicated internet (changed)"
    return payload


def v2_changed_content_recomputed_digest_payload() -> dict[str, object]:
    """Same event id, one line description changed, digest RECOMPUTED.

    The parser accepts it (a digest is integrity, not authority). A receiver
    must refuse it because the event id was already consumed with a different
    fingerprint.
    """
    unsigned = _v2_unsigned()
    line = cast(list[dict[str, object]], unsigned["lines"])[0]
    line["description"] = "Dedicated internet (changed)"
    return _resigned(unsigned)


def v2_second_event_same_quote_payload() -> dict[str, object]:
    """A different event id for the same (tenant, quote), validly signed.

    Sales emits one event per quote, so a receiver that already consumed V2 must
    treat this as a conflict on (tenant_id, quote_id), not a new order.
    """
    unsigned = _v2_unsigned()
    unsigned["event_id"] = ACCEPTED_QUOTE_VECTOR_V2_OTHER_EVENT_ID
    return _resigned(unsigned)


__all__ = [
    "ACCEPTED_QUOTE_VECTOR_CANONICAL_BYTES",
    "ACCEPTED_QUOTE_VECTOR_EVENT_ID",
    "ACCEPTED_QUOTE_VECTOR_SNAPSHOT_SHA256",
    "ACCEPTED_QUOTE_VECTOR_V2_CANONICAL_BYTES",
    "ACCEPTED_QUOTE_VECTOR_V2_EVENT_ID",
    "ACCEPTED_QUOTE_VECTOR_V2_OTHER_EVENT_ID",
    "ACCEPTED_QUOTE_VECTOR_V2_PARTY_REFERENCE",
    "ACCEPTED_QUOTE_VECTOR_V2_PARTY_ROLE",
    "ACCEPTED_QUOTE_VECTOR_V2_PARTY_SYSTEM",
    "ACCEPTED_QUOTE_VECTOR_V2_QUOTE_ID",
    "ACCEPTED_QUOTE_VECTOR_V2_SNAPSHOT_SHA256",
    "ACCEPTED_QUOTE_VECTOR_V2_TENANT_ID",
    "DIGEST_DOMAIN_V1",
    "bad_digest_payload",
    "changed_content_payload",
    "v2_changed_content_recomputed_digest_payload",
    "v2_changed_content_stale_digest_payload",
    "v2_second_event_same_quote_payload",
    "v2_valid_payload",
    "valid_payload",
]
