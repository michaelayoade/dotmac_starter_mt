"""Running services loaded at moving in: from the said day nothing is left out
and nothing is asked twice; the run for services leaves them alone; the file
asks three rights beside the import's.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.automation_port import ScheduledRule
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import (
    declared,
    handover_file,
    price_changes,
    rows,
    running,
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
from dotmac_subscriptions.definitions import (
    ACTIVATE,
    OPENING_RIGHT,
    PLAN_PRICE,
    WRITE,
)
from dotmac_subscriptions.handover import Day, Said, digest
from dotmac_subscriptions.settings import HANDOVER_ALLOWED

from tests.subscription_charges import patch_charges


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


def _said(day: datetime, carried: bool):
    return SimpleNamespace(
        period_index=None,
        contract_version_id=None,
        starts_at=day,
        elsewhere_periods=0,
        gap_asked_until=None,
        carried_in=carried,
    )


def _next(monkeypatch, history, *, paid_until):
    patch_charges(monkeypatch, "_cadence_from", lambda _v: _MONTHLY)
    version = SimpleNamespace(
        id=uuid.uuid4(), starts_at=_at(1, year=2026), ends_at=None
    )
    gap: list = []
    # charging switched on 1 February; the file said 20 December, and a run
    # looks back only to 1 January
    found = rows._next_postpaid(
        [version],
        history,
        False,
        _at(2, 1),
        _at(1, 1),
        paid_until,
        since_from=_at(2, 1),
        unanswered=gap,
        carried=history[0].carried_in,
    )
    return (None if found is None else (found[2], found[3])), gap


def test_a_carried_in_line_is_asked_from_its_day(monkeypatch) -> None:
    day = _at(12, 20, 2026)

    found, gap = _next(monkeypatch, [_said(day, True)], paid_until=day)

    assert found == (day, _at(1, 1)) and not gap


def test_a_handover_still_waits_for_an_answer(monkeypatch) -> None:
    day = _at(12, 20, 2026)

    found, gap = _next(monkeypatch, [_said(day, False)], paid_until=day)

    assert found is None and gap


def test_only_the_newest_said_day_counts() -> None:
    old, new = _said(_at(1), True), _said(_at(3), False)
    asked = SimpleNamespace(elsewhere_periods=None)

    assert rows.carried_line([old, asked]) is True
    assert rows.carried_line([old, asked, new]) is False
    assert rows.carried_line([asked]) is False


def test_carried_in_is_another_saying_than_a_handover() -> None:
    service, day = uuid.uuid4(), Day(date(2027, 1, 14))

    assert digest(service, Said("last_day", "w", day=day)) != digest(
        service, Said("last_day", "w", day=day, carried=True)
    )


def test_their_reference_is_the_same_row_and_never_our_id() -> None:
    tenant = uuid.uuid4()

    assert running.source_id(tenant, "A1") == running.source_id(tenant, "A1")
    assert running.source_id(tenant, "A1") != running.source_id(uuid.uuid4(), "A1")


def test_refused_while_a_scheduled_automation_on_subscriptions_is_on(
    monkeypatch,
) -> None:
    rule = ScheduledRule(uuid.uuid4(), "Nightly notice", "subscription", True)
    monkeypatch.setattr(running, "charged_here", lambda: True)
    monkeypatch.setattr(
        running,
        "first_charging_from",
        stand_in(running.first_charging_from, lambda *a: None),
    )
    monkeypatch.setattr(running, "scheduled_rules", lambda *a: (rule,))
    ctx = SimpleNamespace(db=None, tenant_id=uuid.uuid4(), can=lambda right: True)

    with pytest.raises(running.Refused, match="Nightly notice"):
        running.bring_in(ctx, _service())


def test_the_file_asks_the_start_and_price_rights_too() -> None:
    kind = handover_file.RUNNING_KIND

    assert kind.money is True
    assert kind.permission == OPENING_RIGHT
    assert set(kind.also) == {ACTIVATE, PLAN_PRICE, WRITE}
    assert handover_file.module.switch == HANDOVER_ALLOWED
    assert rows.RUNNING_SOURCE in declared.base.obligation_sources


def test_refused_once_charging_was_ever_switched_on(monkeypatch) -> None:
    monkeypatch.setattr(running, "charged_here", lambda: True)
    monkeypatch.setattr(
        running,
        "first_charging_from",
        stand_in(running.first_charging_from, lambda *a: date(2027, 2, 1)),
    )
    said = running.Service(
        "A1",
        "C1",
        "P1",
        Decimal(10),
        "NGN",
        "standard",
        False,
        date(2026, 1, 1),
        date(2027, 1, 1),
        date(2027, 1, 20),
        False,
    )
    ctx = SimpleNamespace(db=None, tenant_id=uuid.uuid4())

    with pytest.raises(running.Refused, match="switched on"):
        running.bring_in(ctx, said)


def test_a_day_is_said_for_both() -> None:
    with pytest.raises(running.Refused, match="first day not paid"):
        running.read(
            {
                "price": "10",
                "running_since": "2026-01-01",
                "billed_until": "2027-01-01",
            }
        )


@pytest.mark.parametrize(
    ("first", "since", "carried"),
    [
        (None, _at(2, 1), True),  # the first switch being looked at
        (date(2027, 2, 1), _at(2, 1), True),
        # charging was off for months, and is on again from June
        (date(2027, 1, 1), _at(6, 1), False),
    ],
    ids=["preview", "first-switch", "after-months-off"],
)
def test_only_the_first_switch_asks_back(monkeypatch, first, since, carried) -> None:
    monkeypatch.setattr(
        rows,
        "first_charging_from",
        stand_in(rows.first_charging_from, lambda *a: first),
    )
    monkeypatch.setattr(rows, "company_midnight", lambda _d, _t, day: _at(day.month))
    history = [_said(_at(12, 20, 2026), True)]

    assert rows.carried_now(None, uuid.uuid4(), history, since) is carried


def _service(**more):
    return running.Service(
        **{
            "reference": "A1",
            "customer_number": "C1",
            "plan": "P1",
            "price": Decimal(10),
            "currency": "NGN",
            "tax_category": "standard",
            "includes_tax": False,
            "running_since": date(2026, 1, 15),
            "billed_until": date(2027, 1, 1),
            "paid_until": date(2027, 1, 1),
            "paused": False,
        }
        | more
    )


@pytest.mark.parametrize(
    "other",
    [
        {"plan": "P2"},
        {"tax_category": "exempt"},
        {"includes_tax": True},
        {"paused": True},
        {"customer_number": "C2"},
        {"every": "year:1"},
        {"billed": "advance"},
        {"price_agreed": False},
    ],
)
def test_the_same_reference_saying_otherwise_is_refused(monkeypatch, other) -> None:
    line = SimpleNamespace(
        unit_price=Decimal(10),
        currency="NGN",
        tax_category="standard",
        price_includes_tax=False,
        price_source="agreed",
        product_link_ref=str(uuid.uuid4()),
        contract_version_id=uuid.uuid4(),
    )
    kept = SimpleNamespace(id=uuid.uuid4(), pause_included=None)
    db = SimpleNamespace(
        scalar=lambda *a: date(2026, 12, 31),
        scalars=lambda *a: SimpleNamespace(one_or_none=lambda: line),
        get=lambda *a: SimpleNamespace(
            invoice_interval_unit="month",
            invoice_interval_count=1,
            collection_timing="arrears",
        ),
    )
    owner = uuid.uuid4()
    monkeypatch.setattr(
        running, "_customer", lambda _c, n: owner if n == "C1" else uuid.uuid4()
    )
    monkeypatch.setattr(
        running, "by_reference", stand_in(running.by_reference, lambda *a: kept)
    )
    monkeypatch.setattr(
        running, "_code_of", stand_in(running._code_of, lambda *a: "P1")
    )
    ctx = SimpleNamespace(db=db, tenant_id=uuid.uuid4())
    contract = SimpleNamespace(
        id=uuid.uuid4(), customer_id=owner, started_on=date(2026, 1, 15)
    )

    assert running.differs(ctx, contract, _service()) is False
    assert running.differs(ctx, contract, _service(**other)) is True


def test_the_invoice_day_stays(monkeypatch) -> None:
    """Running since the 15th, billed on the 1st, a plan version of the 17th:
    counted from the first day nobody billed, the first period is the whole
    month."""
    patch_charges(monkeypatch, "_cadence_from", lambda _v: _MONTHLY)
    version = SimpleNamespace(
        id=uuid.uuid4(), starts_at=_at(11, 17, 2026), ends_at=None
    )
    day = _at(1, 1)

    found = rows._next_postpaid(
        [version],
        [_said(day, True)],
        False,
        _at(2, 1),
        _at(1, 1),
        day,
        day,  # counts from
        since_from=_at(2, 1),
        unanswered=[],
        carried=True,
    )

    assert (found[2], found[3]) == (_at(1, 1), _at(2, 1))


def test_a_paused_service_owes_nothing_for_the_days_it_stood_still(
    monkeypatch,
) -> None:
    """Loaded paused, its said day is a plain one: billed after use it waits for
    "ask them" or "leave them"."""
    day = _at(12, 20, 2026)

    found, gap = _next(monkeypatch, [_said(day, False)], paid_until=day)

    assert found is None and gap


def test_two_rows_with_one_old_number_are_refused() -> None:
    """Two customers under one number would be one service: refused before
    anything is looked up or made."""
    record = SimpleNamespace(
        rows=({"account_number": "C1"}, {"account_number": "C2"}), first={}
    )

    issues = handover_file._moved_check(None, record)

    assert [one.message for one in issues] == [
        "This number is in the file more than once"
    ]


@pytest.mark.parametrize("words", ["", "Head office link", "x" * 300])
def test_the_old_number_is_always_in_the_description(words) -> None:
    named = running._named(_service(description=words))

    assert len(named) <= 255
    assert "ld number A1" in named


@pytest.mark.parametrize(
    ("said", "setting", "moves"),
    [
        ("", False, False),
        ("yes", False, False),
        ("no", False, True),
        ("no", True, False),
    ],
    ids=["empty", "yes", "no-setting-off", "no-setting-on"],
)
def test_an_agreed_price_brought_along_never_moves(
    monkeypatch, said, setting, moves
) -> None:
    read = running.read(
        {
            "price": "100",
            "price_agreed": said,
            "running_since": "2026-01-01",
            "billed_until": "2027-01-01",
            "paid_until": "2027-01-01",
        }
    )
    line = SimpleNamespace(price_source=running._price_source(False, read))
    monkeypatch.setattr(
        price_changes, "_setting", stand_in(price_changes._setting, lambda *a: setting)
    )

    assert (price_changes.protected(None, uuid.uuid4(), line) == "") is moves


def test_a_plans_own_price_stays_the_plans() -> None:
    assert running._price_source(True, _service()) == "plan_version"


def test_the_file_may_leave_out_whether_the_price_was_agreed() -> None:
    fields = {one.name: one for one in handover_file.RUNNING_KIND.fields.fields}

    assert not fields["price_agreed"].required
    assert (fields["price"].label, fields["price_agreed"].label) == (
        "Price",
        "Price was agreed",
    )
