"""The cases of the money reading of 26 December, rows 8 to 16, and of a
never-stopped service that ends. Every expectation is the paper's, worked out by
hand: 30 days of April, 10,000 a period before VAT.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging
from dotmac_services import running
from dotmac_services.contracts import CauseKind, SubscriptionFacts
from dotmac_subscriptions import charges, jobs, kept_on, plan_change
from dotmac_subscriptions.cadence import (
    BillingCadence,
    CadenceAlignment,
    CollectionTiming,
    EndOfMonthRule,
    IntervalUnit,
    ProrationPolicy,
    RateBasis,
)
from dotmac_subscriptions.pages import SUBSCRIPTION
from dotmac_subscriptions.service import FIXED_RATING_POLICY_VERSION
from dotmac_subscriptions.statuses import NotCharged

from tests.subscription_charges import patch_charges

TENANT = uuid.uuid4()


def _at(month: int, day: int = 1) -> datetime:
    return datetime(2026, month, day, tzinfo=UTC)


def _cadence(timing: CollectionTiming, months: int = 1) -> BillingCadence:
    return BillingCadence(
        rate_basis=RateBasis.fixed_per_service_period,
        rate_unit=IntervalUnit.month,
        rate_quantity=Decimal(1),
        service_interval_unit=IntervalUnit.month,
        service_interval_count=months,
        invoice_interval_unit=IntervalUnit.month,
        invoice_interval_count=months,
        collection_timing=timing,
        alignment=CadenceAlignment.contract_anniversary,
        timezone_name="UTC",
        end_of_month_rule=EndOfMonthRule.clamp_to_month_end,
        proration_policy=ProrationPolicy.actual_calendar_days,
    )


def _line() -> SimpleNamespace:
    return SimpleNamespace(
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


# -- a never-stopped service that ends with its period unpaid -----------------


def _ended(monkeypatch, ended_on: date, *, ran: bool = True, again: int = 0):
    """What is still asked of April, unpaid, of a service that ended."""
    line = _line()
    version = SimpleNamespace(
        id=uuid.uuid4(),
        version=1,
        starts_at=_at(4),
        rating_policy_version=FIXED_RATING_POLICY_VERSION,
    )
    contract = SimpleNamespace(
        id=uuid.uuid4(),
        tenant_id=TENANT,
        billing_account_id=uuid.uuid4(),
        status="cancelled",
        causes=None,
        ended_on=ended_on,
        count_rule=None if ran else "works",
        setup_price=None,
        setup_due=None,
        held_for_payment=False,
        started_on=date(2026, 4, 1) if ran else None,
        counts_from=None,
    )
    asked = SimpleNamespace(
        contract_id=contract.id,
        contract_version_id=version.id,
        contract_line_key=line.contract_line_key,
        number=1,
        again=again,
        void_again=True,
        period_index=None,
        discounted=False,
        starts_at=_at(4),
        ends_at=_at(5),
        due_at=_at(4),
    )
    patch_charges(monkeypatch, "_versions", lambda *a: [version])
    patch_charges(monkeypatch, "_line", lambda *a: line)
    patch_charges(
        monkeypatch, "_cadence_from", lambda _v: _cadence(CollectionTiming.advance)
    )
    patch_charges(
        monkeypatch, "company_midnight", lambda db, t, day: _at(day.month, day.day)
    )
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(one_or_none=lambda: asked),
        get=lambda *a: contract,
    )
    key = charges._key(line.contract_line_key, 1, again)
    return charges.read_charge(db, TENANT, key)


def test_the_waiting_charge_is_cut_to_the_days_used_and_stays_asked(
    monkeypatch,
) -> None:
    # ended on the 11th: ten days used, the 11th is not one of them
    charge = _ended(monkeypatch, date(2026, 4, 11))
    assert charge.price.amount == Decimal("3333.33")
    assert (charge.starts_at, charge.ends_at) == (_at(4), _at(4, 11))
    assert charge.period_fixed
    assert charge.service_ref is None  # nothing is stopped for it


def test_ended_after_the_period_it_is_owed_whole(monkeypatch) -> None:
    charge = _ended(monkeypatch, date(2026, 5, 9))
    assert charge.price.amount == Decimal("10000.00")
    assert charge.ends_at == _at(5)


@pytest.mark.parametrize(
    ("ended_on", "ran"),
    [(date(2026, 4, 1), True), (date(2026, 4, 11), False)],
    ids=["no day used", "never ran"],
)
def test_nothing_is_asked_where_nothing_was_used(monkeypatch, ended_on, ran) -> None:
    assert _ended(monkeypatch, ended_on, ran=ran) is None


# -- 8: a paid upgrade is settled before the renewal is asked ------------------


def test_the_charge_run_settles_upgrades_before_it_charges(monkeypatch) -> None:
    order: list[str] = []
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        jobs, "cancelled_lines", stand_in(jobs.cancelled_lines, lambda *a: [])
    )
    monkeypatch.setattr(jobs, "lines_left", stand_in(jobs.lines_left, lambda *a: []))
    monkeypatch.setattr(
        jobs, "contracts_waiting", stand_in(jobs.contracts_waiting, lambda *a: [])
    )
    monkeypatch.setattr(
        jobs,
        "due_to_start_elsewhere",
        stand_in(jobs.due_to_start_elsewhere, lambda *a: []),
    )
    monkeypatch.setattr(
        jobs,
        "charging_since",
        stand_in(jobs.charging_since, lambda *a: date(2026, 1, 1)),
    )
    monkeypatch.setattr(jobs, "begun_with", stand_in(jobs.begun_with, lambda *a: None))
    monkeypatch.setattr(
        jobs, "still_charging", stand_in(jobs.still_charging, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs, "company_midnight", stand_in(jobs.company_midnight, lambda *a: _at(1))
    )
    monkeypatch.setattr(
        jobs, "changes_to_book", stand_in(jobs.changes_to_book, lambda *a: [])
    )
    monkeypatch.setattr(
        jobs,
        "mark_without_account",
        stand_in(jobs.mark_without_account, lambda *a: None),
    )
    monkeypatch.setattr(
        jobs,
        "accounts_to_charge",
        stand_in(jobs.accounts_to_charge, lambda *a: [uuid.uuid4()]),
    )
    monkeypatch.setattr(
        jobs, "_job_context", stand_in(jobs._job_context, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs,
        "_settle",
        stand_in(jobs._settle, lambda *a: (order.append("settle"), ([], []))[1]),
    )

    def charge(*a):
        order.append("charge")
        return SimpleNamespace(asked=[], waiting=[], too_old=[], unpriced=[])

    monkeypatch.setattr(jobs, "charge_account", charge)
    sessions = SimpleNamespace(transaction=lambda: nullcontext(None))
    jobs.charge_run(sessions, None, SimpleNamespace(tenant_id=TENANT))
    assert order == ["settle", "charge"]


# -- 9: the lapse day first, and a person may take an upgrade back ------------


def _upgrade(lapses_at: datetime) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(), state="waiting", lapses_at=lapses_at, booked=False
    )


def test_an_upgrade_that_cannot_be_asked_still_lapses(monkeypatch) -> None:
    contract = SimpleNamespace(status="active", billing_account_id=None)
    change = _upgrade(_at(4, 10))
    held = iter([contract, change])
    db = SimpleNamespace(scalar=lambda *a: next(held), flush=lambda: None)
    monkeypatch.setattr(
        plan_change,
        "book_upgrade",
        stand_in(
            plan_change.book_upgrade, lambda *a: pytest.fail("asked after the day")
        ),
    )
    monkeypatch.setattr(
        plan_change, "charge_state", stand_in(plan_change.charge_state, lambda *a: None)
    )
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id="job", now=_at(4, 11))
    assert plan_change.settle_upgrade(ctx, change.id) == "lapsed"


@pytest.mark.parametrize(("changed", "applied"), [(_at(3, 5), True), (_at(1), False)])
def test_a_payment_long_after_an_upgrade_stopped_does_not_apply_it(
    monkeypatch, changed, applied
) -> None:
    contract = SimpleNamespace(status="active", billing_account_id=None)
    change = _upgrade(_at(2))
    change.state, change.changed_at = "lapsed", changed
    held = iter([contract, change])
    db = SimpleNamespace(scalar=lambda *a: next(held), flush=lambda: None)
    done = []
    monkeypatch.setattr(plan_change, "resolve_value", lambda *a, **k: 9)
    monkeypatch.setattr(
        plan_change,
        "charge_state",
        stand_in(plan_change.charge_state, lambda *a: SimpleNamespace(state="paid")),
    )
    monkeypatch.setattr(
        plan_change,
        "_apply",
        stand_in(plan_change._apply, lambda *a: done.append(True)),
    )
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id="job", now=_at(3, 11))
    plan_change.settle_upgrade(ctx, change.id)
    assert bool(done) is applied


@pytest.mark.parametrize("paid", [False, True])
def test_a_waiting_upgrade_is_taken_back_unless_it_is_paid(monkeypatch, paid) -> None:
    change = _upgrade(_at(5))
    held = iter([uuid.uuid4(), change])
    db = SimpleNamespace(scalar=lambda *a: next(held), flush=lambda: None)
    state = SimpleNamespace(state="paid" if paid else "waiting")
    # the account is held while paid or not is decided
    monkeypatch.setattr(
        plan_change, "lock_account", stand_in(plan_change.lock_account, lambda *a: None)
    )
    monkeypatch.setattr(
        plan_change,
        "charge_state",
        stand_in(plan_change.charge_state, lambda *a: state),
    )
    monkeypatch.setattr(plan_change, "write_audit_event", lambda *a, **k: None)
    take = lambda: plan_change.take_back(  # noqa: E731
        db, TENANT, uuid.uuid4(), actor="person", why="changed their mind"
    )
    if paid:
        with pytest.raises(ConflictError, match="paid"):
            take()
        assert change.state == "waiting"
    else:
        take()
        assert (change.state, change.booked) == ("lapsed", True)


def test_taking_an_upgrade_back_is_an_action_on_the_subscription() -> None:
    codes = {a.code for a in SUBSCRIPTION.kind.declared.spec.actions}
    assert "take_back_change" in codes


# -- 11: not started yet is the whole period ----------------------------------


def test_a_waiting_upgrades_days_move_with_the_installation(monkeypatch) -> None:
    # paid on the 1st, changed while waiting, started on the 11th
    row = SimpleNamespace(period_index=None, moved_days=0)
    change = SimpleNamespace(days_moved=0)
    contract = SimpleNamespace(
        tenant_id=TENANT,
        id=uuid.uuid4(),
        started_on=None,
        count_rule="works",
        counts_from=None,
    )
    patch_charges(monkeypatch, "company_midnight", lambda db, t, day: day)
    patch_charges(monkeypatch, "company_day", lambda db, t, at: at.date())
    patch_charges(monkeypatch, "_charged_lines", lambda *a: [uuid.uuid4()])
    patch_charges(monkeypatch, "_asked", lambda *a: [row])
    patch_charges(
        monkeypatch, "line_state", lambda *a: SimpleNamespace(starts_at=_at(4))
    )
    patch_charges(monkeypatch, "write_audit_event", lambda *a, **k: None)
    db = SimpleNamespace(scalars=lambda *a: [change])
    charges.begin_paid_days(db, contract, _at(4, 11))
    assert (row.moved_days, change.days_moved) == (10, 10)


# -- 12, 13, 16: what the charge run and the give-back do ----------------------


def test_what_never_ran_is_given_back_from_its_first_day(monkeypatch) -> None:
    row = SimpleNamespace(starts_at=_at(4))
    given: list[datetime] = []
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        jobs,
        "_ended_ahead",
        stand_in(
            jobs._ended_ahead, lambda *a: [(uuid.uuid4(), 1, 0, _at(4, 11), True)]
        ),
    )
    monkeypatch.setattr(
        jobs, "_job_context", stand_in(jobs._job_context, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs,
        "paid_parts",
        stand_in(jobs.paid_parts, lambda *a: [SimpleNamespace(left=Decimal(1))]),
    )
    monkeypatch.setattr(
        jobs,
        "give_back",
        stand_in(
            jobs.give_back, lambda ctx, part, left, until, *a, **k: given.append(until)
        ),
    )
    db = SimpleNamespace(scalars=lambda *a: SimpleNamespace(one=lambda: row))
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    jobs.credit_unused_days(sessions, None, SimpleNamespace(tenant_id=TENANT))
    assert given == [_at(4)]


class _Result(list):
    def all(self):
        return self


def _run(
    monkeypatch,
    *,
    prepaid: bool,
    status: str = "active",
    history: list | None = None,
    standing: str = "paid",
    paid_until: datetime | None = None,
    months: int = 1,
    differs: bool = False,
    never_ran: bool = False,
):
    """One run over one subscription with one line."""
    line, asked = _line(), []
    contract = SimpleNamespace(
        id=uuid.uuid4(),
        status=status,
        causes=None,
        count_rule="order" if never_ran else None,
        end_owed=False,
        setup_price=None,
        setup_due=None,
        held_for_payment=False,
        started_on=None if never_ran else date(2026, 1, 1),
        counts_from=None,
        not_charged=None,
        planned_step=None,
        billing_account_id=uuid.uuid4(),
    )
    version = SimpleNamespace(id=uuid.uuid4(), starts_at=_at(3))
    found = iter([_Result([contract]), _Result([line.contract_line_key])])
    db = SimpleNamespace(
        scalars=lambda *a: next(found), flush=lambda: None, add=lambda row: None
    )
    patch_charges(monkeypatch, "company_day", lambda db, t, at: at.date())
    patch_charges(monkeypatch, "_since", lambda *a: _at(1))
    patch_charges(monkeypatch, "company_midnight", lambda *a: _at(1))
    patch_charges(monkeypatch, "_pause_charged", lambda *a: False)
    patch_charges(monkeypatch, "needs_period", lambda *a: not prepaid)
    patch_charges(monkeypatch, "_setting", lambda *a: True)
    patch_charges(monkeypatch, "_versions", lambda *a: [version])
    patch_charges(monkeypatch, "_line", lambda *a: line)
    patch_charges(monkeypatch, "_asked", lambda *a: history or [])
    patch_charges(
        monkeypatch,
        "line_state",
        lambda *a: SimpleNamespace(
            state=standing,
            starts_at=_at(4),
            ends_at=paid_until or _at(4),
            credited_at=None,
            credited_by=None,
            credited_why=None,
        ),
    )
    patch_charges(monkeypatch, "_in_force", lambda *a: version)
    patch_charges(monkeypatch, "_discounted", lambda *a: False)
    patch_charges(monkeypatch, "never_stopped_for_money", lambda *a: False)
    patch_charges(
        monkeypatch,
        "_cadence_from",
        lambda _v: _cadence(CollectionTiming.advance, months),
    )
    patch_charges(monkeypatch, "prepaid_period_differs", lambda *a: differs)
    patch_charges(
        monkeypatch,
        "_next_postpaid",
        lambda *a, **k: pytest.fail("billed") if never_ran else None,
    )
    patch_charges(monkeypatch, "_asked_again", lambda *a: [])
    patch_charges(monkeypatch, "_came_back", lambda *a: [])
    patch_charges(monkeypatch, "ask_for_charges", lambda ctx, c, k: asked.extend(c))
    ctx = SimpleNamespace(db=db, tenant_id=TENANT)
    charges.charge_account(
        ctx, contract.billing_account_id, _at(4, 2), date(2026, 1, 1)
    )
    return contract, asked


def test_a_postpaid_service_that_never_ran_is_not_billed_after_it_ended(
    monkeypatch,
) -> None:
    _, asked = _run(monkeypatch, prepaid=False, status="cancelled", never_ran=True)
    assert asked == []


@pytest.mark.parametrize("lacks", [True, False])
def test_a_start_that_cannot_happen_is_not_billed(monkeypatch, lacks) -> None:
    patch_charges(monkeypatch, "_cannot_start", lambda *a: lacks)
    contract, asked = _run(monkeypatch, prepaid=False, status="waiting")
    assert bool(asked) is not lacks
    assert (contract.not_charged == NotCharged.something_missing) is lacks


@pytest.mark.parametrize(("days", "early"), [(0, False), (3, True)])
def test_the_new_period_waits_for_the_days_of_warning(monkeypatch, days, early) -> None:
    """Money went back on 1 April; the run is on 2 April, no messages composed:
    at least one day, or the setting's."""
    patch_charges(monkeypatch, "stops_apply", lambda *a: True)
    patch_charges(monkeypatch, "_setting", lambda *a: days)
    patch_charges(monkeypatch, "_BOUNCE_WARNING", [])
    contract = SimpleNamespace(billing_account_id=None)
    state = SimpleNamespace(state="taken_back", ends_at=_at(4), bounced_at=_at(4))
    assert (
        charges._before_the_stop(None, TENANT, contract, None, state, _at(4, 2), True)
        is early
    )


