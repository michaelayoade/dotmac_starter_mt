"""The ONE place billing pins accounting's published intake schema digest.

Pinned to accounting's FINAL ``SCHEMA_DIGEST_V1`` (accounting PR #1225, on main).
``tests/test_billing_posting_conformance.py`` asserts it equals accounting's own
value and runs accounting's producer kit against billing. Nothing else in billing
refers to the digest; never compute it here.
"""

from __future__ import annotations

from typing import Final

#: Accounting's FINAL ``SCHEMA_DIGEST_V1`` (architect diff-check REVIEW-R1b).
A1_SCHEMA_DIGEST_V1: Final[str] = (
    "7b7c31ba7752db9a68fac59fed618a58d2efda1cbbea89d426189d5b556fdcf0"
)
