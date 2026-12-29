"""A service loaded as running when the company moved in gets its record as it
stands, and charging waits for it."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import fields
from datetime import UTC, datetime
from types import SimpleNamespace

import dotmac_customers.models  # noqa: F401  the table a service points to
import pytest
from dotmac_kernel.lists import FieldErrors
from dotmac_kernel.models import Tenant
from dotmac_money_flows import WouldAsk
from dotmac_services import (
    jobs,
    loaded_link,
    models,
    pages,
    ports,
    running,
    unlinked_link,
)
from dotmac_services.contracts import Conflict, ServiceStatus
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
SINCE = datetime(2030, 1, 1, tzinfo=UTC)
NOW = datetime(2030, 3, 1, tzinfo=UTC)


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(running, "resolve_value", lambda *a, **k: "")
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_services": None, "mod_customers": None}
        },
    )
    Tenant.__table__.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


def _facts(status: str = "active", *codes: str) -> SimpleNamespace:
    return SimpleNamespace(
        subscription_id=uuid.uuid4(),
        customer_id=uuid.uuid4(),
        specification_ref="plan",
        label="Home 20",
        status=status,
        causes=frozenset(codes),
    )


def _made(db: Session, facts: SimpleNamespace) -> models.ServiceInstance:
    return running.create_running(
        db, tenant_id=TENANT, facts=facts, since=SINCE, now=NOW
    )


def test_a_running_one_is_born_on_and_nothing_is_confirmed(db: Session) -> None:
    row = _made(db, _facts())
    assert (row.status, row.activated_at, row.installed_at) == (
        ServiceStatus.ACTIVE,
        SINCE,
        SINCE,
    )
    assert row.network_on is None and row.stopped_by_hand_at is None
    [line] = db.scalars(select(models.ServiceLifecycleEvent))
    assert line.from_status == line.to_status == ServiceStatus.ACTIVE
    assert line.reason == running.LOADED_RUNNING


def test_a_paused_one_is_off_already_and_on_no_list_to_stop(db: Session) -> None:
    row = _made(db, _facts("paused", "holiday"))
    assert row.status == ServiceStatus.PAUSED
    assert row.off_since == row.stopped_by_hand_at == NOW
    assert not row.stop_due and row.network_on is None
    [cause] = db.scalars(select(models.ServiceCause))
    assert cause.source_ref == "code:holiday"


def test_asked_again_it_is_the_same_row(db: Session) -> None:
    facts = _facts()
    assert _made(db, facts).id == _made(db, facts).id
    assert db.scalar(select(func.count()).select_from(models.ServiceInstance)) == 1


def test_an_ended_one_gets_none(db: Session) -> None:
    with pytest.raises(Conflict):
        _made(db, _facts("cancelled"))


def test_charging_waits_until_the_run_has_made_them(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts = _facts()
    source = SimpleNamespace(
        running_already=lambda db, tenant: ((facts.subscription_id, SINCE),),
        facts=lambda db, tenant, found: facts,
    )
    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    monkeypatch.setattr(ports, "subscribed", lambda: True)
    blocker = loaded_link._Loaded()
    assert blocker.why_not(db, TENANT).startswith("1 ")
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    assert jobs._for_loaded(sessions, TENANT) == (1, [])
    assert jobs._for_loaded(sessions, TENANT) == (0, [])
    assert blocker.why_not(db, TENANT) is None


def test_new_service_refuses_only_until_the_run_has_made_the_record(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    facts = _facts()
    source = SimpleNamespace(
        running_already=lambda db, tenant: ((facts.subscription_id, SINCE),),
        facts=lambda db, tenant, found: facts,
    )
    monkeypatch.setattr(ports, "subscriptions", lambda: source)
    monkeypatch.setattr(ports, "subscribed", lambda: True)
    made = SimpleNamespace(id=uuid.uuid4())
    monkeypatch.setattr(pages, "create_from_subscription", lambda db, **k: made)
    monkeypatch.setattr(pages, "_their_address", lambda *a: None)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT)
    asked = {"subscription": str(facts.subscription_id)}
    with pytest.raises(FieldErrors):
        pages._new_service(ctx, TENANT, asked)
    sessions = SimpleNamespace(transaction=lambda: nullcontext(db))
    assert jobs._for_loaded(sessions, TENANT) == (1, [])
    row = db.scalars(select(models.ServiceInstance)).one()
    row.status = ServiceStatus.TERMINATED  # moved away, installed anew
    db.flush()
    assert pages._new_service(ctx, TENANT, asked) == made.id


def test_the_count_beside_the_switch_is_money_flows_shape() -> None:
    """Services imports no money flows, so the shape is written twice."""

    def shape(found: type) -> list[tuple[str, object]]:
        return [(one.name, one.default) for one in fields(found)]

    assert shape(unlinked_link._Count) == shape(WouldAsk)
