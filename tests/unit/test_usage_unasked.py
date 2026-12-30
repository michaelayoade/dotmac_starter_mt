"""Which use still waits for somebody, and which nobody can finish (D-1186,
D-1187). Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_customers.models  # noqa: F401  (the credit's customer)
import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_usage_rating import charges, months
from dotmac_usage_rating import unasked as told
from dotmac_usage_rating.models import (
    TENANT_TABLES,
    CreditState,
    MonthState,
    TopUpState,
    UsageCredit,
    UsageMonth,
    UsageTopUp,
    metadata_table,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid4()


def _db() -> Session:
    engine = create_engine(
        "sqlite://",
        execution_options={
            "schema_translate_map": {"mod_usage_rate": None, "mod_customers": None}
        },
    )
    Tenant.__table__.create(engine)
    Base.metadata.tables["mod_customers.customer_accounts"].create(engine)
    for name in TENANT_TABLES:
        metadata_table(name).create(engine)
    db = Session(engine)
    db.add(Tenant(id=TENANT, slug="a", name="A"))
    db.flush()
    return db


def _month(db: Session, state: MonthState, amount: str | None, number: int) -> None:
    db.add(
        UsageMonth(
            id=uuid4(),
            tenant_id=TENANT,
            service_id=uuid4(),
            period_start=date(2027, number, 1),
            state=state,
            uncharged=True,
            amount=None if amount is None else Decimal(amount),
            currency=None if amount is None else "NGN",
        )
    )


def _credit(db: Session, state: CreditState) -> None:
    db.add(
        UsageCredit(
            id=uuid4(),
            tenant_id=TENANT,
            service_id=uuid4(),
            customer_id=uuid4(),
            period_start=date(2027, 1, 1),
            obligation_id=uuid4(),
            gigabytes=Decimal(1),
            price=Decimal(5),
            currency="NGN",
            state=state,
            raised_at=datetime(2027, 2, 1, tzinfo=UTC),
        )
    )


def test_each_group_says_whether_it_holds(monkeypatch) -> None:
    monkeypatch.setattr(
        told, "open_charges", stand_in(told.open_charges, lambda *a: [])
    )  # no money flows here
    with _db() as db:
        _month(db, MonthState.not_read, None, 1)
        _month(db, MonthState.no_price, None, 2)
        _month(db, MonthState.no_payer, "40", 3)
        _month(db, MonthState.failed, None, 4)
        _month(db, MonthState.prepaid_left_out, "7", 5)
        _credit(db, CreditState.waiting)
        _credit(db, CreditState.credited)
        db.flush()

        found = [
            (record, count, holds)
            for _, count, record, _, holds in told.unasked(db, TENANT)
        ]

    assert found == [
        ("usage_month", 2, True),
        ("usage_month", 2, False),
        ("usage_credit", 1, True),
    ]


@pytest.mark.parametrize(
    ("elsewhere", "state", "stopped"),
    [(True, None, False), (False, "taken_back", False), (False, "needs_a_look", True)],
    ids=["charged elsewhere", "credited", "stopped"],
)
def test_bought_data_nobody_asks_for_here_holds_nothing(
    monkeypatch, elsewhere, state, stopped
) -> None:
    """D-1230."""
    monkeypatch.setattr(
        told,
        "charged_by_others",
        stand_in(told.charged_by_others, lambda *a: elsewhere),
    )
    monkeypatch.setattr(
        told,
        "charge_state",
        stand_in(
            told.charge_state,
            lambda *a: None if state is None else SimpleNamespace(state=state),
        ),
    )
    monkeypatch.setattr(
        told, "charge_stopped", stand_in(told.charge_stopped, lambda *a: stopped)
    )
    monkeypatch.setattr(
        told, "open_charges", stand_in(told.open_charges, lambda *a: [])
    )
    with _db() as db:
        db.add(
            UsageTopUp(
                id=uuid4(),
                tenant_id=TENANT,
                service_id=uuid4(),
                customer_id=uuid4(),
                period_start=date(2027, 1, 1),
                bytes=1,
                source_ref="a",
                state=TopUpState.ordered,
                price=Decimal(5),
                currency="NGN",
                ordered_at=datetime(2027, 1, 2, tzinfo=UTC),
            )
        )
        db.flush()

        assert [each[-1] for each in told.unasked(db, TENANT)] == [False]


@pytest.mark.parametrize("theirs", [True, False])
def test_a_month_another_system_charges_waits_for_no_payer(monkeypatch, theirs) -> None:
    """D-1230: and it is looked at again, should the service come back."""
    monkeypatch.setattr(
        months, "owed", stand_in(months.owed, lambda *a: [(None, Decimal(40))])
    )
    monkeypatch.setattr(months, "payer_port", lambda: None)
    monkeypatch.setattr(
        months,
        "charged_by_others",
        stand_in(months.charged_by_others, lambda *a: theirs),
    )
    service = uuid4()

    state = months.state_of(None, TENANT, service, date(2027, 1, 1), "rated")

    assert state == (MonthState.nothing if theirs else MonthState.no_payer)
    if not theirs:
        return
    monkeypatch.setattr(months, "owed", stand_in(months.owed, lambda *a: []))
    with _db() as db:
        months.keep(db, TENANT, service, date(2027, 1, 1), state, months.OTHERS)
        assert months.waiting(db, TENANT, date(2027, 1, 1), date(2027, 1, 1)) == [
            (service, date(2027, 1, 1))
        ]


def test_extra_use_asked_and_not_finished_holds(monkeypatch) -> None:
    """D-1231: bought data is said in its own group, not twice."""
    keys = [
        SimpleNamespace(source_kind=charges.SOURCE_KIND, source_fact_id="a"),
        SimpleNamespace(source_kind=charges.BOUGHT_KIND, source_fact_id="b"),
    ]
    monkeypatch.setattr(
        told, "open_charges", stand_in(told.open_charges, lambda *a: keys)
    )
    monkeypatch.setattr(told, "standing_charges", lambda d, t, found: found)
    with _db() as db:
        ((_, count, record, one, holds),) = told.unasked(db, TENANT)

    assert (count, record, one, holds) == (1, "rated_usage", "a", True)