@pytest.mark.parametrize(("state", "stays"), [("waiting", 1), ("paid", 0)])
def test_a_person_decides_on_an_unpaid_period_at_ending(
    monkeypatch, state, stays
) -> None:
    row = SimpleNamespace(ask_again=False, void_again=True, void_kept=False)
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda: [row]), flush=lambda: None
    )
    patch_charges(monkeypatch, "line_state", lambda *a: SimpleNamespace(state=state))
    assert charges.answer_unpaid(db, TENANT, uuid.uuid4(), False) == stays
    assert row.void_again is (not stays)


@pytest.mark.parametrize(
    ("gone", "asked_before", "owed"),
    [((None,), [], "0"), (("40",), [], "40"), (("40", None), ["40"], "0")],
)
def test_only_the_money_that_went_back_is_asked_once_more(
    monkeypatch, gone, asked_before, owed
) -> None:
    """A person's credit note puts nothing in what went back."""
    states = iter(
        SimpleNamespace(
            went_back_pre_tax=None
            if part is None
            else SimpleNamespace(amount=Decimal(part))
        )
        for part in gone
    )
    patch_charges(monkeypatch, "charge_state", lambda *a: next(states))
    charge = SimpleNamespace(price_includes_tax=False, key=charges._setup_key(TENANT))
    assert charges._owed_again(None, TENANT, charge, asked_before) == Decimal(owed)


