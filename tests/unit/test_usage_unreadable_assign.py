"""Old use a person says is a service's: only a month a press here can charge,
and it is then charged once by that press. The facts of charging are stood in
for. Written new, not run.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_usage_rating import jobs, pages, unreadable
from dotmac_usage_rating.models import (
    MonthState,
    RatedUsageObligation,
    UsageMonth,
    metadata_table,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT, SERVICE, CUSTOMER = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
MONTH = date(2030, 1, 1)


@pytest.fixture
def asked() -> list[str]:
    return []


@pytest.fixture
def ctx(monkeypatch: pytest.MonkeyPatch, asked: list[str]) -> Iterator[SimpleNamespace]:
    said = {jobs.CHARGE_FROM: "2029-01-01", jobs.CHARGE_USAGE: True}
    monkeypatch.setattr(jobs, "_value", lambda db, tenant, spec: said.get(spec, False))
    monkeypatch.setattr(jobs, "may_charge", stand_in(jobs.may_charge, lambda *_: True))
    monkeypatch.setattr(
        jobs, "left_for_good", stand_in(jobs.left_for_good, lambda *_: False)
    )
    monkeypatch.setattr(jobs, "left_out", lambda db, tenant, payer, month: False)
    monkeypatch.setattr(
        jobs,
        "charge_state",
        stand_in(jobs.charge_state, lambda *_: asked[0] if asked else None),
    )
    monkeypatch.setattr(
        jobs, "charge_of", stand_in(jobs.charge_of, lambda *_: object())
    )
    monkeypatch.setattr(
        jobs, "ask_for_charges", lambda ctx, charges, key: asked.append(key.kind)
    )
    payer = SimpleNamespace(prepaid=False, customer_id=CUSTOMER)
    monkeypatch.setattr(
        jobs, "payer_port", lambda: SimpleNamespace(payer=lambda *_: payer)
    )
    monkeypatch.setattr(
        jobs,
        "use_port",
        lambda: SimpleNamespace(
            others_days=lambda *_: [],
            used_bytes=lambda *_: 5,
            countable_from=lambda *_: None,
        ),
    )
    monkeypatch.setattr(unreadable, "company_day", lambda *_: date(2030, 6, 10))
    monkeypatch.setattr(
        unreadable,
        "late_from",
        stand_in(unreadable.late_from, lambda *_: date(2030, 3, 1)),
    )
    monkeypatch.setattr(
        unreadable, "_record", stand_in(unreadable._record, lambda *a, **k: None)
    )
    monkeypatch.setattr(pages, "confirm_worked", lambda: None)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_usage_rate": None}},
    )
    Tenant.__table__.create(engine)
    for name in ("rating_rules", "rated_usage_obligations", "usage_months"):
        metadata_table(name).create(engine)
    with Session(engine) as db:
        db.add(Tenant(id=TENANT, slug="a", name="A"))
        now = datetime(2030, 2, 10, tzinfo=UTC)
        db.add(
            RatedUsageObligation(
                tenant_id=TENANT,
                usage_reference="old:1",
                service_reference="line-7",
                rule_id=uuid.uuid4(),
                quantity=Decimal(3),
                unit_price=Decimal(2),
                net_amount=Decimal(6),
                currency="NGN",
                usage_occurred_at=now,
                rated_at=now,
            )
        )
        db.flush()
        yield SimpleNamespace(
            db=db, tenant_id=TENANT, actor_id=str(uuid.uuid4()), key=None
        )
    engine.dispose()


def _use(ctx: SimpleNamespace) -> RatedUsageObligation:
    return ctx.db.scalars(select(RatedUsageObligation)).one()


def _say(ctx: SimpleNamespace, month: date) -> None:
    values = {"service": str(SERVICE), "month": month.isoformat()}
    pages._assign(ctx, str(_use(ctx).id), values)


def test_it_is_this_service_then_charged_once(
    ctx: SimpleNamespace, asked: list[str]
) -> None:
    _say(ctx, MONTH)
    assert asked == [], "saying the service charged something"
    month = ctx.db.scalars(select(UsageMonth)).one()
    assert month.state == MonthState.waits_for_press
    pages._charge_month(ctx, str(month.id), {})
    assert asked == ["form"] and month.state == MonthState.charged
    with pytest.raises(ActionRefused):
        pages._charge_month(ctx, str(month.id), {})
    assert asked == ["form"]


@pytest.mark.parametrize(
    "month",
    [
        date(2028, 12, 1),  # before "charge from": no press could charge it
        date(2030, 3, 1),  # the nightly run would ask it without a press
    ],
)
def test_a_month_no_press_would_charge_is_left_to_a_person(
    ctx: SimpleNamespace, month: date
) -> None:
    with pytest.raises(ActionRefused):
        _say(ctx, month)
    assert _use(ctx).service_reference == "line-7", "something was changed"
    assert not ctx.db.scalars(select(UsageMonth)).all()


def test_a_month_settled_in_the_same_moment_takes_no_use(
    ctx: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    kept = unreadable.keep

    def settled_meanwhile(db, tenant_id, service_id, first, state, detail=""):
        now = datetime.now(UTC)
        db.add(
            UsageMonth(
                tenant_id=tenant_id,
                service_id=service_id,
                period_start=first,
                state=MonthState.nothing,
                settled_on=now,
                settled_as="nothing",
                uncharged=False,
            )
        )
        db.flush()
        kept(db, tenant_id, service_id, first, state, detail)

    monkeypatch.setattr(
        unreadable, "keep", stand_in(unreadable.keep, settled_meanwhile)
    )
    with pytest.raises(ActionRefused):
        _say(ctx, MONTH)
