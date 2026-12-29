"""A device swapped or taken off, as announced: the service follows, both are
kept in its history, and an old announcement changes nothing."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import dotmac_customers.models  # noqa: F401  the table a service points to
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Tenant
from dotmac_services import events, models, ports, running
from dotmac_services.contracts import CreateService
from dotmac_services.service import create_service
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

NOW = datetime(2026, 12, 27, tzinfo=UTC)


def test_a_swap_hands_the_old_device_over_once(monkeypatch) -> None:
    row = SimpleNamespace(status="active")
    said: list[tuple[str, str | None]] = []
    answers = [row, None]
    monkeypatch.setattr(events, "device_changed", lambda *a, **k: answers.pop(0))
    ports.bind_device_off(lambda db, service, old, new: said.append((old, new)))
    event = SimpleNamespace(
        tenant_id=uuid4(),
        payload={
            "service_ref": str(uuid4()),
            "old_serial_number": "AAAA0001",
            "new_serial_number": "AAAA0002",
        },
    )
    try:
        events.device_swapped(event, None)
        events.device_swapped(event, None)
    finally:
        ports.bind_device_off(None)
    assert said == [("AAAA0001", "AAAA0002")]


def test_an_announcement_naming_no_service_does_nothing(monkeypatch) -> None:
    monkeypatch.setattr(
        events, "device_changed", lambda *a, **k: (_ for _ in ()).throw(AssertionError)
    )
    events.device_taken_off(
        SimpleNamespace(tenant_id=uuid4(), payload={"serial_number": "AAAA0001"}), None
    )


def test_a_device_taken_off_and_given_again_is_named_again(monkeypatch) -> None:
    monkeypatch.setattr(running, "settle", lambda *a, **k: None)
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_services": None, "mod_customers": None}
        },
    )
    Tenant.__table__.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    tenant = uuid4()
    with Session(engine) as db:
        db.add(Tenant(id=tenant, slug="a", name="A"))
        db.flush()
        service = create_service(
            db,
            scope=TenantScope(tenant),
            command=CreateService("customer:1", "spec:fiber"),
        )

        def said(old: str, new: str | None, minute: int):
            return running.device_changed(
                db,
                tenant,
                service.id,
                old=old,
                new=new,
                actor_ref="system",
                now=NOW + timedelta(minutes=minute),
            )

        assert said("", "AAAA0001", 0) is not None
        assert said("", "AAAA0001", 1) is None  # heard twice in a row
        assert said("AAAA0001", None, 2) is not None
        assert said("", "AAAA0001", 3) is not None
        assert service.device_ref == "AAAA0001"
    engine.dispose()
