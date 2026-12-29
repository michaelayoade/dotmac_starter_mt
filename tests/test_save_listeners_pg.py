"""Database test of the listeners that tell services of what another module
saved: a device that changed hands, a new holder, a changed login. Each acts
once, in the same save, and not at all for a save that was undone."""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_network_access import logins
from dotmac_network_access.models import AccessLogin
from dotmac_pon_access.models import Ont
from dotmac_services import ports
from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance
from dotmac_subscriptions.models import SubscriptionContractVersion
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from app.example import service_wiring as wiring

TENANT = uuid.UUID(int=1)
SERVICE, OTHER_SERVICE = uuid.UUID(int=21), uuid.UUID(int=22)
LISTENERS = (
    ("after_flush", wiring._noticed),
    ("before_commit", wiring._follow_up),
    ("after_rollback", wiring._dropped),
)


@pytest.fixture
def db() -> Iterator[Session]:
    base = os.getenv("TEST_MIGRATION_DATABASE_URL") or os.getenv("TEST_DATABASE_URL")
    if not base:
        pytest.skip("PostgreSQL URL required")
    name = f"listeners_{uuid.uuid4().hex[:12]}"
    server = create_engine(base, isolation_level="AUTOCOMMIT")
    with server.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(f"{base.rpartition('/')[0]}/{name}")
    added = [
        (when, listener)
        for when, listener in LISTENERS
        if not event.contains(Session, when, listener)
    ]
    try:
        with engine.begin() as connection:
            for schema in sorted(
                {t.schema for t in Base.metadata.tables.values() if t.schema}
            ):
                connection.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{schema}"'))
            Base.metadata.create_all(connection)
        for when, listener in added:
            event.listen(Session, when, listener)
        with Session(engine) as session:
            # the rows under test stand alone: their parents are not made
            session.execute(text("SET session_replication_role = replica"))
            session.add(Tenant(id=TENANT, slug="a", name="A"))
            session.commit()
            yield session
    finally:
        for when, listener in added:
            event.remove(Session, when, listener)
        engine.dispose()
        with server.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
        server.dispose()


@pytest.fixture
def heard(monkeypatch: pytest.MonkeyPatch) -> list[tuple[Any, ...]]:
    said: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        wiring,
        "serve_device",
        lambda db, tenant, service, **k: said.append(
            (service, k["device_ref"], k["taken"])
        ),
    )
    return said


def _device(serial: str, service: uuid.UUID | None = None) -> Ont:
    return Ont(
        tenant_id=TENANT,
        serial_number=serial,
        vendor_family="test",
        device_kind="router",
        state="assigned",
        admitted_at=datetime.now(UTC),
        service_subject_ref=None if service is None else str(service),
    )


def test_a_device_given_is_said_once_and_not_after_an_undone_save(db, heard) -> None:
    device = _device("TEST-1")
    db.add(device)
    db.commit()
    assert heard == []
    device.service_subject_ref = str(SERVICE)
    db.flush()
    db.rollback()
    db.commit()
    assert heard == []
    device.service_subject_ref = str(SERVICE)
    db.commit()
    assert heard == [(SERVICE, "TEST-1", "TEST-1")]


def test_a_swap_names_the_new_device_and_a_removal_the_one_taken(db, heard) -> None:
    old, new = _device("TEST-1", SERVICE), _device("TEST-2")
    db.add_all((old, new))
    db.commit()
    heard.clear()
    old.service_subject_ref = None
    new.service_subject_ref = str(SERVICE)
    db.commit()
    assert heard == [(SERVICE, "TEST-2", "TEST-2")]
    heard.clear()
    new.service_subject_ref = str(OTHER_SERVICE)
    db.commit()
    assert sorted(heard, key=str) == sorted(
        [(OTHER_SERVICE, "TEST-2", "TEST-2"), (SERVICE, None, "TEST-2")], key=str
    )


def test_a_new_holder_is_said_in_the_same_save(db) -> None:
    told: list[str] = []
    ports.bind_holder_changed(lambda db, tenant, ref: told.append(ref))
    try:
        service = ServiceInstance(
            id=SERVICE,
            tenant_id=TENANT,
            customer_id=uuid.uuid4(),
            customer_reference="c",
            specification_reference="plan",
            status=ServiceStatus.ORDERED,
        )
        db.add(service)
        db.commit()
        service.label = "Renamed"
        db.commit()
        assert told == []
        service.customer_id = uuid.uuid4()
        db.commit()
        assert told == [str(SERVICE)]
    finally:
        ports.bind_holder_changed(None)


def test_a_login_is_told_when_what_signs_in_changes(db) -> None:
    told: list[str] = []
    logins.bind_login_changed(lambda db, tenant, ref: told.append(ref))
    try:
        login = AccessLogin(
            tenant_id=TENANT, service_ref=str(SERVICE), username="test-user"
        )
        db.add(login)
        db.commit()
        login.pending_note = "waiting"
        db.commit()
        assert told == [str(SERVICE)]
        login.username = "test-user-2"
        db.flush()
        db.rollback()
        db.commit()
        assert told == [str(SERVICE)]
    finally:
        logins.bind_login_changed(None)


def test_terms_are_marked_only_when_they_take_effect() -> None:
    """No save: the marking alone, over one unsaved version."""
    contract = uuid.uuid4()
    for state, expected in (("draft", set()), ("effective", {str(contract)})):
        row = SubscriptionContractVersion(
            tenant_id=TENANT, contract_id=contract, state=state
        )
        session = SimpleNamespace(new=(row,), dirty=(), info={})
        wiring._noticed(session, None)  # type: ignore[arg-type]
        found = session.info[wiring._AFTER_SAVE]
        assert {ref for what, _, ref, _ in found if what == "terms"} == expected
