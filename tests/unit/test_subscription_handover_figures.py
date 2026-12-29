"""The first bill after a handover, from the design's table: 1,000 a month from
the 1st, billed after use unless said. Days up to the day said are never asked;
while that day is the newest row, no period is left out without an answer.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_subscriptions import charges, rows
from dotmac_subscriptions.cadence import (
    BillingCadence,
    CadenceAlignment,
    CollectionTiming,
    EndOfMonthRule,
    IntervalUnit,
    ProrationPolicy,
    RateBasis,
)

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()
_EVER = datetime(2000, 1, 1, tzinfo=UTC)


def _at(month: int, day: int = 1, year: int = 2027) -> datetime:
    return datetime(year, month, day, tzinfo=UTC)


_MONTHLY = BillingCadence(
    rate_basis=RateBasis.fixed_per_service_period,
    rate_unit=IntervalUnit.month,
    rate_quantity=Decimal(1),
    service_interval_unit=IntervalUnit.month,
    service_interval_count=1,
    invoice_interval_unit=IntervalUnit.month,
    invoice_interval_count=1,
    collection_timing=CollectionTiming.arrears,
    alignment=CadenceAlignment.contract_anniversary,
    timezone_name="UTC",
    end_of_month_rule=EndOfMonthRule.clamp_to_month_end,
    proration_policy=ProrationPolicy.actual_calendar_days,
)


def _said(day: datetime, **more):
    return SimpleNamespace(
        **{
            "period_index": None,
            "contract_version_id": None,
            "starts_at": day,
            "elsewhere_periods": 0,
            "gap_asked_until": None,
            "discounted": False,
        }
        | more
    )


def _next(monkeypatch, history, *, today, switch, oldest=_EVER, paid_until):
    patch_charges(monkeypatch, "_cadence_from", lambda _v: _MONTHLY)
    version = SimpleNamespace(
        id=uuid.uuid4(), starts_at=_at(1, year=2026), ends_at=None
    )
    gap: list = []
    found = rows._next_postpaid(
        [version],
        history,
        False,
        today,
        oldest,
        paid_until,
        since_from=switch,
        unanswered=gap,
    )
    return (None if found is None else (found[2], found[3])), gap


def test_the_rest_of_the_month_after_the_day(monkeypatch) -> None:
    said = _said(_at(1, 15))

    found, gap = _next(
        monkeypatch, [said], today=_at(2), switch=_at(1), paid_until=_at(1, 15)
    )

    assert found == (_at(1, 15), _at(2)) and not gap


def test_a_later_switch_waits_for_an_answer(monkeypatch) -> None:
    said = _said(_at(1, 15))

    found, gap = _next(
        monkeypatch, [said], today=_at(2), switch=_at(1, 20), paid_until=_at(1, 15)
    )

    assert found is None and gap == [(_at(1, 15), _at(2))]


def test_ask_them(monkeypatch) -> None:
    said = _said(_at(1, 15), gap_asked_until=_at(1, 20))

    found, gap = _next(
        monkeypatch, [said], today=_at(2), switch=_at(1, 20), paid_until=_at(1, 15)
    )

    assert found == (_at(1, 15), _at(2)) and not gap


def test_leave_them_is_a_later_day(monkeypatch) -> None:
    said = _said(_at(1, 20))

    found, gap = _next(
        monkeypatch, [said], today=_at(2), switch=_at(1, 20), paid_until=_at(1, 20)
    )

    assert found == (_at(1, 20), _at(2)) and not gap


@pytest.mark.parametrize("asked", [None, _at(1, 1, 2027)], ids=["waits", "asked"])
def test_older_than_a_run_looks_back(monkeypatch, asked) -> None:
    said = _said(_at(11, 1, 2026), gap_asked_until=asked)

    found, gap = _next(
        monkeypatch,
        [said],
        today=_at(1),
        switch=_at(11, 1, 2026),
        oldest=_at(12, 17, 2026),
        paid_until=_at(11, 1, 2026),
    )

    if asked is None:
        assert found is None and gap == [(_at(11, 1, 2026), _at(12, 1, 2026))]
    else:
        assert found == (_at(11, 1, 2026), _at(12, 1, 2026))


def test_without_a_said_day_nothing_changes(monkeypatch) -> None:
    found, gap = _next(
        monkeypatch, [], today=_at(3), switch=_at(1, 20), paid_until=None
    )

    # begun before the switch: never asked, and nobody waits
    assert found == (_at(2), _at(3)) and not gap


@pytest.mark.parametrize(
    ("history", "discounted"),
    [
        ([_said(_at(3), elsewhere_periods=2)], True),
        ([_said(_at(3), elsewhere_periods=3)], False),
        # said again is a correction, not two more
        ([_said(_at(3), elsewhere_periods=2)] * 2, True),
    ],
)
def test_discount_periods_used_elsewhere(monkeypatch, history, discounted) -> None:
    line = SimpleNamespace(
        discount_amount=Decimal(100), discount_periods=3, discount_until=None
    )
    patch_charges(monkeypatch, "line_state", lambda *a: None)

    assert (
        charges._discounted(None, TENANT, line, history, date(2027, 3, 1)) is discounted
    )


@pytest.mark.parametrize(
    ("counted_from", "paused_on", "moved"),
    [
        (date(2027, 2, 6), date(2027, 2, 1), 5),  # "it is in the day already"
        (None, date(2027, 2, 1), 10),  # "it isn't"
    ],
)
def test_a_pause_running_at_the_handover(
    monkeypatch, counted_from, paused_on, moved
) -> None:
    said = _said(_at(2, 21), pause_from=counted_from, moved_days=0)
    patch_charges(monkeypatch, "_setting", lambda db, t, spec: "moves" in spec.key)
    patch_charges(monkeypatch, "company_day", lambda db, t, at: at.date())
    patch_charges(monkeypatch, "_asked", lambda *a: [said])
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(ends_at=_at(2, 21)),
    )
    patch_charges(monkeypatch, "write_audit_event", lambda *a, **k: None)
    found = [SimpleNamespace(all=lambda: [uuid.uuid4()]), []]
    db = SimpleNamespace(scalars=lambda *a: found.pop(0))
    contract = SimpleNamespace(tenant_id=TENANT, id=uuid.uuid4())

    charges.move_paid_days(db, contract, paused_on, _at(2, 11), own=False)

    assert said.moved_days == moved
