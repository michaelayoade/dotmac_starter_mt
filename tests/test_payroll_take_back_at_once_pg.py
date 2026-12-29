"""Two salary runs proposed at once make one take-back, not two: the second
waits at the month's payslips and then finds the first one's draft. Needs
PostgreSQL; written from the rules, not run."""

from __future__ import annotations

import os
import threading
from collections.abc import Iterator
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payroll import books, pay
from dotmac_payroll.ports import DAYS_SOURCES
from dotmac_payroll.records import Loan
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import Session

from tests.owner_scratch import owner_scratch_database
from tests.unit import test_payroll_take_back as base

chosen, days, on = base.chosen, base.days, base.on
heard, _as_an_action = base.heard, base._as_an_action


def _tables() -> list:
    """Payroll's tables and what their keys point at."""
    wanted = {t for t in Base.metadata.sorted_tables if t.schema == "mod_payroll"}
    while True:
        more = {key.column.table for t in wanted for key in t.foreign_keys}
        if more <= wanted:
            return [t for t in Base.metadata.sorted_tables if t in wanted]
        wanted |= more


@pytest.fixture
def engine() -> Iterator:
    if not os.getenv("TEST_MIGRATION_DATABASE_URL"):
        pytest.skip("PostgreSQL URL required")
    with owner_scratch_database("payroll_twice") as url:
        made = create_engine(url)
        with made.begin() as connection:
            connection.execute(text("CREATE SCHEMA mod_payroll"))
        Base.metadata.create_all(made, tables=_tables())
        yield made
        made.dispose()


@pytest.fixture
def db(
    engine, monkeypatch: pytest.MonkeyPatch, chosen: dict[str, object]
) -> Iterator[Session]:
    # As the unit cases' database, with PostgreSQL's locks under it.
    half = base.road.DaysSource(
        "made-up", lambda *a: base.road.PayDays(Decimal("0.5"), "half")
    )
    monkeypatch.setattr(pay, "_one", lambda point, what: {DAYS_SOURCES: half}[point])
    monkeypatch.setattr(
        pay, "_record", stand_in(pay._record, lambda *args, **kwargs: None)
    )
    monkeypatch.setattr(
        pay,
        "resolve",
        lambda db, spec, **kwargs: chosen.get(spec.key, spec.default),
    )
    monkeypatch.setattr(books, "bound_ledger", base.road._Booked)
    with Session(engine) as session:
        yield session


def test_two_runs_at_once_make_one_take_back(
    engine,
    db: Session,
    days,
    on: None,
    heard: set[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant, _ = base._june_too_high(db, days)
    base._paid(monkeypatch, 500)
    tenant_id = tenant.id
    db.commit()
    made: list[object] = []

    def second() -> None:
        with Session(engine) as other:
            try:
                made.append(pay.draft_take_backs(other, tenant_id=tenant_id, actor=_ME))
                other.commit()
            except Exception as error:  # shown by the assertion
                made.append(error)

    with Session(engine) as first:
        assert pay.draft_take_backs(first, tenant_id=tenant_id, actor=_ME) == 1
        thread = threading.Thread(target=second)
        thread.start()
        thread.join(timeout=2)
        # held at the month's payslips while the first is not saved
        assert thread.is_alive(), made
        first.commit()
        thread.join(timeout=30)
    assert made == [0]
    assert len(db.scalars(select(Loan)).all()) == 1


_ME = uuid4()
