"""A service handed over and ended: the final bill after use and paid ahead, who
reads a said day as money paid ahead, and the readiness check that refuses.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import (
    change_over_health,
    charges,
    declared,
    handed_over_ready,
    handover,
    rows,
    stop_open,
)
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


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2027, month, day, tzinfo=UTC)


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


def _wired(monkeypatch, timing: CollectionTiming, line_key) -> list:
    """One line whose newest row says charged elsewhere to 14 January."""
    said = SimpleNamespace(
        period_index=None,
        contract_version_id=None,
        contract_line_key=line_key,
        number=1,
        starts_at=_at(1, 15),
        ends_at=_at(1, 15),
        due_at=_at(1, 15),
        moved_days=0,
        elsewhere_periods=0,
        gap_asked_until=None,
        discounted=False,
    )
    version = SimpleNamespace(id=uuid.uuid4(), starts_at=_at(1), ends_at=None)
    asked: list = []
    patch_charges(monkeypatch, "_versions", lambda *a: [version])
    patch_charges(monkeypatch, "_line", lambda *a: SimpleNamespace())
    patch_charges(monkeypatch, "_asked", lambda *a: [said])
    patch_charges(monkeypatch, "_charged_lines", lambda *a: [line_key])
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(
            state="paid", starts_at=_at(1, 15), ends_at=_at(1, 15)
        ),
    )
    patch_charges(monkeypatch, "_credited_newest", lambda *a: False)
    patch_charges(monkeypatch, "_cadence_from", lambda _v: _cadence(timing))
    patch_charges(monkeypatch, "_discounted", lambda *a: False)
    patch_charges(monkeypatch, "company_day", lambda db, t, at: at.date())
    patch_charges(
        monkeypatch,
        "company_midnight",
        lambda db, t, day: datetime(day.year, day.month, day.day, tzinfo=UTC),
    )

    def _charge(contract, version, line, row, cut=None):
        asked.append((row.starts_at, cut or row.ends_at))
        return SimpleNamespace(price=SimpleNamespace(amount=Decimal(1)))

    patch_charges(monkeypatch, "_charge", _charge)
    return asked


def _contract() -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=TENANT,
        id=uuid.uuid4(),
        ended_on=date(2027, 1, 25),
        counts_from=None,
        count_rule=None,
        started_on=date(2026, 1, 1),
    )


@pytest.mark.parametrize(
    ("switch", "expected", "waits"),
    [
        (_at(1), [(_at(1, 15), _at(1, 25))], False),
        # five days nobody charged: nothing until a person answers
        (_at(1, 20), [], True),
    ],
    ids=["to the end", "waits"],
)
def test_the_final_bill_after_use(monkeypatch, switch, expected, waits) -> None:
    key = uuid.uuid4()
    asked = _wired(monkeypatch, CollectionTiming.arrears, key)
    db = SimpleNamespace(scalars=lambda *a: [key])
    report = charges.AccountReport()

    charges._final_periods(
        db, TENANT, _contract(), _at(2), _at(1), switch, False, report
    )

    assert asked == expected
    assert report.unanswered == ([key] if waits else [])


@pytest.mark.parametrize(
    ("switch", "first"),
    [(_at(1), _at(1, 15)), (_at(1, 20), _at(1, 20))],
    ids=["from the said day", "cut at the switch"],
)
def test_paid_ahead_and_never_stopped(monkeypatch, switch, first) -> None:
    key = uuid.uuid4()
    asked = _wired(monkeypatch, CollectionTiming.advance, key)
    patch_charges(monkeypatch, "never_stopped_for_money", lambda *a: True)
    report = charges.AccountReport()

    charges._later_used(None, TENANT, _contract(), report, switch, False)

    # one period from there, cut at the end; nothing for days before the switch
    assert asked == [(first, _at(1, 25))]


@pytest.mark.parametrize(
    ("said", "pays_first", "ahead"),
    [(False, False, True), (True, True, False), (True, False, True)],
    ids=["a paid row", "said, billed after use", "said, paid ahead"],
)
def test_who_takes_a_said_day_for_money_paid(
    monkeypatch, said, pays_first, ahead
) -> None:
    patch_charges(monkeypatch, "needs_period", lambda *a: pays_first)
    row = SimpleNamespace(period_index=None, elsewhere_periods=0 if said else None)
    contract = SimpleNamespace(billing_account_id=uuid.uuid4())

    assert rows.paid_ahead_row(None, TENANT, contract, row) is ahead


@pytest.mark.parametrize("left", [0, 3], ids=["nothing left", "three left"])
def test_readiness_is_one_counted_question(monkeypatch, left) -> None:
    asked: list = []

    def execute(statement):
        asked.append(statement)
        return SimpleNamespace(one=lambda: (left, "S-1" if left else None))

    tenants = SimpleNamespace(scalars=lambda: [TENANT])
    runtime = SimpleNamespace(
        engine=SimpleNamespace(
            connect=lambda: nullcontext(SimpleNamespace(execute=lambda *a: tenants))
        ),
        tenant_session=lambda _t: nullcontext(SimpleNamespace(execute=execute)),
    )
    monkeypatch.setattr(handed_over_ready, "resolve_database_runtime", lambda: runtime)

    if left:
        with pytest.raises(RuntimeError, match=r"3 services.*S-1"):
            handed_over_ready.all_handed_over()
    else:
        assert handed_over_ready.all_handed_over() is True
    assert len(asked) == 1


def test_what_the_check_cannot_see_always_stands() -> None:
    (line,) = change_over_health.CHANGE_OVER.read(None)

    assert change_over_health.CHANGE_OVER in declared.base.health_sections
    assert "Months of use" in line.name and "taken back" in line.name


_OPEN = stop_open.Open("Months of use not charged", 2, "usage_month", "m-1")


@pytest.mark.parametrize(
    ("last", "found", "refused"),
    [(True, [_OPEN], True), (True, [], False), (False, [_OPEN], False)],
    ids=["the last, something open", "the last, nothing open", "another runs"],
)
def test_the_last_service_isnt_handed_away_while_something_is_open(
    monkeypatch, last, found, refused
) -> None:
    """D-1078."""
    for name, answer in (
        ("charged_here", True),
        ("_setting", True),
        ("_own_service", False),
        ("under_way", []),
        ("last_running", last),
        ("open_before_stop", found),
    ):
        monkeypatch.setattr(handover, name, lambda *a, _v=answer, **k: _v)
    contract = SimpleNamespace(
        id=uuid.uuid4(), charged_elsewhere=False, status="active"
    )
    plan = handover.plan(
        SimpleNamespace(db=None, tenant_id=TENANT),
        contract,
        handover.Said("elsewhere", "moved"),
    )
    assert (handover.LAST_OPEN in plan.problems) is refused
    assert plan.waiting == (["Months of use not charged: 2."] if refused else [])


def test_the_version_that_charges_lists_what_is_open(monkeypatch) -> None:
    """D-1078: each group with one record to open."""
    monkeypatch.setattr(change_over_health, "charged_here", lambda: True)
    monkeypatch.setattr(
        stop_open,
        "open_before_stop",
        stand_in(stop_open.open_before_stop, lambda *a: [_OPEN]),
    )
    context = SimpleNamespace(db=None, tenant_id=TENANT)
    _sentence, line = change_over_health.CHANGE_OVER.read(context)
    assert (line.value, line.of_record) == ("m-1", "usage_month")
