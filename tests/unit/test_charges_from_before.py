"""A charge from before the switch's day is left to a person (D-1851), and data
bought that was never usable in its month is never charged (D-1852). Not run.

Stand-ins: no database; the switch, the accounts and billing's answers are
given by each case.
"""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging, charging_switch, funded_charge, waiting
from dotmac_money_flows.contracts import RatedChargeKeyV1
from dotmac_money_flows.invoice_setup import WaitingStatus
from dotmac_subscriptions import rows
from dotmac_subscriptions.charged import charges as subscription_charges
from dotmac_usage_rating import charges, jobs
from dotmac_usage_rating.models import TopUpState

TENANT = uuid.uuid4()
FIRST_DAY = date(2027, 1, 15)


def _at(day: int, month: int = 1, hour: int = 12) -> datetime:
    return datetime(2027, month, day, hour, tzinfo=UTC)


# ----------------------------------------------------------------- D-1851


def _kept(
    monkeypatch: pytest.MonkeyPatch,
    due: datetime,
    *,
    paid: bool = False,
    by_run: bool = True,
    asked: bool = False,
    declared: Any = None,
    key: Any = None,
    starts: datetime | None = None,
) -> tuple[Any, list[str]]:
    """One charge of 1,000 kept waiting, tried once."""
    done: list[str] = []
    row = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        billing_account_id=uuid.uuid4(),
        source_system="subscriptions",
        source_kind="service",
        source_fact_id=str(uuid.uuid4()),
        source_fact_version="1",
        status=WaitingStatus.waiting,
        reason="no tax set",
    )
    charge = SimpleNamespace(key=key, starts_at=starts, used_in=None, due_at=due)
    db = SimpleNamespace(
        get=lambda *a, **k: row, scalar=lambda *a: _at(20), flush=lambda: None
    )
    monkeypatch.setattr(waiting, "running_job", lambda: "job")
    monkeypatch.setattr(
        charging, "lock_account", stand_in(charging.lock_account, lambda *a: None)
    )
    monkeypatch.setattr(
        funded_charge,
        "try_paid",
        stand_in(funded_charge.try_paid, lambda *a: done.append("paid?")),
    )
    monkeypatch.setattr(
        funded_charge, "is_paid", stand_in(funded_charge.is_paid, lambda *a: paid)
    )
    monkeypatch.setattr(
        charging, "charge_of", stand_in(charging.charge_of, lambda *a: charge)
    )
    monkeypatch.setattr(charging, "declared_begun", declared or (lambda *a: None))
    monkeypatch.setattr(
        charging,
        "_taken",
        stand_in(charging._taken, lambda *a: "answer" if paid or asked else None),
    )
    monkeypatch.setattr(charging_switch, "company_day", lambda d, t, at: at.date())
    monkeypatch.setattr(
        charging_switch,
        "charging_from",
        stand_in(charging_switch.charging_from, lambda *a: FIRST_DAY),
    )
    monkeypatch.setattr(
        charging,
        "ask_for_charges",
        stand_in(charging.ask_for_charges, lambda *a: done.append("asked")),
    )
    waiting.retry(db, TENANT, row.id, by_run=by_run)
    return row, done


def test_before_the_first_day_the_run_asks_nothing(monkeypatch) -> None:
    row, done = _kept(monkeypatch, _at(14))
    assert "asked" not in done
    assert row.reason == waiting.BEFORE_SWITCH
    assert row.status == WaitingStatus.waiting
    # the next day's run: the same
    row, done = _kept(monkeypatch, _at(14))
    assert "asked" not in done and row.reason == waiting.BEFORE_SWITCH


def test_on_the_first_day_the_run_asks(monkeypatch) -> None:
    assert "asked" in _kept(monkeypatch, _at(15))[1]


def test_before_it_but_paid_its_invoice_is_still_made(monkeypatch) -> None:
    row, done = _kept(monkeypatch, _at(14), paid=True)
    assert done == ["paid?", "asked"] and row.reason == "no tax set"