def test_a_part_that_cannot_be_known_is_found_on_any_version(monkeypatch) -> None:
    states = iter(
        SimpleNamespace(
            went_back_unclear=None
            if part is None
            else SimpleNamespace(amount=Decimal(part))
        )
        for part in (None, "40")
    )
    patch_charges(monkeypatch, "charge_state", lambda *a: next(states))
    charge = SimpleNamespace(key=charges._setup_key(TENANT))
    assert charges._unclear(None, TENANT, charge, ["10"]) == Decimal(40)


@pytest.mark.parametrize("prepaid", [True, False])
def test_a_day_billing_says_is_settled_needs_no_person(monkeypatch, prepaid) -> None:
    patch_charges(monkeypatch, "never_stopped_for_money", lambda *a: True)
    # bounced on 10 April: paid until the 1st, used days settled up to the 10th
    state = SimpleNamespace(
        state="taken_back", ends_at=_at(4), settled_until=_at(4, 10)
    )
    row = _credited(ends_at=_at(5))
    assert not charges._for_a_person(None, TENANT, uuid.uuid4(), row, state, prepaid)
    assert charges._goes_on_from(state, 0) == _at(4, 10)


def _credited(**values: object) -> SimpleNamespace:
    """April, asked in advance and then credited in full."""
    row = {"number": 1, "period_index": None, "ends_at": None, "moved_days": 0}
    row["credit_at"] = None
    return SimpleNamespace(**(row | values))


