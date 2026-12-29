"""A final bill asks what an ended service used and nobody asked, once.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from types import SimpleNamespace

from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import final_bill

ACCOUNT = uuid.uuid4()


def test_a_second_press_asks_nothing(monkeypatch) -> None:
    asked: list[object] = []
    kept = [["april"], []]
    monkeypatch.setattr(
        final_bill,
        "final_charges",
        stand_in(final_bill.final_charges, lambda *a, **k: kept.pop(0)),
    )
    monkeypatch.setattr(
        final_bill, "ask_for_charges", lambda ctx, charges, key: asked.extend(charges)
    )
    ctx = SimpleNamespace(now=datetime(2026, 12, 27, tzinfo=UTC))
    final_bill.FINAL_BILL.bill(ctx, ACCOUNT)
    final_bill.FINAL_BILL.bill(ctx, ACCOUNT)
    assert asked == ["april"]


def test_a_line_that_could_not_be_billed_is_named(monkeypatch) -> None:
    def found(ctx, account, *, saving, skipped):
        skipped.append(("Fibre 20", "has no VAT category"))
        return []

    monkeypatch.setattr(final_bill, "final_charges", found)
    lines = final_bill.FINAL_BILL.lines(SimpleNamespace(), ACCOUNT)
    assert lines == [("Fibre 20", "not billed: has no VAT category")]
