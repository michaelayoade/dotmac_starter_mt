"""A supplier another application sent is not made twice, and a supplier is
never merged away."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.lists import ActionRefused, SaidRefusal
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_party import openers
from dotmac_party.contracts import MergeRefused
from dotmac_payables import supplier_offers, supplier_party


def test_a_likely_supplier_is_named_before_a_new_one_is_made(monkeypatch) -> None:
    offer = SimpleNamespace(name="Acme", email=None, phone=None)
    monkeypatch.setattr(
        supplier_offers, "_offer", stand_in(supplier_offers._offer, lambda *_: offer)
    )
    monkeypatch.setattr(
        supplier_party,
        "likely",
        stand_in(supplier_party.likely, lambda *_: [(uuid4(), "Acme Limited")]),
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), can=lambda _: True)
    with pytest.raises(SaidRefusal) as said:
        supplier_offers.take_new(ctx, uuid4(), {"payment_days": "30"})
    # the sentence the page shows names it
    assert "Acme Limited" in said.value.word.default


@pytest.mark.parametrize(("found", "refused"), [(uuid4(), True), (None, False)])
def test_a_supplier_is_never_the_one_that_goes(found, refused) -> None:
    db = SimpleNamespace(scalar=lambda _: found)
    run = supplier_party.MERGE_GUARD.run
    if refused:
        with pytest.raises(MergeRefused):
            run(db, uuid4(), uuid4(), uuid4())
    else:
        run(db, uuid4(), uuid4(), uuid4())


def test_a_match_is_not_undone_without_a_reason() -> None:
    ctx = SimpleNamespace(can=lambda _: True)
    with pytest.raises(ActionRefused):
        supplier_offers.undo(ctx, uuid4(), {"why": " "})


def test_customer_service_cannot_correct_a_customer_who_is_also_a_supplier(
    monkeypatch,
) -> None:
    both = [
        SimpleNamespace(change_right="customers.manage"),
        SimpleNamespace(change_right="payables.supplier.change"),
    ]
    monkeypatch.setattr(openers, "opening", lambda *_: both)
    monkeypatch.setattr(openers, "unloaded", lambda *_: ())
    missing = openers.missing_rights(
        None, uuid4(), uuid4(), lambda right: right == "customers.manage"
    )
    assert missing == ["payables.supplier.change"]
