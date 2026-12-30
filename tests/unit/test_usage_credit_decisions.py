"""A credit that still says the right amount stays as it is, a refused one is not
raised again, and bought data is priced by what the allowance shows."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.record_actions import Act
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_usage_rating import buying, credits, jobs, pages
from dotmac_usage_rating.models import (
    CreditState,
    RatedUsageObligation,
    TopUpState,
    UsageCredit,
    metadata_table,
)
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
SERVICE, CUSTOMER = uuid.uuid4(), uuid.uuid4()
MONTH = date(2030, 1, 1)
NOW = datetime(2030, 2, 10, tzinfo=UTC)


@pytest.fixture
def _no_session(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(buying, "object_session", lambda row: None)
    monkeypatch.setattr(buying, "company_day", lambda db, tenant, at: at.date())


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    import dotmac_customers.models  # noqa: F401  (the key's other table)

    # charged already
    monkeypatch.setattr(
        credits, "charge_state", stand_in(credits.charge_state, lambda *_: object())
    )
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_usage_rate": None, "mod_customers": None}
        },
    )
    Tenant.__table__.create(engine)
    Base.metadata.tables["mod_customers.customer_accounts"].create(engine)
    for name in ("rating_rules", "rated_usage_obligations", "usage_credits"):
        metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.add(
            RatedUsageObligation(
                tenant_id=TENANT,
                usage_reference=f"{SERVICE}:{MONTH.isoformat()}:1",
                service_reference=str(SERVICE),
                rule_id=uuid.uuid4(),
                quantity=Decimal(10),
                unit_price=Decimal(1),
                net_amount=Decimal(10),
                currency="NGN",
                usage_occurred_at=NOW,
                rated_at=NOW,
            )
        )
        session.flush()
        yield session
    engine.dispose()


def _count(db: Session, extra: int) -> str | None:
    return credits.give_back(
        db,
        tenant_id=TENANT,
        service_id=SERVICE,
        customer_id=CUSTOMER,
        first=MONTH,
        rated=Decimal(10),
        extra=Decimal(extra),
        now=NOW,
    ).answer


def _rows(db: Session) -> list[UsageCredit]:
    return list(db.scalars(select(UsageCredit)))


def test_the_same_recount_leaves_the_waiting_credit_alone(db: Session) -> None:
    assert _count(db, 6) == "needs_credit"
    (first,) = _rows(db)
    assert _count(db, 6) == "needs_credit"
    (again,) = _rows(db)
    assert again.id == first.id
    assert again.state == CreditState.waiting


def test_a_refused_credit_is_not_raised_again(db: Session) -> None:
    _count(db, 6)
    (row,) = _rows(db)
    ctx = SimpleNamespace(db=db, actor_id="staff")
    pages._refuse_credit(ctx, str(row.id), {"why": "the count was right"})
    assert row.state == CreditState.refused
    assert row.refused_reason == "the count was right"
    assert _count(db, 6) == "nothing"
    assert [found.state for found in _rows(db)] == [CreditState.refused]
    # only what is newly lower is put to a person
    assert _count(db, 3) == "needs_credit"
    assert sorted(found.gigabytes for found in _rows(db)) == [3, 4]


@pytest.mark.usefixtures("_no_session")
def test_bought_data_is_ordered_at_the_allowances_price() -> None:
    record = SimpleNamespace(
        tenant_id=TENANT,
        service_id=SERVICE,
        customer_id=CUSTOMER,
        price_per_gigabyte=Decimal("2.5"),
        currency="NGN",
    )
    (order,) = buying._buy(
        SimpleNamespace(tenant_id=TENANT),
        record,
        Act(uuid.uuid4(), values={"gigabytes": 4}),
        NOW,
    )
    assert order.price == Decimal(10)
    assert order.state == TopUpState.ordered
    assert order.customer_id == CUSTOMER


def _differs(db: Session, extra: int) -> bool:
    return credits.differs(
        db,
        tenant_id=TENANT,
        service_id=SERVICE,
        first=MONTH,
        rated=Decimal(10),
        extra=Decimal(extra),
    )


def test_a_month_counted_otherwise_differs_until_a_person_decides(
    db: Session,
) -> None:
    # 10 rated: 12 and 6 differ, 10 does not
    assert [_differs(db, extra) for extra in (12, 10, 6)] == [True, False, True]
    _count(db, 6)
    (row,) = _rows(db)
    pages._refuse_credit(
        SimpleNamespace(db=db, actor_id="staff"), str(row.id), {"why": "count right"}
    )
    assert not _differs(db, 6)


def test_what_a_person_settles_is_made_afresh_to_be_given(db: Session) -> None:
    credits.give_back(
        db,
        tenant_id=TENANT,
        service_id=SERVICE,
        customer_id=CUSTOMER,
        first=MONTH,
        rated=Decimal(10),
        extra=Decimal(6),
        now=NOW,
        said_by="staff",
    )
    (row,) = _rows(db)
    assert (row.state, row.decided_by, row.gigabytes) == (
        CreditState.waiting,
        None,
        4,
    )


@pytest.mark.parametrize(
    ("pressed", "others", "kinds"),
    [
        (True, [], ["form"]),
        (False, [], ["job"]),
        (True, [MONTH], []),
    ],
)
def test_a_press_asks_the_right_and_anothers_use_is_not_charged(
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    pressed: bool,
    others: list[date],
    kinds: list[str],
) -> None:
    asked: list[str] = []
    said = {jobs.CHARGE_FROM: "2029-01-01", jobs.CHARGE_USAGE: True}
    monkeypatch.setattr(jobs, "_value", lambda db, tenant, spec: said.get(spec, False))
    monkeypatch.setattr(jobs, "may_charge", stand_in(jobs.may_charge, lambda *_: True))
    monkeypatch.setattr(
        jobs, "left_for_good", stand_in(jobs.left_for_good, lambda *_: False)
    )
    monkeypatch.setattr(jobs, "left_out", lambda db, tenant, payer, month: False)
    monkeypatch.setattr(
        jobs, "charge_state", stand_in(jobs.charge_state, lambda *_: None)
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
            others_days=lambda *_: others, countable_from=lambda *_: None
        ),
    )
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, key=None)
    assert jobs.ask_month(ctx, SERVICE, MONTH, pressed=pressed) == len(kinds)
    assert asked == kinds


def test_an_upward_difference_that_cant_be_asked_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(pages, "confirm_worked", lambda: None)
    monkeypatch.setattr(
        pages,
        "differences",
        stand_in(pages.differences, lambda *_: [(MONTH, Decimal(1), Decimal(2))]),
    )
    monkeypatch.setattr(pages, "resolve_value", lambda *a, **k: 0)
    monkeypatch.setattr(
        pages, "settings_display", lambda *_: SimpleNamespace(timezone=UTC)
    )
    monkeypatch.setattr(
        pages, "close_period", stand_in(pages.close_period, lambda *a, **k: None)
    )
    monkeypatch.setattr(
        pages, "ask_month", stand_in(pages.ask_month, lambda *a, **k: 0)
    )
    row = SimpleNamespace(service_id=SERVICE)
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a, **k: row, info={}),
        tenant_id=TENANT,
        actor_id="staff",
    )
    with pytest.raises(ActionRefused):
        pages._settle(ctx, str(uuid.uuid4()), {})


def test_the_credit_note_is_numbered(monkeypatch) -> None:
    """D-771: without a numbering billing refuses every usage credit."""
    given = []
    numbering = object()
    billed = SimpleNamespace(
        invoice_id=uuid.uuid4(),
        voided=False,
        credited_in_full=False,
        line_id=uuid.uuid4(),
        total_amount=Money.of(Decimal("100.00"), currency("NGN")),
    )
    monkeypatch.setattr(
        credits,
        "line_still_carries",
        stand_in(credits.line_still_carries, lambda *a, **k: Decimal("100.00")),
    )
    monkeypatch.setattr(
        credits, "_credited", stand_in(credits._credited, lambda *a: Decimal(0))
    )
    monkeypatch.setattr(
        credits,
        "get_billed_charge",
        stand_in(credits.get_billed_charge, lambda *a, **k: billed),
    )
    monkeypatch.setattr(
        credits, "charge_ports", lambda: SimpleNamespace(numbering=numbering)
    )
    command = object()
    monkeypatch.setattr(
        credits,
        "billing_commands",
        lambda ports: given.append(ports.numbering)
        or {"billing.invoice.credit": command},
    )
    monkeypatch.setattr(credits, "replace", lambda command, **said: command)
    monkeypatch.setattr(credits, "run_command", lambda *a: None)
    monkeypatch.setattr(
        credits, "not_asked", stand_in(credits.not_asked, lambda *a: Decimal(0))
    )
    obligation = SimpleNamespace(id=uuid.uuid4(), quantity=Decimal("10"))
    ctx = SimpleNamespace(
        db=SimpleNamespace(get=lambda *a, **k: obligation, flush=lambda: None),
        tenant_id=uuid.uuid4(),
        actor_id=str(uuid.uuid4()),
        now=NOW,
    )
    credit = SimpleNamespace(
        id=uuid.uuid4(),
        obligation_id=uuid.uuid4(),
        gigabytes=Decimal("5"),
        state=CreditState.waiting,
        decided_by=None,
    )
    credits.give(ctx, credit)
    assert given == [numbering]


@pytest.mark.parametrize(
    ("month", "stands", "allowed"),
    [
        # before the upgrade: no count, the month must still stand at this much
        (date(2029, 12, 1), 5, True),
        (date(2029, 12, 1), 1, False),
        # after it: the count moved, so the waiting credit is not what is due
        (MONTH, 5, False),
    ],
)
def test_approve_asks_the_count_only_of_months_after_the_upgrade(
    monkeypatch: pytest.MonkeyPatch, month: date, stands: int, allowed: bool
) -> None:
    monkeypatch.setattr(
        pages,
        "use_port",
        lambda: SimpleNamespace(countable_from=lambda *_: MONTH),
    )
    monkeypatch.setattr(
        pages, "rated_for", stand_in(pages.rated_for, lambda *a: (Decimal(5), 1))
    )
    monkeypatch.setattr(
        pages,
        "settled_at",
        stand_in(pages.settled_at, lambda *a: Decimal(stands)),
    )
    monkeypatch.setattr(
        pages, "settled_months", stand_in(pages.settled_months, lambda *a: set())
    )
    monkeypatch.setattr(
        pages, "difference", stand_in(pages.difference, lambda *a: None)
    )
    row = SimpleNamespace(service_id=SERVICE, period_start=month, gigabytes=Decimal(2))
    ctx = SimpleNamespace(db=None, tenant_id=TENANT)
    if allowed:
        assert pages._month_now(ctx, row)[1] == stands
    else:
        with pytest.raises(ActionRefused):
            pages._month_now(ctx, row)
