"""Nothing is asked before the switch's own day, and switched off means off:
each transaction that began a charge by itself asks once more, under a lock.

Not run: testing is off."""

from __future__ import annotations

import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import sqlalchemy as sa
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch
from dotmac_money_flows import jobs as money_jobs
from dotmac_service_changes import charged
from dotmac_subscriptions import jobs, money, plan_change
from dotmac_usage_rating import jobs as usage_jobs
from sqlalchemy.orm import Session

from tests.past_the_orm import write_past_the_orm

TENANT = uuid.uuid4()
TODAY = date(2026, 12, 27)
NOW = datetime(2026, 12, 27, 9, tzinfo=UTC)


@pytest.mark.parametrize(
    ("from_day", "since"),
    [
        (None, None),
        (TODAY + timedelta(days=5), None),  # switched on for 1 January
        (TODAY, TODAY),
        (TODAY - timedelta(days=1), TODAY - timedelta(days=1)),
    ],
)
def test_the_day_counts_only_once_it_has_come(monkeypatch, from_day, since) -> None:
    monkeypatch.setattr(
        money, "charging_from", stand_in(money.charging_from, lambda *a: from_day)
    )
    monkeypatch.setattr(money, "company_day", lambda *a: TODAY)
    assert money.charging_since(None, TENANT, None) == since


BEGAN = (uuid.uuid4(), TODAY)


@pytest.mark.parametrize(
    ("from_day", "row", "refused"),
    [
        (None, BEGAN, True),
        (TODAY, None, True),
        (TODAY, BEGAN, False),
        (TODAY, (uuid.uuid4(), TODAY), True),  # another switch, the same day
    ],
)
def test_asked_again_under_a_shared_lock(monkeypatch, from_day, row, refused) -> None:
    said: list = []
    found = None if row is None else SimpleNamespace(id=row[0], from_day=row[1])

    def execute(query):
        said.append(query)
        return SimpleNamespace(first=lambda: found)

    db = SimpleNamespace(execute=execute)
    monkeypatch.setattr(
        charging_switch,
        "charging_from",
        stand_in(charging_switch.charging_from, lambda *a: from_day),
    )
    if refused:
        with pytest.raises(charging_switch.SwitchedOff):
            charging_switch.still_charging(db, TENANT, BEGAN)
    else:
        charging_switch.still_charging(db, TENANT, BEGAN)
    assert all(query._for_update_arg.read for query in said)


class _Off(Exception):
    pass