def test_asked_and_waiting_for_money_keeps_its_words(monkeypatch) -> None:
    """Money pays it by itself: nobody is told to press (C2)."""
    row, done = _kept(monkeypatch, _at(14), asked=True)
    assert "asked" in done and row.reason == "no tax set"


def test_before_it_a_person_may_ask(monkeypatch) -> None:
    assert "asked" in _kept(monkeypatch, _at(14), by_run=False)[1]


@pytest.mark.parametrize(
    ("declared", "starts", "used", "said"),
    [
        (_at(20), _at(1), _at(2), 20),
        (None, _at(3), _at(2), 3),
        (None, None, _at(2), 2),
        (None, None, None, 25),
    ],
)
def test_the_day_it_began(monkeypatch, declared, starts, used, said) -> None:
    monkeypatch.setattr(
        charging,
        "declared_begun",
        stand_in(charging.declared_begun, lambda *a: declared),
    )
    monkeypatch.setattr(charging_switch, "company_day", lambda d, t, at: at.date())
    charge = SimpleNamespace(
        key=None,
        starts_at=starts,
        used_in=None if used is None else (used, _at(1, 2)),
        due_at=_at(25),
    )
    assert charging_switch.begun_on(None, TENANT, charge) == date(2027, 1, said)


# ----------------------------------------------------------------- D-1852


def _order(at: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        service_id=uuid.uuid4(),
        state=TopUpState.ordered,
        ordered_at=at,
        period_start=date(2027, 1, 1),
        price=Decimal(500),
    )


def _settle(
    monkeypatch: pytest.MonkeyPatch,
    order: Any,
    today: date,
    *,
    answers: list[str | None],
    prepaid: bool = True,
    gone: bool = False,
    asked_on: uuid.UUID | None = None,
    held: list[uuid.UUID] | None = None,
) -> list[str]:
    """One run over one order; ``answers`` are billing's, one for each asking,
    the last one again and again."""
    done: list[str] = []
    handle = SimpleNamespace(scalars=lambda *a: next(listed), get=lambda *a, **k: order)
    listed = iter([[order.id], []])

    @contextmanager
    def transaction():
        yield handle

    def state(*a: Any) -> Any:
        said = answers.pop(0) if len(answers) > 1 else answers[0]
        done.append(f"read {said}")
        return None if said is None else SimpleNamespace(state=said)

    payer = SimpleNamespace(prepaid=prepaid, billing_account_id=uuid.uuid4())
    # where the charge was asked: the payer's account unless a case says other
    stands_on = None if answers[0] is None else asked_on or payer.billing_account_id
    zone = SimpleNamespace(timezone=UTC)
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        jobs, "_from_plans", stand_in(jobs._from_plans, lambda *a: None)
    )
    monkeypatch.setattr(jobs, "begun_with", stand_in(jobs.begun_with, lambda *a: None))
    monkeypatch.setattr(jobs, "settings_display", lambda *a: zone)
    monkeypatch.setattr(
        jobs,
        "payer_port",
        lambda: SimpleNamespace(payer=lambda *a: None if gone else payer),
    )
    monkeypatch.setattr(jobs, "charge_account", lambda *a: stands_on)
    monkeypatch.setattr(jobs, "bought_key", lambda i: i)
    monkeypatch.setattr(jobs, "charge_state", state)

    def lock(db: Any, tenant_id: uuid.UUID, account: uuid.UUID) -> None:
        done.append("lock")
        if held is not None:
            held.append(account)

    monkeypatch.setattr(jobs, "lock_account", lock)
    monkeypatch.setattr(jobs, "_value", stand_in(jobs._value, lambda *a: True))
    monkeypatch.setattr(jobs, "may_charge", stand_in(jobs.may_charge, lambda *a: False))
    monkeypatch.setattr(
        jobs,
        "ask_for_charges",
        stand_in(jobs.ask_for_charges, lambda *a: pytest.fail("asked while off")),
    )
    monkeypatch.setattr(
        jobs,
        "month_over",
        lambda d, t, row: today.month > row.ordered_at.month,
    )
    jobs.settle_orders(
        SimpleNamespace(transaction=transaction),
        None,
        SimpleNamespace(tenant_id=TENANT),
    )
    return done


