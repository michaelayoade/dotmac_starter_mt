"""The content-keyed decode reuse in ``_decode_row`` never skips a check."""

from __future__ import annotations

from dataclasses import dataclass

import pytest
from dotmac_billing import opening_queries as q
from dotmac_billing._opening_values import OpeningCashValue
from dotmac_billing.errors import BillingRuleViolation
from dotmac_kernel.fingerprints import fingerprint_of


@dataclass(frozen=True, slots=True)
class _Leaf(OpeningCashValue):
    name: str
    count: int


@dataclass(frozen=True, slots=True)
class _Root(OpeningCashValue):
    leaves: tuple[_Leaf, ...]


def _row(payload):
    return {"evidence": payload, "evidence_digest": fingerprint_of(payload)}


PAYLOAD = {"leaves": [{"name": "a", "count": 1}, {"name": "b", "count": 2}]}


@pytest.fixture(autouse=True)
def _clean_cache():
    q._DECODED.clear()
    yield
    q._DECODED.clear()


def test_the_same_content_is_decoded_once_and_reused():
    first = q._decode_row(_row(PAYLOAD), _Root)
    second = q._decode_row(_row(dict(PAYLOAD)), _Root)
    assert second is first and len(q._DECODED) == 1


def test_a_wrong_digest_is_refused_even_when_the_content_is_cached():
    q._decode_row(_row(PAYLOAD), _Root)
    bad = {"evidence": PAYLOAD, "evidence_digest": "0" * 64}
    with pytest.raises(BillingRuleViolation) as refused:
        q._decode_row(bad, _Root)
    assert refused.value.code.endswith("opening_evidence_integrity")


def test_changed_content_with_a_recomputed_digest_is_validated_afresh():
    q._decode_row(_row(PAYLOAD), _Root)
    invalid = {"leaves": [{"name": "", "count": 1}]}  # empty field: refused on decode
    with pytest.raises(BillingRuleViolation):
        q._decode_row(_row(invalid), _Root)
    other = {"leaves": [{"name": "c", "count": 3}]}
    assert q._decode_row(_row(other), _Root).leaves[0].name == "c"


def test_a_failed_decode_is_never_cached():
    invalid = {"leaves": [{"name": "x", "count": True}]}  # bool is not an int here
    for _ in range(2):
        with pytest.raises(BillingRuleViolation):
            q._decode_row(_row(invalid), _Root)
    assert not q._DECODED


def test_the_cache_is_bounded():
    for index in range(q._DECODED_LIMIT + 3):
        q._decode_row(_row({"leaves": [{"name": f"n{index}", "count": index}]}), _Root)
    assert len(q._DECODED) == q._DECODED_LIMIT