def test_after_a_credit_note_the_period_stays_given(monkeypatch) -> None:
    # credited on 2 April: paid until 1 May, so nothing is asked before it
    contract, asked = _run(
        monkeypatch,
        prepaid=True,
        history=[_credited()],
        standing="taken_back",
        paid_until=_at(5),
    )
    assert asked == []
    assert contract.not_charged is None


def test_after_money_went_back_the_period_is_asked_and_waits(monkeypatch) -> None:
    # bounced: paid until 1 April, its own start; 10,000 waits, the service off
    contract, asked = _run(
        monkeypatch, prepaid=True, history=[_credited()], standing="taken_back"
    )
    assert [(c.price.amount, c.due_at) for c in asked] == [
        (Decimal("10000.00"), _at(4))
    ]
    assert asked[0].service_ref == str(contract.id)


@pytest.mark.parametrize(("paid_until", "asks"), [(_at(4), 1), (_at(5), 0)])
def test_before_installation_money_that_went_back_is_asked_again(
    monkeypatch, paid_until, asks
) -> None:
    # sold 1 April, not installed: bounced, 10,000 again; a credit note, nothing
    _, asked = _run(
        monkeypatch,
        prepaid=True,
        status="waiting",
        never_ran=True,
        history=[_credited()],
        standing="taken_back",
        paid_until=paid_until,
    )
    assert [c.price.amount for c in asked] == [Decimal("10000.00")] * asks