@pytest.mark.parametrize("said", [None, "waiting", "withdrawn"])
def test_never_usable_it_lapses_and_nothing_is_asked(monkeypatch, said) -> None:
    order = _order(_at(20))
    done = _settle(monkeypatch, order, date(2027, 2, 1), answers=[said])
    assert order.state == TopUpState.lapsed
    # the account is held before the answer that decides is read; with no
    # charge ever asked there is nothing to pay and nothing to hold
    assert done == (
        [f"read {said}"] if said is None else [f"read {said}", "lock", f"read {said}"]
    )


def test_paid_in_time_it_counts_though_the_run_comes_later(monkeypatch) -> None:
    order = _order(_at(31))
    _settle(monkeypatch, order, date(2027, 2, 1), answers=["paid"])
    assert order.state == TopUpState.usable


def test_money_that_lands_while_it_is_decided_counts(monkeypatch) -> None:
    order = _order(_at(31))
    _settle(monkeypatch, order, date(2027, 2, 1), answers=["waiting", "paid"])
    assert order.state == TopUpState.usable


def test_after_use_invoiced_in_the_month_it_is_usable(monkeypatch) -> None:
    order = _order(_at(20))
    _settle(monkeypatch, order, date(2027, 2, 1), answers=["invoiced"], prepaid=False)
    assert order.state == TopUpState.usable


@pytest.mark.parametrize(
    ("answers", "state"),
    [
        (["waiting"], TopUpState.lapsed),
        (["paid"], TopUpState.usable),
        (["invoiced"], TopUpState.usable),
        (["waiting", "paid"], TopUpState.usable),
    ],
)
def test_with_the_payer_gone_the_charges_account_is_held(
    monkeypatch, answers, state
) -> None:
    """D-1906."""
    order, account, held = _order(_at(20)), uuid.uuid4(), []
    _settle(
        monkeypatch,
        order,
        date(2027, 2, 1),
        answers=list(answers),
        gone=True,
        asked_on=account,
        held=held,
    )
    assert order.state == state
    assert held == [account]


def test_with_the_payer_moved_the_old_account_is_held(monkeypatch) -> None:
    order, account, held = _order(_at(20)), uuid.uuid4(), []
    _settle(
        monkeypatch,
        order,
        date(2027, 2, 1),
        answers=["waiting"],
        asked_on=account,
        held=held,
    )
    assert order.state == TopUpState.lapsed and held == [account]


@pytest.mark.parametrize("kept", ["funded", "waiting", None])
def test_the_account_a_charge_stands_on(monkeypatch, kept) -> None:
    account = uuid.uuid4()
    row = SimpleNamespace(billing_account_id=account)
    monkeypatch.setattr(
        charging, "_find", lambda *a, **k: row if kept == "funded" else None
    )
    monkeypatch.setattr(
        waiting, "_row", lambda *a, **k: row if kept == "waiting" else None
    )
    key = RatedChargeKeyV1("usage_rating", "data_bought", str(uuid.uuid4()), "1")
    assert charging.charge_account(None, TENANT, key) == (kept and account)


def test_invoiced_after_use_is_usable_though_it_pays_ahead_by_now(
    monkeypatch,
) -> None:
    """D-1915."""
    order = _order(_at(20))
    _settle(monkeypatch, order, date(2027, 1, 25), answers=["invoiced"], prepaid=True)
    assert order.state == TopUpState.usable


def test_money_that_needs_a_look_is_left(monkeypatch) -> None:
    order = _order(_at(20))
    _settle(monkeypatch, order, date(2027, 2, 1), answers=["needs_a_look"])
    assert order.state == TopUpState.ordered


