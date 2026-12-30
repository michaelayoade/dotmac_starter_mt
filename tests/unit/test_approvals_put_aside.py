"""Putting an item aside: a person's own, only while it waits, and reversible."""

from __future__ import annotations

from dotmac_approvals import lists


def test_only_a_waiting_item_is_put_aside_and_only_that_comes_back() -> None:
    waiting = {"state_code": "open", "aside_until": None}
    aside = {"state_code": "open", "aside_until": "2027-01-05"}
    a_kind_row = {"state_code": "", "aside_until": None}
    assert lists.PUT_ASIDE.applies_to is not None
    assert lists.BRING_BACK.applies_to is not None
    assert lists.PUT_ASIDE.applies_to(waiting)
    assert not lists.PUT_ASIDE.applies_to(aside)
    assert not lists.PUT_ASIDE.applies_to(a_kind_row)
    assert lists.BRING_BACK.applies_to(aside)
    assert not lists.BRING_BACK.applies_to(waiting)
    assert lists.PUT_ASIDE.permission == lists.BRING_BACK.permission == lists.READ
