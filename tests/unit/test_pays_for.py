"""One customer paying for another is only an agreement: off it is neither
asked nor agreed, one is live per pair, and only an agreed one counts.

Written, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from uuid import uuid4

import pytest
from dotmac_customers import pays_for
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Tenant
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT, PAYER, CUSTOMER = uuid4(), uuid4(), uuid4()


@pytest.fixture
def db(monkeypatch) -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_customers": None}},
    )
    for model in (
        Tenant,
        CustomerAccount,
        pays_for.PaysFor,
        pays_for.PayingFor,
    ):
        model.__table__.create(engine)
    monkeypatch.setattr(pays_for, "resolve", lambda *a, **k: True)
    monkeypatch.setattr(pays_for, "company_day", lambda *a: date(2027, 1, 2))
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        for account_id, number in ((PAYER, "P1"), (CUSTOMER, "C1")):
            session.add(
                CustomerAccount(id=account_id, tenant_id=TENANT, account_number=number)
            )
        session.flush()
        yield session
    engine.dispose()


def _ask(db: Session, payer=PAYER, customer=CUSTOMER) -> pays_for.PaysFor:
    row = pays_for.PaysFor(tenant_id=TENANT, payer_id=payer, customer_id=customer)
    db.add(row)
    db.flush()
    return row


def test_asked_is_not_agreed(db) -> None:
    _ask(db)
    assert not pays_for.agreed(db, TENANT, PAYER, CUSTOMER)


def test_agreed_counts_one_way_only(db) -> None:
    row = _ask(db)
    row.status, row.starts_on = "agreed", date(2027, 1, 2)
    db.flush()
    assert pays_for.agreed(db, TENANT, PAYER, CUSTOMER)
    assert not pays_for.agreed(db, TENANT, CUSTOMER, PAYER)


@pytest.mark.parametrize("customer", [PAYER, CUSTOMER])
def test_not_oneself_and_not_twice(db, customer) -> None:
    if customer == CUSTOMER:
        _ask(db)
    with pytest.raises(ConflictError):
        _ask(db, customer=customer)


def test_off_nothing_is_asked(db, monkeypatch) -> None:
    monkeypatch.setattr(pays_for, "resolve", lambda *a, **k: False)
    with pytest.raises(ConflictError):
        _ask(db)


@pytest.mark.parametrize("said_yes", [True, False])
def test_the_payer_is_named_only_after_their_yes(db, said_yes) -> None:
    row = _ask(db)
    row.payer_named = said_yes
    row.status, row.starts_on = "agreed", date(2027, 1, 2)
    db.flush()
    assert pays_for.PAYERS.named(db, TENANT, PAYER, CUSTOMER) is said_yes
    assert not pays_for.PAYERS.named(db, TENANT, CUSTOMER, PAYER)


# What is pressed is in tests/scenarios/test_paying_for_others.py.


def test_ending_is_never_behind_a_switch_that_starts_off() -> None:
    for model, ending in ((pays_for.PaysFor, "end"), (pays_for.PayingFor, "stop")):
        (said,) = model.__kind__.shown
        assert said.starts_on == (ending,)
        assert ending in said.actions


def test_a_payer_sees_only_what_they_typed() -> None:
    (said,) = pays_for.PayingFor.__kind__.shown
    assert said.account == "payer_id"
    assert set(said.fields) == {"number", "payer_word", "status", "ends_on"}
    assert said.creates == ("number", "payer_word")