@pytest.mark.parametrize(
    ("state", "said", "over", "asked"),
    [
        (TopUpState.lapsed, "paid", False, False),
        (TopUpState.ordered, None, True, False),
        # money comes after the month: the charge is gone, the money stays
        (TopUpState.ordered, "waiting", True, False),
        (TopUpState.ordered, "paid", True, True),
        (TopUpState.ordered, "invoiced", True, True),
        (TopUpState.ordered, None, False, True),
    ],
)
def test_what_billing_reads_of_it(monkeypatch, state, said, over, asked) -> None:
    order = _order(_at(20))
    order.state = state
    found = None if said is None else SimpleNamespace(state=said)
    monkeypatch.setattr(
        charges, "charge_state", stand_in(charges.charge_state, lambda *a: found)
    )
    monkeypatch.setattr(
        charges, "month_over", stand_in(charges.month_over, lambda *a: over)
    )
    assert charges._never_usable(None, TENANT, order) is not asked


def test_half_past_midnight_on_the_first_is_the_new_month(monkeypatch) -> None:
    monkeypatch.setattr(
        charges,
        "load_display",
        lambda *a: SimpleNamespace(timezone="Africa/Lagos"),
    )

    class _IsDatetime(type):
        """``_day`` asks ``isinstance``: a real moment must still pass."""

        def __instancecheck__(cls, value) -> bool:
            return isinstance(value, datetime)

    class _Clock(datetime, metaclass=_IsDatetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2027, 2, 2, 9, tzinfo=UTC)

    monkeypatch.setattr(charges, "datetime", _Clock)
    # 23:30 UTC on 31 January is 00:30 on 1 February for the company
    late = datetime(2027, 1, 31, 23, 30, tzinfo=UTC)
    assert not charges.month_over(None, TENANT, _order(late))
    assert charges.month_over(None, TENANT, _order(_at(31)))


# ------------------------------------------------------------- C1, D-1883


def _paid_waiting(
    monkeypatch: pytest.MonkeyPatch, key: RatedChargeKeyV1, source: Any
) -> None:
    """Money held for the charge since 31 January, its invoice still waiting.
    ``charge_state`` and the reading of the period are the real ones."""
    held = SimpleNamespace(
        charge_ref=funded_charge.charge_ref_for(key),
        billing_account_id=uuid.uuid4(),
        paid_from=_at(31),
        state=funded_charge.FundedChargeState.PENDING.value,
        reason_code=None,
    )
    ports = SimpleNamespace(charges=charging._Rated())
    monkeypatch.setattr(
        charging, "_find", stand_in(charging._find, lambda *a, **k: held)
    )
    monkeypatch.setattr(
        charging, "_billed", stand_in(charging._billed, lambda *a: None)
    )
    monkeypatch.setattr(charging, "charge_ports", lambda: ports)
    monkeypatch.setattr(charging, "active_contributions", lambda *a: [source])
    monkeypatch.setattr(
        funded_charge,
        "_read_policy",
        stand_in(funded_charge._read_policy, lambda *a: None),
    )
    monkeypatch.setattr(
        funded_charge, "_zone", stand_in(funded_charge._zone, lambda *a: UTC)
    )
    monkeypatch.setattr(
        funded_charge,
        "_terms",
        stand_in(
            funded_charge._terms,
            lambda *a: SimpleNamespace(period=SimpleNamespace(value="monthly")),
        ),
    )


def test_paid_data_read_after_its_month_says_paid(monkeypatch) -> None:
    order = _order(_at(31))
    order.currency, order.bytes = "NGN", 1_000_000_000
    key = charges.bought_key(order.id)
    payer = SimpleNamespace(
        since=None,
        billing_account_id=uuid.uuid4(),
        price_includes_tax=True,
        tax_category="standard",
    )
    monkeypatch.setattr(
        charges, "payer_port", lambda: SimpleNamespace(payer=lambda *a: payer)
    )
    monkeypatch.setattr(
        charges, "month_over", stand_in(charges.month_over, lambda *a: True)
    )
    monkeypatch.setattr(
        charges, "_month", stand_in(charges._month, lambda *a: (_at(1), _at(1, 2)))
    )
    _paid_waiting(monkeypatch, key, charges.BOUGHT_SOURCE)
    db = SimpleNamespace(scalar=lambda *a: order)

    found = charging.charge_state(db, TENANT, key)

    assert found is not None and found.state == "paid"
    assert found.starts_at == _at(31) and found.ends_at is not None
    assert not charges._never_usable(db, TENANT, order)


