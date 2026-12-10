"""The ONE place billing pins accounting's published intake schema digest.

Pinned to accounting's FINAL ``SCHEMA_DIGEST_V1`` (architect diff-check
REVIEW-R1b). The kit-backed tests in ``tests/test_billing_posting_conformance.py``
skip themselves until accounting PR #1225 is on main (its conformance kit cannot
be imported before), then run against this value (verified against #1225 at
51462e13: nothing skipped). Nothing else in billing refers
to the digest; never compute it here.
"""

from __future__ import annotations

from typing import Final

#: Accounting's FINAL ``SCHEMA_DIGEST_V1`` (architect diff-check REVIEW-R1b).
A1_SCHEMA_DIGEST_V1: Final[str | None] = (
    "7b7c31ba7752db9a68fac59fed618a58d2efda1cbbea89d426189d5b556fdcf0"
)
A1_PIN_PENDING_REASON: Final = (
    "accounting posting-intake contract (Starter PR #1225, GAP-7 A1) is not on main, "
    "so dotmac_accounting.posting_conformance cannot be imported; runs once it "
    "merges against SCHEMA_DIGEST_V1 "
    "7b7c31ba7752db9a68fac59fed618a58d2efda1cbbea89d426189d5b556fdcf0"
)