@pytest.mark.parametrize(
    "state",
    [
        SimpleNamespace(state="taken_back", starts_at=_at(4), ends_at=_at(4)),
        # voided, and nobody said whether to bill it again
        SimpleNamespace(
            state="withdrawn",
            invoice_id=uuid.uuid4(),
            starts_at=_at(4),
            ends_at=_at(5),
        ),
    ],
    ids=["money went back", "voided unanswered"],
)
def test_money_that_is_not_there_does_not_start_an_installed_service(
    monkeypatch, state
) -> None:
    contract = SimpleNamespace(
        status="waiting", billing_account_id=uuid.uuid4(), count_rule="works"
    )
    patch_charges(monkeypatch, "needs_period", lambda *a: False)
    patch_charges(monkeypatch, "_charged_lines", lambda *a: [uuid.uuid4()])
    patch_charges(monkeypatch, "_asked", lambda *a: [SimpleNamespace()])
    patch_charges(monkeypatch, "line_state", lambda *a: state)
    patch_charges(
        monkeypatch, "carry_out", lambda *a, **k: pytest.fail("started unpaid")
    )
    db = SimpleNamespace(scalar=lambda *a: contract)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, now=_at(4, 2))
    assert charges.start_installed(ctx, uuid.uuid4(), None) is False


