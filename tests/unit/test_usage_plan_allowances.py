"""A service's allowance follows its plan; one that differs keeps its own."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_usage_rating.models import (
    AllowanceOrigin,
    PlanAllowance,
    RatingRule,
    UsageAllowance,
    metadata_table,
)
from dotmac_usage_rating.plans import follow_plan
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT, PLAN = uuid.uuid4(), uuid.uuid4()
SERVICE, CUSTOMER = uuid.uuid4(), uuid.uuid4()


@pytest.fixture
def db() -> Iterator[Session]:
    import dotmac_customers.models  # noqa: F401  (the key's other table)

    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_usage_rate": None, "mod_customers": None}
        },
    )
    Tenant.__table__.create(engine)
    Base.metadata.tables["mod_customers.customer_accounts"].create(engine)
    for name in ("rating_rules", "usage_allowances", "plan_allowances"):
        metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        for start, price in ((date(2030, 1, 1), 2), (date(2030, 3, 1), 3)):
            session.add(
                RatingRule(
                    tenant_id=TENANT,
                    code="extra",
                    meter_code="data",
                    unit="GB",
                    unit_price=Decimal(price),
                    currency="NGN",
                    effective_from=datetime(2030, start.month, 1, tzinfo=UTC),
                )
            )
        session.add(
            PlanAllowance(
                tenant_id=TENANT,
                plan_id=PLAN,
                plan_code="home",
                included_bytes=100,
                price_code="extra",
                effective_from=date(2030, 1, 1),
            )
        )
        session.flush()
        yield session
    engine.dispose()


def _follow(db: Session, today: date) -> bool:
    return follow_plan(
        db,
        tenant_id=TENANT,
        service_id=SERVICE,
        customer_id=CUSTOMER,
        plan_id=PLAN,
        today=today,
    )


def _rows(db: Session) -> list[UsageAllowance]:
    query = select(UsageAllowance).order_by(UsageAllowance.effective_from)
    return list(db.scalars(query))


def test_a_new_price_starts_a_new_row_and_keeps_the_old_month(db: Session) -> None:
    assert _follow(db, date(2030, 1, 15))
    assert not _follow(db, date(2030, 2, 15))
    assert _follow(db, date(2030, 3, 2))
    assert [(r.effective_from, r.price_per_gigabyte) for r in _rows(db)] == [
        (date(2030, 1, 1), 2),
        (date(2030, 3, 1), 3),
    ]


def test_a_service_that_differs_is_left_alone(db: Session) -> None:
    _follow(db, date(2030, 1, 15))
    (row,) = _rows(db)
    row.origin, row.included_bytes = AllowanceOrigin.service, 500
    db.flush()
    assert not _follow(db, date(2030, 3, 2))
    assert [r.included_bytes for r in _rows(db)] == [500]
