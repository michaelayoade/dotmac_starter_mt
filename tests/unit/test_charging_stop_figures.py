"""The warning before a prepaid stop and the charge use one calculation, at
today's VAT; with stops off nothing waits for a message.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging, funded_charge
from dotmac_subscriptions import charges

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _money(amount: str) -> SimpleNamespace:
    return SimpleNamespace(amount=Decimal(amount))


@pytest.mark.parametrize("today", ["107.50", "110.00"])
def test_the_warning_asks_what_the_charge_asks(monkeypatch, today: str) -> None:
    """100.00 last invoiced at 7.5% (107.50); the charge taxed today."""
    charge = SimpleNamespace()
    monkeypatch.setattr(charging, "_total", lambda db, scope, asked: _money(today))
    assert charging.total_again(None, TENANT, charge) == Decimal(today)


def test_a_total_that_cannot_be_worked_out_is_none(monkeypatch) -> None:
    def refused(*a):
        raise charging.DocumentsRefused("tax_missing", "No tax.")

    monkeypatch.setattr(charging, "_total", refused)
    assert charging.total_again(None, TENANT, SimpleNamespace()) is None


@pytest.mark.parametrize(
    ("needs", "there", "waits"),
    [("107.50", True, False), ("110.00", False, True), (None, True, True)],
)
def test_after_a_rise_of_vat_the_customer_is_warned(
    monkeypatch, needs, there, waits
) -> None:
    """Balance 107.50. At 7.5% it is enough; at 10% 110.00 is needed, so the
    period waits for the message. A total that can't be worked out: warned."""
    asked: list[object] = []
    patch_charges(monkeypatch, "stops_apply", lambda *a: True)
    patch_charges(monkeypatch, "_row_key", lambda row: None)
    patch_charges(monkeypatch, "_setting", lambda *a: 3)
    patch_charges(
        monkeypatch, "total_again", lambda *a: None if needs is None else Decimal(needs)
    )
    patch_charges(
        monkeypatch, "money_is_there", lambda *a: (asked.append(a[-1]), there)[1]
    )
    patch_charges(monkeypatch, "_BOUNCE_WARNING", [lambda *a: None])
    row = SimpleNamespace(
        moved_days=0, bounce_stop_on=None, bounce_told_at=None, bounce_needs=None
    )
    state = SimpleNamespace(
        bounced_at=datetime(2027, 4, 1, tzinfo=UTC),
        ends_at=datetime(2027, 3, 25, tzinfo=UTC),
    )
    charge = SimpleNamespace()
    now = datetime(2027, 4, 2, tzinfo=UTC)
    patch_charges(monkeypatch, "company_day", lambda db, t, m: m.date())
    found = charges._before_the_stop(
        None,
        TENANT,
        SimpleNamespace(),
        row,
        state,
        now,
        True,
        charge,
    )
    assert found is waits
    assert asked == ([] if needs is None else [Decimal(needs)])


def test_with_stops_off_nothing_waits_for_a_message(monkeypatch) -> None:
    patch_charges(monkeypatch, "stops_apply", lambda *a: False)
    patch_charges(
        monkeypatch, "money_is_there", lambda *a: pytest.fail("no stop to weigh")
    )
    state = SimpleNamespace(
        bounced_at=datetime(2027, 4, 1, tzinfo=UTC),
        ends_at=datetime(2027, 3, 25, tzinfo=UTC),
    )
    now = datetime(2027, 4, 2, tzinfo=UTC)
    assert charges._before_the_stop(None, TENANT, None, None, state, now, True) is False


def _two_periods(monkeypatch, unused: str, gone: tuple[str, ...]) -> bool:
    """Two periods billed 107.50 each, asked 110.00 at today's tax."""
    billed = SimpleNamespace(
        total_amount=SimpleNamespace(
            amount=Decimal("107.50"), currency=SimpleNamespace(code="NGN")
        )
    )
    source = SimpleNamespace(
        read=lambda db, tenant, key: (
            None if key in gone else SimpleNamespace(sale_line=None)
        )
    )
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: billed)
    )
    monkeypatch.setattr(charging, "_source", lambda key: source)
    monkeypatch.setattr(
        charging, "_total", stand_in(charging._total, lambda *a: _money("110.00"))
    )
    monkeypatch.setattr(
        charging,
        "get_funding_availability",
        stand_in(charging.get_funding_availability, lambda *a, **k: None),
    )
    monkeypatch.setattr(
        charging, "order_held", stand_in(charging.order_held, lambda *a: None)
    )
    monkeypatch.setattr(
        charging,
        "free_money",
        stand_in(charging.free_money, lambda *a, **k: Decimal(unused)),
    )
    monkeypatch.setattr(
        funded_charge,
        "goodwill_left",
        stand_in(funded_charge.goodwill_left, lambda *a: Decimal(0)),
    )
    return charging.covers_again(None, TENANT, uuid.uuid4(), "first", beside=["second"])


@pytest.mark.parametrize(("unused", "covered"), [("217.50", False), ("220.00", True)])
def test_several_services_are_each_taxed_today(monkeypatch, unused, covered) -> None:
    assert _two_periods(monkeypatch, unused, ()) is covered


def test_a_period_no_longer_held_counts_as_billed(monkeypatch) -> None:
    assert _two_periods(monkeypatch, "217.50", ("second",)) is True