def test_an_ended_services_charge_billed_again_keeps_nothing_on(monkeypatch) -> None:
    charge = _ended(monkeypatch, date(2026, 5, 9), again=1)
    assert charge.service_ref is None


@pytest.mark.parametrize(
    ("never", "paid_until", "prepaid", "person"),
    [
        (True, _at(4), True, True),  # never stopped, not given
        (True, _at(5), True, False),  # never stopped, a credit note
        (False, _at(4), True, False),  # waits for money like any other
        (False, _at(5), False, False),  # pays after use now, given whole
        (False, _at(4), False, True),  # pays after use, cut, no day said
    ],
)
def test_who_a_credited_period_is_left_to(
    monkeypatch, never, paid_until, prepaid, person
) -> None:
    patch_charges(monkeypatch, "never_stopped_for_money", lambda *a: never)
    state = SimpleNamespace(state="taken_back", ends_at=paid_until)
    row = _credited(ends_at=_at(5))
    assert charges._for_a_person(None, TENANT, uuid.uuid4(), row, state, prepaid) is (
        person
    )


def test_billed_after_use_the_next_period_follows(monkeypatch) -> None:
    row = _credited(period_index=0, ends_at=_at(5))
    state = SimpleNamespace(state="taken_back", ends_at=_at(5))
    assert not charges._for_a_person(None, TENANT, uuid.uuid4(), row, state, False)


def test_a_quarters_price_is_never_charged_for_a_months_days(monkeypatch) -> None:
    contract, asked = _run(monkeypatch, prepaid=True, months=3, differs=True)
    assert contract.not_charged == NotCharged.period_differs
    assert asked == []


