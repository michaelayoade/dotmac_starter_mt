"""The ONE place billing pins accounting's published intake schema digest.

Pinned to accounting's FINAL ``SCHEMA_DIGEST_V1`` (architect diff-check
REVIEW-R1b). The kit-backed tests in ``tests/test_billing_posting_conformance.py``
skip themselves until accounting PR #1225 is on main (its conformance kit cannot
be imported before), then run against this value. Nothing else in billing refers
to the digest; never compute it here.
"""

from __future__ import annotations

from typing import Final

#: Accounting's FINAL ``SCHEMA_DIGEST_V1`` (architect diff-check REVIEW-R1b).
A1_SCHEMA_DIGEST_V1: Final[str | None] = (
    "c5b8095088051ece6e9ce70aeac6136da211a9f2124d135cc3f9ad4c25046713"
)
A1_PIN_PENDING_REASON: Final = (
    "accounting posting-intake contract (Starter PR #1225, GAP-7 A1) is not on main, "
    "so dotmac_accounting.posting_conformance cannot be imported; runs once it "
    "merges against SCHEMA_DIGEST_V1 "
    "c5b8095088051ece6e9ce70aeac6136da211a9f2124d135cc3f9ad4c25046713"
)
