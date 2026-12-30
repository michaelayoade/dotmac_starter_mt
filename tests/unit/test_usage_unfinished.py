"""Before a service with extra use is handed away, the months that are over are
asked here first (D-1229). Written new, not run."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_customers.models  # noqa: F401  (the keys' other table)
import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_subscriptions import handover, handover_checks
from dotmac_usage_rating import unfinished
from dotmac_usage_rating.models import (
    TENANT_TABLES,
    MonthState,
    UsageAllowance,
    UsageMonth,
    metadata_table,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT, SERVICE = uuid4(), uuid4()
ON_THE_SECOND = datetime(2027, 1, 2, 12, tzinfo=UTC)


@pytest.fixture
def db(monkeypatch):
    said = {
        unfinished.CHARGE_USAGE: True,
        unfinished.CHARGE_FROM: "2026-12-01",
        unfinished.GRACE_DAYS: 2,
    }
    monkeypatch.setattr(unfinished, "_value", lambda db, tenant, spec: said[spec])
    monkeypatch.setattr(
        unfinished, "settings_display", lambda *a: SimpleNamespace(timezone=UTC)
    )
    monkeypatch.setattr(
        unfinished,
        "use_port",
        lambda: SimpleNamespace(countable_from=lambda *a: None),
    )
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
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.add(
            UsageAllowance(
                id=uuid4(),
                tenant_id=TENANT,
                service_id=SERVICE,
                customer_id=uuid4(),
                included_bytes=0,
                rule_id=uuid4(),
                effective_from=date(2026, 11, 1),
                price_per_gigabyte=Decimal(1),
                currency="NGN",
            )
        )
        session.flush()
        yield session
    engine.dispose()


def _month(db: Session, state: MonthState, amount: str | None) -> None:
    db.add(
        UsageMonth(
            id=uuid4(),
            tenant_id=TENANT,
            service_id=SERVICE,
            period_start=date(2026, 12, 1),
            state=state,
            uncharged=state not in (MonthState.charged, MonthState.nothing),
            amount=None if amount is None else Decimal(amount),
            currency=None if amount is None else "NGN",
        )
    )
    db.flush()


def _said(db: Session) -> list[str]:
    return unfinished.unfinished(db, TENANT, SERVICE, ON_THE_SECOND)


def test_a_month_over_and_not_worked_out_is_named(db) -> None:
    # nothing before "charge from" is named
    assert _said(db) == [
        "Extra use of December 2026 is worked out from 03 January 2027: hand it "
        "over after that."
    ]
    assert unfinished.charged_up_to(db, TENANT, SERVICE, ON_THE_SECOND) == date(
        2026, 12, 31
    )


def test_a_month_that_can_be_asked_is_named(db) -> None:
    _month(db, MonthState.waits_for_press, "40")

    (said,) = _said(db)
    assert "December 2026 is not asked yet" in said


@pytest.mark.parametrize(
    "state", [MonthState.charged, MonthState.nothing, MonthState.no_price]
)
def test_an_asked_month_or_one_nobody_can_finish_is_not(db, state) -> None:
    _month(db, state, None)

    assert _said(db) == []


def test_the_handover_names_them_only_on_the_way_out(monkeypatch) -> None:
    use = SimpleNamespace(open=lambda *a: ["Extra use of December."])
    monkeypatch.setattr(handover_checks, "_givers", lambda: [use])
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda: []), scalar=lambda *a: None
    )
    contract = SimpleNamespace(
        id=uuid4(), setup_price=None, held_for_payment=False, end_owed=False
    )

    for away, expected in ((True, ["Extra use of December."]), (False, [])):
        assert (
            handover_checks.under_way(db, TENANT, contract, to_elsewhere=away)
            == expected
        )


def test_the_preview_says_which_day_to_say_there() -> None:
    said = handover._billed_words(date(2027, 1, 31), date(2026, 12, 31))

    assert "From 01 January 2027 it is theirs" in said
    assert "say 31 December 2026 there" in said