def test_switched_off_midway_saves_nothing_more_and_stops(monkeypatch) -> None:
    """Three accounts at 100.00 and 7.5% (107.50 each); switched off while the
    second is saved: the first stands, the second isn't saved, the third isn't
    looked at."""
    accounts = [uuid.uuid4() for _ in range(3)]
    ends: list[str] = []
    charged: list[uuid.UUID] = []

    @contextmanager
    def transaction():
        try:
            yield None
        except BaseException:
            ends.append("rolled back")
            raise
        ends.append("saved")

    def still(*a) -> None:
        if len(charged) == 2:
            raise _Off

    def charge(ctx, account, *a):
        charged.append(account)
        return SimpleNamespace(asked=[account], waiting=[], too_old=[], unpriced=[])

    for name in ("cancelled_lines", "lines_left", "contracts_waiting"):
        monkeypatch.setattr(jobs, name, lambda *a: [])
    monkeypatch.setattr(
        jobs,
        "due_to_start_elsewhere",
        stand_in(jobs.due_to_start_elsewhere, lambda *a: []),
    )
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        jobs, "charging_since", stand_in(jobs.charging_since, lambda *a: TODAY)
    )
    monkeypatch.setattr(jobs, "begun_with", stand_in(jobs.begun_with, lambda *a: BEGAN))
    monkeypatch.setattr(
        jobs, "company_midnight", stand_in(jobs.company_midnight, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs, "changes_to_book", stand_in(jobs.changes_to_book, lambda *a: [])
    )
    monkeypatch.setattr(jobs, "_settle", stand_in(jobs._settle, lambda *a: ([], [])))
    monkeypatch.setattr(
        jobs, "upgrades_applied", stand_in(jobs.upgrades_applied, lambda *a: [])
    )
    monkeypatch.setattr(jobs, "live_ids", stand_in(jobs.live_ids, lambda *a: []))
    monkeypatch.setattr(
        jobs,
        "mark_without_account",
        stand_in(jobs.mark_without_account, lambda *a: None),
    )
    monkeypatch.setattr(
        jobs,
        "accounts_to_charge",
        stand_in(jobs.accounts_to_charge, lambda *a: accounts),
    )
    monkeypatch.setattr(
        jobs, "_job_context", stand_in(jobs._job_context, lambda *a: None)
    )
    monkeypatch.setattr(jobs, "charge_account", charge)
    monkeypatch.setattr(jobs, "still_charging", still)
    monkeypatch.setattr(jobs, "switched_off", lambda: (_Off,))
    sessions = SimpleNamespace(transaction=transaction)
    outcome = jobs.charge_run(sessions, None, SimpleNamespace(tenant_id=TENANT))
    assert outcome.detail == "charging_off"
    assert outcome.counters["asked"] == 1
    assert charged == accounts[:2]
    assert ends[-2:] == ["saved", "rolled back"]


def test_the_run_ends_early_before_the_switch_day(monkeypatch) -> None:
    """Switched on for 1 January, run on 27 December: a loaded line due today
    (107.50) is not asked."""
    for name in ("cancelled_lines", "lines_left", "contracts_waiting"):
        monkeypatch.setattr(jobs, name, lambda *a: [])
    monkeypatch.setattr(
        jobs,
        "due_to_start_elsewhere",
        stand_in(jobs.due_to_start_elsewhere, lambda *a: []),
    )
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        money,
        "charging_from",
        stand_in(money.charging_from, lambda *a: date(2027, 1, 1)),
    )
    monkeypatch.setattr(money, "company_day", lambda *a: TODAY)
    monkeypatch.setattr(jobs, "begun_with", stand_in(jobs.begun_with, lambda *a: None))
    monkeypatch.setattr(
        jobs, "mark_charging_off", stand_in(jobs.mark_charging_off, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs,
        "accounts_to_charge",
        stand_in(
            jobs.accounts_to_charge, lambda *a: pytest.fail("asked before the day")
        ),
    )

    @contextmanager
    def transaction():
        yield None

    sessions = SimpleNamespace(transaction=transaction)
    outcome = jobs.charge_run(sessions, None, SimpleNamespace(tenant_id=TENANT))
    assert outcome.detail == "charging_off"


# -- switched off and on again while a run is going ---------------------------
# A real switch table, and the real ``begun_with`` and ``still_charging``.

_SWITCHES = sa.table(
    "charging_switches",
    sa.column("id", sa.Uuid()),
    sa.column("tenant_id", sa.Uuid()),
    sa.column("status", sa.String()),
    sa.column("from_day", sa.Date()),
    sa.column("database_mark", sa.String()),
    schema="mod_mflows",
)


def _pressed(db: Session, from_day: date) -> None:
    write_past_the_orm(
        db,
        _SWITCHES.insert().values(
            id=uuid.uuid4(),
            tenant_id=TENANT,
            status="on",
            from_day=from_day,
            database_mark="here",
        ),
    )


def _on_a_real_table(monkeypatch) -> Session:
    db = Session(sa.create_engine("sqlite://"))
    db.execute(sa.text("ATTACH DATABASE ':memory:' AS mod_mflows"))
    db.execute(
        sa.text(
            "CREATE TABLE mod_mflows.charging_switches (id CHAR(32), "
            "tenant_id CHAR(32), status TEXT, from_day DATE, database_mark TEXT)"
        )
    )
    _pressed(db, TODAY - timedelta(days=30))
    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases
    monkeypatch.setattr(charging_switch, "outside_paused", lambda db: False)
    monkeypatch.setattr(
        charging_switch,
        "reaches_real_people",
        stand_in(charging_switch.reaches_real_people, lambda *a: None),
    )
    monkeypatch.setattr(charging_switch, "_here", lambda db: "here")
    port = SimpleNamespace(
        begun_with=charging_switch.begun_with,
        charging_from=charging_switch.charging_from,
        still_charging=charging_switch.still_charging,
        may_charge=charging_switch.may_charge,
        SwitchedOff=charging_switch.SwitchedOff,
    )
    monkeypatch.setattr(money, "_giver", lambda: port)
    monkeypatch.setattr(money, "company_day", lambda *a: TODAY)
    return db


def _press_meanwhile(db: Session, press: str) -> None:
    if press == "nothing":
        return
    write_past_the_orm(db, _SWITCHES.update().values(status="off"))
    if press == "on_later":
        _pressed(db, TODAY)
    if press == "on_same_day":
        _pressed(db, TODAY - timedelta(days=30))


PRESSES = ["nothing", "off", "on_later", "on_same_day"]


@pytest.mark.parametrize("press", PRESSES)
def test_a_run_charges_for_the_switch_it_began_with_only(monkeypatch, press) -> None:
    """Three accounts; the press comes while the second is charged. Also on
    again with a later or the same first day: nothing more is saved."""
    db = _on_a_real_table(monkeypatch)
    accounts = [uuid.uuid4() for _ in range(3)]
    charged: list = []
    ends: list[str] = []

    @contextmanager
    def transaction():
        try:
            yield db
        except BaseException:
            ends.append("rolled back")
            raise
        ends.append("saved")

    def charge(ctx, account, *a):
        charged.append(account)
        if len(charged) == 2:
            _press_meanwhile(db, press)
        return SimpleNamespace(asked=[account], waiting=[], too_old=[], unpriced=[])

    for name in ("cancelled_lines", "lines_left", "contracts_waiting"):
        monkeypatch.setattr(jobs, name, lambda *a: [])
    monkeypatch.setattr(
        jobs,
        "due_to_start_elsewhere",
        stand_in(jobs.due_to_start_elsewhere, lambda *a: []),
    )
    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        jobs, "company_midnight", stand_in(jobs.company_midnight, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs, "changes_to_book", stand_in(jobs.changes_to_book, lambda *a: [])
    )
    monkeypatch.setattr(jobs, "_settle", stand_in(jobs._settle, lambda *a: ([], [])))
    monkeypatch.setattr(
        jobs, "upgrades_applied", stand_in(jobs.upgrades_applied, lambda *a: [])
    )
    monkeypatch.setattr(jobs, "live_ids", stand_in(jobs.live_ids, lambda *a: []))
    monkeypatch.setattr(
        jobs,
        "mark_without_account",
        stand_in(jobs.mark_without_account, lambda *a: None),
    )
    monkeypatch.setattr(
        jobs,
        "accounts_to_charge",
        stand_in(jobs.accounts_to_charge, lambda *a: accounts),
    )
    monkeypatch.setattr(
        jobs, "_job_context", stand_in(jobs._job_context, lambda *a: None)
    )
    monkeypatch.setattr(jobs, "charge_account", charge)
    sessions = SimpleNamespace(transaction=transaction)
    outcome = jobs.charge_run(sessions, None, SimpleNamespace(tenant_id=TENANT))
    if press == "nothing":
        assert outcome.counters["asked"] == 3 and "rolled back" not in ends
    else:
        assert outcome.detail == "charging_off"
        assert outcome.counters["asked"] == 1
        assert charged == accounts[:2] and ends[-1] == "rolled back"


@pytest.mark.parametrize("press", PRESSES)
def test_one_account_charged_at_once_too(monkeypatch, press) -> None:
    db = _on_a_real_table(monkeypatch)
    ends: list[str] = []

    @contextmanager
    def nested():
        try:
            yield
        except BaseException:
            ends.append("rolled back")
            raise
        ends.append("saved")

    monkeypatch.setattr(jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        jobs, "upgrades_applied", stand_in(jobs.upgrades_applied, lambda *a: [])
    )
    monkeypatch.setattr(
        jobs, "_job_context", stand_in(jobs._job_context, lambda *a: None)
    )
    monkeypatch.setattr(
        jobs,
        "charge_account",
        stand_in(jobs.charge_account, lambda *a: _press_meanwhile(db, press)),
    )
    handle = SimpleNamespace(execute=db.execute, begin_nested=nested)
    args = jobs.ChargeAccountArgs(billing_account_id=uuid.uuid4())
    jobs.charge_one_account(handle, args, SimpleNamespace(tenant_id=TENANT))
    assert ends == ["saved" if press == "nothing" else "rolled back"]


# the other runs that charge by themselves


def _transactions(handle, ends: list[str]):
    @contextmanager
    def transaction():
        try:
            yield handle
        except BaseException:
            ends.append("rolled back")
            raise
        ends.append("saved")

    return SimpleNamespace(transaction=transaction)


@pytest.mark.parametrize("press", PRESSES)
def test_the_waiting_charges_run_too(monkeypatch, press) -> None:
    """Used days from before the new first day, and one charge tried again: the
    press comes during the first of them, and neither is saved."""
    db = _on_a_real_table(monkeypatch)
    ends: list[str] = []
    change = SimpleNamespace(
        change_id=uuid.uuid4(), period_starts_at=TODAY - timedelta(days=10)
    )
    handle = SimpleNamespace(execute=db.execute, scalars=lambda *a: [])
    monkeypatch.setattr(money_jobs, "running_job", lambda: "job")
    monkeypatch.setattr(money_jobs, "job_time", lambda c: NOW)
    monkeypatch.setattr(money_jobs, "company_day", lambda *a: TODAY)
    monkeypatch.setattr(
        money_jobs,
        "reaches_real_people",
        stand_in(money_jobs.reaches_real_people, lambda *a: None),
    )
    monkeypatch.setattr(
        money_jobs,
        "get_paid_time_changes",
        stand_in(money_jobs.get_paid_time_changes, lambda *a, **k: [change]),
    )
    monkeypatch.setattr(
        money_jobs, "charge_state", stand_in(money_jobs.charge_state, lambda *a: None)
    )
    monkeypatch.setattr(
        money_jobs, "drop_settled", stand_in(money_jobs.drop_settled, lambda *a: None)
    )
    monkeypatch.setattr(money_jobs, "charge_ports", lambda: None)
    monkeypatch.setattr(
        money_jobs.waiting,
        "waiting_ids",
        stand_in(money_jobs.waiting.waiting_ids, lambda *a: [uuid.uuid4()]),
    )
    monkeypatch.setattr(
        money_jobs.waiting,
        "retry",
        stand_in(money_jobs.waiting.retry, lambda *a, **k: _press_meanwhile(db, press)),
    )
    monkeypatch.setattr(
        money_jobs, "ask_used_days", stand_in(money_jobs.ask_used_days, lambda *a: None)
    )
    outcome = money_jobs.waiting_charges(
        _transactions(handle, ends), None, SimpleNamespace(tenant_id=TENANT)
    )
    assert outcome.counters["used_days"] == (1 if press == "nothing" else 0)
    assert ("rolled back" in ends) is (press != "nothing")


@pytest.mark.parametrize("press", PRESSES)
def test_months_of_use_too(monkeypatch, press) -> None:
    db = _on_a_real_table(monkeypatch)
    ends: list[str] = []

    def ask(*a) -> int:
        _press_meanwhile(db, press)
        return 1

    use = SimpleNamespace(services=lambda *a: [uuid.uuid4()], accepted=lambda *a: [])
    zone = SimpleNamespace(timezone=ZoneInfo("UTC"))
    monkeypatch.setattr(usage_jobs, "running_job", lambda: "job")
    monkeypatch.setattr(usage_jobs, "use_port", lambda: use)
    monkeypatch.setattr(usage_jobs, "settings_display", lambda *a: zone)
    monkeypatch.setattr(
        usage_jobs,
        "_value",
        lambda db, t, spec: 0 if spec is usage_jobs.GRACE_DAYS else "",
    )
    monkeypatch.setattr(
        usage_jobs, "final", stand_in(usage_jobs.final, lambda *a: set())
    )
    monkeypatch.setattr(
        usage_jobs, "late_from", stand_in(usage_jobs.late_from, lambda *a: date.min)
    )
    monkeypatch.setattr(
        usage_jobs,
        "close_period",
        stand_in(
            usage_jobs.close_period, lambda *a, **k: SimpleNamespace(status="rated")
        ),
    )
    monkeypatch.setattr(usage_jobs, "ask_month", ask)
    handle = SimpleNamespace(execute=db.execute)
    outcome = usage_jobs.rate_periods(
        _transactions(handle, ends), None, SimpleNamespace(tenant_id=TENANT)
    )
    assert outcome.counters["asked"] == (1 if press == "nothing" else 0)
    assert ends[-1] == ("saved" if press == "nothing" else "rolled back")


@pytest.mark.parametrize("press", PRESSES)
def test_bought_data_too(monkeypatch, press) -> None:
    db = _on_a_real_table(monkeypatch)
    ends: list[str] = []
    order = SimpleNamespace(
        id=uuid.uuid4(),
        state=usage_jobs.TopUpState.ordered,
        ordered_at=NOW,
        service_id=uuid.uuid4(),
    )
    listed = iter([[order.id], []])
    handle = SimpleNamespace(
        execute=db.execute,
        scalars=lambda *a: next(listed),
        get=lambda *a, **k: order,
    )
    zone = SimpleNamespace(timezone=ZoneInfo("UTC"))
    payer = SimpleNamespace(prepaid=True)
    monkeypatch.setattr(usage_jobs, "running_job", lambda: "job")
    monkeypatch.setattr(
        usage_jobs, "_from_plans", stand_in(usage_jobs._from_plans, lambda *a: None)
    )
    monkeypatch.setattr(usage_jobs, "settings_display", lambda *a: zone)
    monkeypatch.setattr(
        usage_jobs, "_value", stand_in(usage_jobs._value, lambda *a: True)
    )
    monkeypatch.setattr(
        usage_jobs,
        "payer_port",
        lambda: SimpleNamespace(payer=lambda *a: payer),
    )
    monkeypatch.setattr(usage_jobs, "bought_key", lambda i: i)
    monkeypatch.setattr(
        usage_jobs, "charge_state", stand_in(usage_jobs.charge_state, lambda *a: None)
    )
    monkeypatch.setattr(
        usage_jobs, "month_over", stand_in(usage_jobs.month_over, lambda *a: False)
    )
    monkeypatch.setattr(
        usage_jobs,
        "bought_charge",
        stand_in(usage_jobs.bought_charge, lambda *a: object()),
    )
    monkeypatch.setattr(
        usage_jobs,
        "ask_for_charges",
        stand_in(usage_jobs.ask_for_charges, lambda *a: _press_meanwhile(db, press)),
    )
    usage_jobs.settle_orders(
        _transactions(handle, ends), None, SimpleNamespace(tenant_id=TENANT)
    )
    assert ends[-1] == ("saved" if press == "nothing" else "rolled back")


@pytest.mark.parametrize("press", PRESSES)
def test_a_paid_change_of_plan_too(monkeypatch, press) -> None:
    db = _on_a_real_table(monkeypatch)
    contract = SimpleNamespace(status="active", billing_account_id=None)
    change = SimpleNamespace(
        id=uuid.uuid4(), state="waiting", lapses_at=None, changed_at=NOW, booked=False
    )
    held = iter([contract, change])
    handle = SimpleNamespace(
        execute=db.execute, scalar=lambda *a: next(held), flush=lambda: None
    )
    monkeypatch.setattr(plan_change, "company_day", lambda *a: TODAY)
    monkeypatch.setattr(
        plan_change, "charge_state", stand_in(plan_change.charge_state, lambda *a: None)
    )
    monkeypatch.setattr(
        plan_change,
        "book_upgrade",
        stand_in(plan_change.book_upgrade, lambda *a: _press_meanwhile(db, press)),
    )
    ctx = SimpleNamespace(db=handle, tenant_id=TENANT, actor_id="job", now=NOW)
    if press == "nothing":
        assert plan_change.settle_upgrade(ctx, change.id) == "waiting"
    else:
        with pytest.raises(charging_switch.SwitchedOff):
            plan_change.settle_upgrade(ctx, change.id)


@pytest.mark.parametrize("press", PRESSES)
def test_the_moving_fee_too(monkeypatch, press) -> None:
    db = _on_a_real_table(monkeypatch)
    row = SimpleNamespace(id=uuid.uuid4(), tenant_id=TENANT, stands=None)
    charge = SimpleNamespace(due_at=NOW)
    handle = SimpleNamespace(execute=db.execute)
    monkeypatch.setattr(
        charged, "fee_charge", stand_in(charged.fee_charge, lambda *a: charge)
    )
    monkeypatch.setattr(charged, "company_day", lambda *a: TODAY)
    monkeypatch.setattr(
        charged,
        "ask_for_charges",
        stand_in(charged.ask_for_charges, lambda *a: _press_meanwhile(db, press)),
    )
    if press == "nothing":
        charged._ask(handle, row, actor_ref="job", now=NOW)
    else:
        with pytest.raises(charging_switch.SwitchedOff):
            charged._ask(handle, row, actor_ref="job", now=NOW)