@pytest.mark.parametrize(
    ("unit", "count", "terms", "differs"),
    [
        ("month", 1, "monthly", False),
        ("month", 3, "monthly", True),
        ("year", 1, "annually", False),
        ("week", 1, "monthly", True),
    ],
)
def test_a_prepaid_accounts_period_is_compared_with_the_price(
    monkeypatch, unit, count, terms, differs
) -> None:
    monkeypatch.setattr(
        charging, "needs_period", stand_in(charging.needs_period, lambda *a: False)
    )
    monkeypatch.setattr(
        charging,
        "get_effective_account_terms",
        stand_in(
            charging.get_effective_account_terms,
            lambda *a, **k: SimpleNamespace(period=SimpleNamespace(value=terms)),
        ),
    )
    found = charging.prepaid_period_differs(
        None, TENANT, uuid.uuid4(), unit, count, _at(4)
    )
    assert found is differs


@pytest.mark.parametrize("version", [None, 3])
def test_a_service_made_after_its_charge_began_to_wait_is_off(
    monkeypatch, version
) -> None:
    raised: list[dict] = []
    monkeypatch.setattr(running, "raise_cause", lambda db, **kw: raised.append(kw))
    facts = SubscriptionFacts(
        subscription_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        status="active",
        causes=frozenset(),
        billing_account_id=uuid.uuid4(),
        specification_ref="plan",
        label="Home",
        unpaid_version=version,
    )
    db = SimpleNamespace(
        scalar=lambda *a: None, add=lambda row: None, flush=lambda: None
    )
    running.create_from_subscription(db, tenant_id=TENANT, facts=facts)
    if version is None:
        assert raised == []
    else:
        (cause,) = raised
        assert (cause["kind"], cause["source_version"]) == (CauseKind.NOT_PAID, 3)


# -- 14: a change written ahead moves with a pause -----------------------------


@pytest.mark.parametrize(
    ("starts", "written"),
    [
        # written for the next period, at the old paid end
        (_at(5), [_at(5) + timedelta(seconds=1), _at(5, 11)]),
        # made at once, inside the paid time: it stays where it is
        (_at(4, 11), []),
    ],
)
def test_terms_written_ahead_move_with_the_paid_days(
    monkeypatch, starts, written
) -> None:
    line = _line()
    old = SimpleNamespace(id=uuid.uuid4())
    current = SimpleNamespace(
        id=uuid.uuid4(),
        supersedes_id=old.id,
        starts_at=starts,
        declared_ends_at=None,
        tenant_id=TENANT,
    )
    calls: list[datetime] = []
    monkeypatch.setattr(
        plan_change, "_effective", stand_in(plan_change._effective, lambda *a: current)
    )
    monkeypatch.setattr(
        plan_change, "_lines", stand_in(plan_change._lines, lambda *a: [line])
    )
    monkeypatch.setattr(
        plan_change,
        "_write_again",
        stand_in(
            plan_change._write_again, lambda db, held, terms, at, **k: calls.append(at)
        ),
    )
    db = SimpleNamespace(get=lambda *a: old, scalars=lambda *a: [])
    contract = SimpleNamespace(id=uuid.uuid4(), tenant_id=TENANT)
    moved = {line.contract_line_key: (_at(5), _at(5, 11))}
    plan_change.move_written_ahead(db, contract, moved, now=_at(4, 20))
    assert calls == written


# -- 15: collections is asked about the services, not the account -------------


@pytest.mark.parametrize(
    ("marked", "never"),
    [([True, True], True), ([True, False], False), ([], False)],
)
def test_an_account_is_left_alone_only_when_every_service_is_marked(
    monkeypatch, marked, never
) -> None:
    ids = list(range(len(marked)))
    monkeypatch.setattr(
        kept_on, "never_stopped_for_money", lambda db, t, item: marked[item]
    )
    db = SimpleNamespace(scalars=lambda *a: _Result(ids))
    found = kept_on.NEVER_BY_ITSELF.never_by_itself(
        db, TENANT, uuid.uuid4(), uuid.uuid4()
    )
    assert found is never
