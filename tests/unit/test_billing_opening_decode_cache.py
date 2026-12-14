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


def test_the_same_content_is_decoded_once_and_reused_within_a_scope():
    with q.decode_scope():
        first = q._decode_row(_row(PAYLOAD), _Root)
        second = q._decode_row(_row(dict(PAYLOAD)), _Root)
        assert second is first and len(q._DECODED.get()) == 1


def test_outside_a_scope_nothing_is_cached_and_the_scope_drops_its_values():
    first = q._decode_row(_row(PAYLOAD), _Root)
    assert q._DECODED.get() is None
    assert q._decode_row(_row(PAYLOAD), _Root) == first
    with q.decode_scope():
        q._decode_row(_row(PAYLOAD), _Root)
    assert q._DECODED.get() is None  # a worker pins nothing between runs


def test_a_wrong_digest_is_refused_even_when_the_content_is_cached():
    with q.decode_scope():
        q._decode_row(_row(PAYLOAD), _Root)
        bad = {"evidence": PAYLOAD, "evidence_digest": "0" * 64}
        with pytest.raises(BillingRuleViolation) as refused:
            q._decode_row(bad, _Root)
    assert refused.value.code.endswith("opening_evidence_integrity")


def test_changed_content_with_a_recomputed_digest_is_validated_afresh():
    with q.decode_scope():
        q._decode_row(_row(PAYLOAD), _Root)
        invalid = {"leaves": [{"name": "", "count": 1}]}  # empty field: refused
        with pytest.raises(BillingRuleViolation):
            q._decode_row(_row(invalid), _Root)
        other = {"leaves": [{"name": "c", "count": 3}]}
        assert q._decode_row(_row(other), _Root).leaves[0].name == "c"


def test_a_failed_decode_is_never_cached():
    invalid = {"leaves": [{"name": "x", "count": True}]}  # bool is not an int here
    with q.decode_scope():
        for _ in range(2):
            with pytest.raises(BillingRuleViolation):
                q._decode_row(_row(invalid), _Root)
        assert not q._DECODED.get()


def test_the_scope_is_bounded_and_nested_scopes_share_the_outer_one():
    with q.decode_scope():
        for index in range(q._DECODED_LIMIT + 3):
            q._decode_row(
                _row({"leaves": [{"name": f"n{index}", "count": index}]}), _Root
            )
        assert len(q._DECODED.get()) == q._DECODED_LIMIT
        outer = q._DECODED.get()
        with q.decode_scope():
            assert q._DECODED.get() is outer


def test_a_seeded_value_is_only_served_for_the_payload_that_was_stored():
    seeded = _Root((_Leaf("a", 1), _Leaf("b", 2)))
    with q.decode_scope():
        q.seed_decoded(_Root, PAYLOAD, seeded)
        assert q._decode_row(_row(PAYLOAD), _Root) is seeded
        other = {"leaves": [{"name": "z", "count": 9}]}
        assert q._decode_row(_row(other), _Root).leaves[0].name == "z"
    q.seed_decoded(_Root, PAYLOAD, seeded)  # outside a scope: ignored
    assert q._DECODED.get() is None
