"""A switch belongs to the database it was pressed in (D-1540): restored or
copied, it charges nothing until somebody presses again.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, time
from types import SimpleNamespace

import pytest
import sqlalchemy as sa
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_money_flows import charging_switch
from dotmac_subscriptions import rows
from sqlalchemy.orm import Session

from tests.past_the_orm import write_past_the_orm

TENANT = uuid.uuid4()
DAY = date(2027, 1, 1)
HERE = "cluster:1:2"
#: As a press in production writes it.
PRESSED = f"proven:{HERE}"


@pytest.fixture(autouse=True)
def this_database(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(charging_switch, "PROVEN", True)  # the lock: its own cases
    monkeypatch.setattr(charging_switch, "database_mark", lambda db: HERE)
    monkeypatch.setattr(charging_switch, "in_production", lambda: True)
    monkeypatch.setattr(charging_switch, "outside_paused", lambda db: False)
    monkeypatch.setattr(
        charging_switch,
        "reaches_real_people",
        stand_in(charging_switch.reaches_real_people, lambda *a: None),
    )


def _on(monkeypatch: pytest.MonkeyPatch, mark: str | None) -> None:
    row = SimpleNamespace(from_day=DAY, database_mark=mark)
    monkeypatch.setattr(
        charging_switch,
        "_switched_on",
        stand_in(charging_switch._switched_on, lambda *a: row),
    )


def test_pressed_here_it_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch, PRESSED)
    assert charging_switch.charging_from(None, TENANT) == DAY


@pytest.mark.parametrize("mark", ["cluster:9:2", None])
def test_restored_copied_or_unmarked_is_shut(
    monkeypatch: pytest.MonkeyPatch, mark: str | None
) -> None:
    _on(monkeypatch, mark)
    assert charging_switch.charging_from(None, TENANT) is None
    assert charging_switch.may_charge(None, TENANT, DAY) is False
    assert "not pressed in this database" in charging_switch.why_shut(
        None, TENANT, mark
    )
    # still on: the company's invoice details stay
    assert charging_switch.DETAILS_IN_USE.in_use(None, TENANT) is True


def test_paused_outside_work_shuts_it(monkeypatch: pytest.MonkeyPatch) -> None:
    _on(monkeypatch, HERE)
    monkeypatch.setattr(charging_switch, "outside_paused", lambda db: True)
    assert charging_switch.charging_from(None, TENANT) is None
    assert "paused" in charging_switch.why_shut(None, TENANT, HERE)


def _press(monkeypatch: pytest.MonkeyPatch, record: SimpleNamespace) -> None:
    session = SimpleNamespace(info={})
    monkeypatch.setattr(charging_switch, "object_session", lambda r: session)
    monkeypatch.setattr(
        charging_switch,
        "missing_details",
        stand_in(charging_switch.missing_details, lambda *a: ""),
    )
    monkeypatch.setattr(charging_switch, "active_contributions", lambda point: [])
    monkeypatch.setattr(
        charging_switch,
        "choose_stops",
        stand_in(charging_switch.choose_stops, lambda *a, **k: None),
    )
    act = SimpleNamespace(values={"stop_unpaid": "no"})
    charging_switch.only_one(None, record, act, None)


def test_the_press_keeps_this_databases_mark(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        charging_switch,
        "_switched_on",
        stand_in(charging_switch._switched_on, lambda *a: None),
    )
    record = SimpleNamespace(tenant_id=TENANT, database_mark=None)
    _press(monkeypatch, record)
    assert record.database_mark == PRESSED


@pytest.mark.parametrize("paused", [True, False])
def test_no_press_while_paused_or_beside_one_that_is_on(
    monkeypatch: pytest.MonkeyPatch, paused: bool
) -> None:
    if paused:
        monkeypatch.setattr(
            charging_switch,
            "_switched_on",
            stand_in(charging_switch._switched_on, lambda *a: None),
        )
        monkeypatch.setattr(charging_switch, "outside_paused", lambda db: True)
    else:  # on, but of another database: switched off first
        _on(monkeypatch, "cluster:9:2")
    record = SimpleNamespace(tenant_id=TENANT, database_mark=None)
    with pytest.raises(ConflictError):
        _press(monkeypatch, record)
    assert record.database_mark is None


def _switches(*rows: tuple[str, date, str | None]) -> Session:
    """``(status, from_day, mark)`` rows, in a table of the columns read."""
    db = Session(sa.create_engine("sqlite://"))
    db.execute(sa.text("ATTACH DATABASE ':memory:' AS mod_mflows"))
    db.execute(
        sa.text(
            "CREATE TABLE mod_mflows.charging_switches "
            "(tenant_id CHAR(32), status TEXT, from_day DATE, database_mark TEXT)"
        )
    )
    table = sa.table(
        "charging_switches",
        sa.column("tenant_id", sa.Uuid()),
        sa.column("status", sa.String()),
        sa.column("from_day", sa.Date()),
        sa.column("database_mark", sa.String()),
        schema="mod_mflows",
    )
    for status, from_day, mark in rows:
        write_past_the_orm(
            db,
            table.insert().values(
                tenant_id=TENANT, status=status, from_day=from_day, database_mark=mark
            ),
        )
    return db


BEFORE, LATER = date(2026, 1, 1), date(2026, 3, 15)
THERE = "cluster:9:2"


def test_after_a_restore_the_first_day_ever_stays(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """100.00 + 7.5%: February is not asked again for a service brought along."""
    db = _switches(("off", BEFORE, THERE), ("on", LATER, HERE), ("draft", DAY, None))
    assert charging_switch.first_charging_from(db, TENANT) == BEFORE
    monkeypatch.setattr(
        rows, "first_charging_from", charging_switch.first_charging_from
    )
    monkeypatch.setattr(rows, "carried_line", lambda history: True)
    midnight = lambda db, tenant, day: datetime.combine(day, time(), UTC)  # noqa: E731
    monkeypatch.setattr(rows, "company_midnight", midnight)
    since = midnight(None, None, LATER)
    assert rows.carried_now(db, TENANT, [], since) is False


@pytest.mark.parametrize(("production", "expected"), [(True, None), (False, BEFORE)])
def test_a_row_of_a_test_phase_never_counts_in_production(
    monkeypatch: pytest.MonkeyPatch, production: bool, expected: date | None
) -> None:
    monkeypatch.setattr(charging_switch, "in_production", lambda: production)
    mark = f"test:{HERE}"
    db = _switches(("on", BEFORE, mark))
    assert charging_switch.first_charging_from(db, TENANT) == expected
    why = charging_switch.why_shut(db, TENANT, mark)
    assert (why is None) is not production
    assert charging_switch._ran_before_restore(db, TENANT) is False


def test_on_a_test_installation_the_press_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(charging_switch, "in_production", lambda: False)
    monkeypatch.setattr(
        charging_switch,
        "_switched_on",
        stand_in(charging_switch._switched_on, lambda *a: None),
    )
    record = SimpleNamespace(tenant_id=TENANT, database_mark=None)
    _press(monkeypatch, record)
    assert record.database_mark == f"test:{HERE}"


@pytest.mark.parametrize(
    ("row", "restored"),
    [
        (("off", BEFORE, THERE), True),
        (("on", BEFORE, None), True),
        (("off", BEFORE, HERE), False),
        (("draft", BEFORE, None), False),
    ],
)
def test_the_preview_warns_after_a_restore_only(
    monkeypatch: pytest.MonkeyPatch, row: tuple, restored: bool
) -> None:
    db = _switches(row)
    assert charging_switch._ran_before_restore(db, TENANT) is restored
    monkeypatch.setattr(charging_switch, "active_contributions", lambda point: [])
    monkeypatch.setattr(charging_switch, "say_missing", lambda point: ())
    switch = SimpleNamespace(from_day=DAY)
    ctx = SimpleNamespace(
        db=SimpleNamespace(scalar=lambda query: switch), tenant_id=TENANT
    )
    monkeypatch.setattr(
        charging_switch,
        "_ran_before_restore",
        stand_in(charging_switch._ran_before_restore, lambda *a: restored),
    )
    shown = charging_switch.would_ask(ctx, str(uuid.uuid4()))
    assert any("restored" in line[0] for line in shown.rows) is restored
