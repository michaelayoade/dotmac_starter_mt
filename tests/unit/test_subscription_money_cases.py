"""The worked-out cases of the money reading of 26 December: 30 days, 10,000 to
16,000 a period, paid on the 1st, changed on the 11th, before VAT. Every amount
here is worked out by hand from the rule."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows._service_period import prorated
from dotmac_money_flows.funded_charge import _amount_at
from dotmac_subscriptions import charges, pages
from dotmac_subscriptions.cadence import (
    BillingCadence,
    CadenceAlignment,
    CollectionTiming,
    EndOfMonthRule,
    IntervalUnit,
    ProrationPolicy,
    RateBasis,
)
from dotmac_subscriptions.plan_change import billed_ahead, days_left, difference
from dotmac_subscriptions.service import FIXED_RATING_POLICY_VERSION

from tests.subscription_charges import patch_charges


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


def _money(amount: str) -> Money:
    return Money.of(Decimal(amount), currency("NGN"))


def _due(level: int, current: int, new: int, today: int, *, credit: bool, moved=0):
    left, whole = days_left(
        date(2026, 4, 1), date(2026, 5, 1), date(2026, 4, today), moved
    )
    return difference(
        Decimal(level),
        Decimal(current),
        Decimal(new),
        left=left,
        whole=whole,
        gives_back=credit,
        cent=Decimal("0.01"),
    )[0]


@pytest.mark.parametrize(
    ("level", "current", "new", "today", "credit", "due"),
    [
        (10000, 10000, 16000, 11, False, "4000.00"),
        (16000, 16000, 10000, 11, True, "-4000.00"),
        (16000, 16000, 10000, 11, False, "0"),
        # down without credit on the 11th, up again on the 21st: paid already
        (16000, 10000, 16000, 21, False, "0"),
        # down with credit on the 11th left 10,000 paid; up again on the 21st
        (10000, 10000, 16000, 21, True, "2000.00"),
        # up on the 11th, up again on the 21st
        (16000, 16000, 19000, 21, False, "1000.00"),
        # up on the 11th, down to 6,000 on the 21st
        (16000, 16000, 6000, 21, True, "-3333.33"),
        # between the plan and what was paid: nothing more
        (16000, 10000, 12000, 21, True, "0"),
    ],
)
def test_the_difference_is_against_what_was_paid(
    level, current, new, today, credit, due
) -> None:
    assert _due(level, current, new, today, credit=credit) == Decimal(due)


def test_up_after_a_pause_of_ten_days_on_the_21st() -> None:
    due = _due(10000, 10000, 16000, 21, credit=False, moved=10)
    assert due == Decimal("4000.00")


def test_an_upgrade_paid_three_days_late_is_smaller() -> None:
    assert prorated(_money("6000"), 17, 30).amount == Decimal("3400.00")


def test_cancelled_on_the_21st_after_an_upgrade_on_the_11th() -> None:
    # 10 of 30 days of the 10,000, and 10 of 30 of the 6,000 difference
    back = (
        prorated(_money("10000"), 10, 30).amount
        + prorated(_money("6000"), 10, 30).amount
    )
    assert back == Decimal("5333.33")


def _cadence(timing: CollectionTiming) -> BillingCadence:
    return BillingCadence(
        rate_basis=RateBasis.fixed_per_service_period,
        rate_unit=IntervalUnit.month,
        rate_quantity=Decimal(1),
        service_interval_unit=IntervalUnit.month,
        service_interval_count=1,
        invoice_interval_unit=IntervalUnit.month,
        invoice_interval_count=1,
        collection_timing=timing,
        alignment=CadenceAlignment.contract_anniversary,
        timezone_name="UTC",
        end_of_month_rule=EndOfMonthRule.clamp_to_month_end,
        proration_policy=ProrationPolicy.actual_calendar_days,
    )


def _terms(monkeypatch, start: datetime, ends: datetime | None = None):
    patch_charges(
        monkeypatch, "_cadence_from", lambda _v: _cadence(CollectionTiming.arrears)
    )
    contract = SimpleNamespace(
        id=uuid.uuid4(), billing_account_id=uuid.uuid4(), counts_from=None
    )
    version = SimpleNamespace(
        id=uuid.uuid4(),
        starts_at=start,
        ends_at=ends,
        rating_policy_version=FIXED_RATING_POLICY_VERSION,
    )
    line = SimpleNamespace(
        tax_category="standard",
        price_includes_tax=False,
        unit_price=Decimal(10000),
        currency="NGN",
        scale=2,
        quantity=Decimal(1),
        discount_amount=Decimal(0),
        discount_until=None,
        add_on=False,
        offer_version_id=uuid.uuid4(),
        offer_version=1,
        description="Home",
        contract_line_key=uuid.uuid4(),
    )
    return contract, version, line


def _row(line, **values: object) -> SimpleNamespace:
    held = {
        "period_index": 0,
        "number": 1,
        "discounted": False,
        "contract_line_key": line.contract_line_key,
    }
    return SimpleNamespace(**{**held, **values})


@pytest.mark.parametrize(("cut", "price"), [(11, "3333.33"), (21, "6666.67")])
def test_billed_after_use_up_to_the_change_or_the_cancel(
    monkeypatch, cut, price
) -> None:
    contract, version, line = _terms(monkeypatch, _at(4), _at(4, cut))
    row = _row(line, starts_at=_at(4), ends_at=_at(4, cut), due_at=_at(4, cut))
    charge = charges._charge(contract, version, line, row)
    assert charge.price.amount == Decimal(price)


def test_prepaid_become_postpaid_is_billed_from_where_the_paid_time_stops(
    monkeypatch,
) -> None:
    contract, version, line = _terms(monkeypatch, _at(1))
    found = charges._next_postpaid([version], [], False, _at(3), _at(1), _at(2, 10))
    assert found is not None
    _, index, starts, ends, due, _skipped = found
    assert (starts, ends) == (_at(2, 10), _at(3))
    row = _row(line, period_index=index, starts_at=starts, ends_at=ends, due_at=due)
    # 19 of the 28 days of February
    charge = charges._charge(contract, version, line, row)
    assert charge.price.amount == Decimal("6785.71")


def test_only_a_period_billed_before_use_waits_for_the_next_one() -> None:
    billed = SimpleNamespace(period_index=2)
    paid = SimpleNamespace(period_index=None)
    assert billed_ahead("advance", "active", billed)
    assert not billed_ahead("arrears", "active", billed)
    assert not billed_ahead("advance", "active", paid)
    assert not billed_ahead("advance", "waiting", None)


def test_an_agreed_price_billed_ahead_begins_with_an_unbilled_period(
    monkeypatch,
) -> None:
    monkeypatch.setattr(pages, "_midnight", lambda ctx, day: _at(day.month, day.day))
    monkeypatch.setattr(pages, "company_day", lambda db, t, at: at.date())
    monkeypatch.setattr(
        pages, "_cadence_from", lambda _v: _cadence(CollectionTiming.advance)
    )
    billed = SimpleNamespace(period_index=0, ends_at=_at(5))
    monkeypatch.setattr(pages, "_asked", stand_in(pages._asked, lambda *a: [billed]))
    current = SimpleNamespace(
        collection_timing="advance", contract_id=uuid.uuid4(), starts_at=_at(4)
    )
    db = SimpleNamespace(get=lambda *a: SimpleNamespace(counts_from=None))
    ctx = SimpleNamespace(db=db, tenant_id=uuid.uuid4())
    line = SimpleNamespace(contract_line_key=uuid.uuid4())
    with pytest.raises(ActionRefused):
        pages._from_an_unbilled_period(ctx, current, line, date(2026, 4, 11))
    start = pages._from_an_unbilled_period(ctx, current, line, date(2026, 5, 1))
    assert start == _at(5)


def test_a_kept_on_period_is_owed_whole_however_late_it_is_paid(monkeypatch) -> None:
    contract, version, line = _terms(monkeypatch, _at(1))
    row = _row(line, period_index=None, due_at=_at(4), starts_at=_at(4), ends_at=_at(5))
    charge = charges._charge(contract, version, line, row)
    assert charge.period_fixed
    assert (charge.starts_at, charge.ends_at) == (_at(4), _at(5))
    assert charge.price.amount == Decimal("10000.00")
    rated = SimpleNamespace(
        period_fixed=True,
        total=_money("10750"),
        period_starts_at=_at(4),
        period_ends_at=_at(5),
        key=None,
    )
    ctx = SimpleNamespace(policy=None, ports=SimpleNamespace(charges=object()))
    assert _amount_at(ctx, rated, _at(7)) == _money("10750")
