"""An ended service leaves its devices out until they come back. Not run."""

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_kernel.models import Base, Tenant
from dotmac_pon_access import events
from dotmac_pon_access.models import ALL_MODELS, SCHEMA, Ont
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


def test_only_an_ended_service_marks_its_device() -> None:
    engine = create_engine(
        "sqlite:///:memory:", execution_options={"schema_translate_map": {SCHEMA: None}}
    )
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, *(m.__table__ for m in ALL_MODELS)]
    )
    with Session(engine) as db:
        tenant = Tenant(slug=f"t-{uuid4().hex[:8]}", name="Network tenant")
        db.add(tenant)
        db.flush()
        device = Ont(
            tenant_id=tenant.id,
            serial_number="SERIAL0001",
            vendor_family="maker",
            state="assigned",
            service_subject_ref="service-1",
            admitted_at=datetime.now(UTC),
        )
        db.add(device)
        db.flush()

        def heard(status: str) -> None:
            events.service_status(
                SimpleNamespace(
                    tenant_id=tenant.id,
                    payload={"service_id": "service-1", "status": status},
                ),
                db,
            )

        heard("suspended")
        assert device.service_ended_at is None
        heard("terminated")
        first = device.service_ended_at
        assert first is not None
        heard("terminated")
        assert device.service_ended_at == first
    engine.dispose()