def test_a_paid_closed_difference_is_read_as_it_was(monkeypatch) -> None:
    change = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        contract_id=uuid.uuid4(),
        state="applied",
        closed=True,
        asked_again=[],
        asked_spans=None,
    )
    key = RatedChargeKeyV1(rows.SOURCE_SYSTEM, rows.SOURCE_KIND, str(change.id), "0")
    difference = charging.ChargeV1(
        key=key,
        billing_account_id=uuid.uuid4(),
        kind="recurring",
        description="Difference",
        price=Money.of(Decimal(300), currency("NGN")),
        price_includes_tax=True,
        tax_category="standard",
        due_at=_at(20),
        starts_at=_at(1),
        ends_at=_at(1, 2),
        service_ref=None,
        contract_line_ref="line",
        contract_version="1",
        price_version_id="1",
    )
    monkeypatch.setattr(
        subscription_charges,
        "change_charge",
        stand_in(subscription_charges.change_charge, lambda *a: difference),
    )
    monkeypatch.setattr(
        subscription_charges,
        "elsewhere",
        stand_in(subscription_charges.elsewhere, lambda *a: False),
    )
    monkeypatch.setattr(
        subscription_charges,
        "_used_only",
        stand_in(subscription_charges._used_only, lambda *a: a[4]),
    )
    monkeypatch.setattr(subscription_charges, "charge_state", charging.charge_state)
    source = charging.ChargeSource(
        source_kind=rows.SOURCE_KIND, read=subscription_charges.read_charge
    )
    _paid_waiting(monkeypatch, key, source)
    sold = SimpleNamespace(once_stop=False, status="active")
    db = SimpleNamespace(
        get=lambda model, *a: change if "PlanChange" in model.__name__ else sold
    )

    assert subscription_charges.read_charge(db, TENANT, key) == difference
    found = charging.charge_state(db, TENANT, key)
    assert found is not None and found.state == "paid"


# --------------------------------------------------------------------- C3


def _key_of(version: str) -> RatedChargeKeyV1:
    return RatedChargeKeyV1(
        rows.SOURCE_SYSTEM, rows.SOURCE_KIND, str(uuid.uuid4()), version
    )


def test_a_dearer_plan_taken_after_the_day_is_asked(monkeypatch) -> None:
    """The period began on the 1st, the change was on the 20th."""
    change = SimpleNamespace(tenant_id=TENANT, changed_at=_at(20))
    begun = subscription_charges.charge_begun
    done = _kept(
        monkeypatch,
        _at(20),
        starts=_at(1),
        key=_key_of("0"),
        declared=lambda d, t, k: begun(SimpleNamespace(get=lambda *a: change), t, k),
    )[1]
    assert "asked" in done


@pytest.mark.parametrize("carried", [True, False])
def test_a_line_loaded_at_moving_in_is_asked(monkeypatch, carried) -> None:
    """Loaded: asked though its period began before the day. An ordinary period
    from before the day is left to a person."""
    monkeypatch.setattr(
        subscription_charges,
        "charging_from",
        stand_in(subscription_charges.charging_from, lambda *a: FIRST_DAY),
    )
    monkeypatch.setattr(
        subscription_charges, "company_midnight", lambda d, t, day: _at(day.day)
    )
    monkeypatch.setattr(
        subscription_charges,
        "_asked",
        stand_in(subscription_charges._asked, lambda *a: []),
    )
    monkeypatch.setattr(
        subscription_charges,
        "carried_now",
        stand_in(subscription_charges.carried_now, lambda *a: carried),
    )
    done = _kept(
        monkeypatch,
        _at(1),
        starts=_at(1),
        key=_key_of("1"),
        declared=subscription_charges.charge_begun,
    )[1]
    assert ("asked" in done) is carried
