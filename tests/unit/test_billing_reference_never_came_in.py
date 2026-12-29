"""A bank's reference is one transfer: only a payment that itself never came in
frees it. Made-up money. Written, not run."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_billing import models, paid_twice, service
from dotmac_kernel.models import Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT, ACCOUNT, PAYMENT = uuid4(), uuid4(), uuid4()


@pytest.fixture
def db() -> Iterator[Session]:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {models.SCHEMA: None}},
    )
    Tenant.__table__.create(engine)
    for model in (models.PostingGroup, models.AllocationEffect, models.BouncedMoney):
        model.__table__.create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        yield session


def _gone(db: Session, amount: str, *, bounced: bool) -> None:
    """One entry that takes this much of the payment back."""
    group, now = uuid4(), datetime.now(UTC)
    money = dict(  # noqa: C408 - the same on every row
        tenant_id=TENANT, billing_account_id=ACCOUNT, currency="NGN", minor_units=2
    )
    db.add(
        models.PostingGroup(
            id=group,
            group_kind="refund",
            source_ref=str(group),
            source_version=int(group) % 10**9,
            occurred_at=now,
            **money,
        )
    )
    db.add(
        models.AllocationEffect(
            posting_group_id=group,
            settlement_id=PAYMENT,
            effect_kind="refund",
            amount_delta=Decimal(amount),
            **money,
        )
    )
    if bounced:
        db.add(
            models.BouncedMoney(
                posting_group_id=group,
                settlement_id=PAYMENT,
                amount=Decimal(amount),
                recorded_at=now,
                **money,
            )
        )
    db.flush()


@pytest.mark.parametrize(
    ("gone", "free"),
    [
        ((), False),
        ((("40000", False),), False),  # all paid back: it did come in
        ((("10000", False),), False),
        ((("40000", True),), True),  # bounced
        ((("10000", True),), False),  # part of it did come in
        ((("10000", False), ("30000", True)), False),
    ],
)
def test_only_money_that_never_came_in_frees_its_reference(
    monkeypatch, db, gone, free
) -> None:
    monkeypatch.setattr(
        service,
        "_settlement_has_active_backing",
        stand_in(service._settlement_has_active_backing, lambda *a, **k: True),
    )
    for amount, bounced in gone:
        _gone(db, amount, bounced=bounced)
    row = SimpleNamespace(id=PAYMENT, amount=Decimal("40000"))
    assert paid_twice._never_came_in(db, TENANT, row) is free


def test_a_payment_reversed_as_entered_wrongly_frees_it(monkeypatch) -> None:
    monkeypatch.setattr(
        service,
        "_settlement_has_active_backing",
        stand_in(service._settlement_has_active_backing, lambda *a, **k: False),
    )
    assert paid_twice._never_came_in(None, TENANT, SimpleNamespace(id=PAYMENT))
