"""One service may differ from its plan and go back to it; a plan allowance and
a data price are made only from things that exist."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.record_actions import Act
from dotmac_usage_rating import buying, pages
from dotmac_usage_rating.models import (
    AllowanceOrigin,
    PlanAllowance,
    RatingRule,
    metadata_table,
)
from dotmac_usage_rating.periods import bind_payers
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT, PLAN = uuid.uuid4(), uuid.uuid4()
NOW = datetime(2030, 3, 10, tzinfo=UTC)


@pytest.fixture
def _no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(buying, "object_session", lambda row: None)
    monkeypatch.setattr(buying, "company_day", lambda db, tenant, at: at.date())


def _allowance(first: date) -> SimpleNamespace:
    return SimpleNamespace(
        tenant_id=TENANT,
        service_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        included_bytes=1,
        most_extra_bytes=None,
        rule_id=uuid.uuid4(),
        price_per_gigabyte=Decimal(2),
        currency="NGN",
        effective_from=first,
        origin=AllowanceOrigin.plan,
        reason=None,
    )


def _differ(record: SimpleNamespace) -> tuple[object, ...]:
    act = Act(uuid.uuid4(), "promised", values={"included_gigabytes": 5})
    return buying._differ(SimpleNamespace(tenant_id=TENANT), record, act, NOW)


@pytest.mark.usefixtures("_no_session")
def test_differing_leaves_an_earlier_month_as_it_was() -> None:
    record = _allowance(date(2030, 1, 1))
    (made,) = _differ(record)
    assert record.included_bytes == 1
    assert made.effective_from == date(2030, 3, 1)
    assert made.origin == AllowanceOrigin.service
    assert made.reason == "promised"


@pytest.mark.usefixtures("_no_session")
def test_differing_in_the_running_month_changes_that_row() -> None:
    record = _allowance(date(2030, 3, 1))
    assert _differ(record) == ()
    assert record.included_bytes == 5_000_000_000
    assert record.origin == AllowanceOrigin.service
    buying._rejoin(None, record, Act(uuid.uuid4(), "over"), NOW)
    assert record.origin == AllowanceOrigin.plan
    assert record.reason is None


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    monkeypatch.setattr(
        pages, "settings_display", lambda *a: SimpleNamespace(timezone=UTC)
    )
    import dotmac_customers.models  # noqa: F401  (the key's other table)

    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_usage_rate": None, "mod_customers": None}
        },
    )
    Tenant.__table__.create(engine)
    Base.metadata.tables["mod_customers.customer_accounts"].create(engine)
    for name in ("rating_rules", "plan_allowances"):
        metadata_table(name).create(engine)
    bind_payers(
        SimpleNamespace(
            plan_id=lambda _db, _tenant, code: PLAN if code == "home" else None
        )
    )
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield SimpleNamespace(db=session, tenant_id=TENANT)
    bind_payers(None)
    engine.dispose()


PRICE = {
    "code": "extra",
    "unit_price": "2",
    "currency": "ngn",
    "effective_from": "2030-01-01T00:00:00+00:00",
}
PLAN_SAID = {
    "plan_code": "home",
    "included_bytes": "100",
    "price_code": "extra",
    "effective_from": "2030-02-01",
}


def test_a_price_then_a_plan_allowance(ctx: SimpleNamespace) -> None:
    pages._new_price(ctx, uuid.uuid4(), PRICE)
    pages._new_plan(ctx, uuid.uuid4(), PLAN_SAID)
    rule = ctx.db.scalar(select(RatingRule))
    assert (rule.currency, rule.unit) == ("NGN", "GB")
    assert ctx.db.scalar(select(PlanAllowance)).plan_id == PLAN


@pytest.mark.parametrize("change", [{"plan_code": "none"}, {"price_code": "none"}])
def test_a_plan_allowance_needs_its_plan_and_price(
    ctx: SimpleNamespace, change: dict[str, str]
) -> None:
    pages._new_price(ctx, uuid.uuid4(), PRICE)
    with pytest.raises(ActionRefused):
        pages._new_plan(ctx, uuid.uuid4(), PLAN_SAID | change)
