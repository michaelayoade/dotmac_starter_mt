"""A service shows the address it holds, gives it back when it ends, and only
running services are offered to hold one."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import dotmac_customers.models  # noqa: F401  the table a service points to
import pytest
from dotmac_kernel.models import Tenant
from dotmac_services import events, models, ports, running
from dotmac_services.contracts import CauseKind, CauseSource, ServiceStatus
from dotmac_services.holders import Holders
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()
NOW = datetime(2026, 12, 1, tzinfo=UTC)


class _Addresses:
    def __init__(self) -> None:
        self.released: list[uuid.UUID] = []
        self.address: str | None = "192.0.2.10"
        self.prefix: str | None = None

    def release(self, db, tenant_id, service_id, reason):
        self.released.append(service_id)

    def of_service(self, db, tenant_id, service_id):
        return self.address, self.prefix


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
    ports.bind_addresses(None)
    engine.dispose()


def _service(db: Session, label: str) -> models.ServiceInstance:
    row = models.ServiceInstance(
        tenant_id=TENANT,
        customer_reference=f"customer:{uuid.uuid4()}",
        specification_reference="spec",
        label=label,
        fixed_address="192.0.2.10",
    )
    db.add(row)
    db.flush()
    return row


def test_an_ended_service_gives_its_address_back_once(db: Session) -> None:
    held = _Addresses()
    ports.bind_addresses(held)
    row = _service(db, "Home")
    running.raise_cause(
        db,
        tenant_id=TENANT,
        service_id=row.id,
        kind=CauseKind.END,
        source=CauseSource.STAFF,
        source_ref="ended",
        actor_ref="person:1",
        now=NOW,
    )
    assert row.status == ServiceStatus.TERMINATED
    assert row.fixed_address is None
    running.settle(db, row, actor_ref="person:1", now=NOW)
    assert held.released == [row.id]


def test_holders_are_the_services_still_there(db: Session) -> None:
    home = _service(db, "Home")
    gone = _service(db, "Old")
    gone.status = ServiceStatus.TERMINATED
    db.flush()
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, can=lambda right: True)
    assert Holders().choices(ctx) == [(str(home.id), "Home")]
    ctx.can = lambda right: False
    assert Holders().choices(ctx) == []


def test_an_address_given_elsewhere_shows_and_is_told_at_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[uuid.UUID] = []
    monkeypatch.setattr(
        running, "replan", lambda db, tenant, service_id, **k: told.append(service_id)
    )
    held = _Addresses()
    ports.bind_addresses(held)
    row = _service(db, "Home")
    held.address, held.prefix = "192.0.2.20", "2001:db8:1::/56"
    said = SimpleNamespace(
        tenant_id=TENANT,
        payload={"aggregate_ref": f"subscription:{row.id}", "data": {}},
    )
    events.addresses_changed(said, db)
    assert (row.fixed_address, row.delegated_range) == (held.address, held.prefix)
    events.addresses_changed(said, db)
    assert told == [row.id]


def test_address_events_missed_while_off_are_asked_again_by_the_run() -> None:
    from dotmac_services.manifest import module_with_network

    said = {
        spec.event_type: spec.after_absence
        for spec in module_with_network.event_handlers
        if spec.event_type.startswith("ipam.")
    }
    assert len(said) == 4 and set(said.values()) == {"run_services"}
