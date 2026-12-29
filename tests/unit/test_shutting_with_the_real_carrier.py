"""With equipment control off, the integrator's own carrier and engine queue the
shut and refuse the opening and a Wi-Fi change."""

from __future__ import annotations

from datetime import date
from uuid import uuid4

import pytest

pytest.importorskip("dotmac_connector_genieacs")

from dotmac_connector_genieacs import DEVICE_CHANGE_CAPABILITY, PLUGIN  # noqa: E402
from dotmac_integration import (  # noqa: E402
    CapabilityContract,
    CapabilityOwner,
    CapabilityRegistry,
    SchemaGrace,
    device_carrier,
)
from dotmac_integration import module as integration_module  # noqa: E402
from dotmac_integration.conformance import fake_registry  # noqa: E402
from dotmac_integration.lifecycle import (  # noqa: E402
    add_binding,
    create_draft,
    enable,
    put_config_revision,
    set_binding_enabled,
)
from dotmac_integration.models import (  # noqa: E402
    TenantCapabilityBinding,
    TenantConnectorConfigRevision,
    TenantConnectorInstallation,
    TenantConnectorSecret,
)
from dotmac_integration.provisioning import (  # noqa: E402
    TenantProvisionOperation,
    TenantProvisionStepAttempt,
)
from dotmac_kernel.audit import AuditEvent  # noqa: E402
from dotmac_kernel.audit_actions import (  # noqa: E402
    AuditActionRegistry,
    install_audit_actions,
)
from dotmac_kernel.models import Base, Tenant  # noqa: E402
from dotmac_network_control import desired, sending  # noqa: E402
from dotmac_network_control.models import (  # noqa: E402
    TENANT_TABLES as DEVICE_MODELS,
)
from dotmac_network_control.models import (  # noqa: E402
    DeviceSection,
    SendPolicy,
)
from sqlalchemy import create_engine, func, select  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from tests.record_app_key import record_app_key
from tests.unit.test_device_changes import (  # noqa: E402
    ACS_ANSWER,
    NOW,
    Carrier,
    _outside,
    _paths,
    held,
    opener,
    planned,
)
from tests.unit.test_shutting_reaches_the_device import (  # noqa: E402
    _OPENED,
    off,
)

__all__ = ["held", "off"]


@pytest.fixture
def both(monkeypatch):
    install_audit_actions(AuditActionRegistry.from_manifests([integration_module]))
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {"mod_netctrl": None, "mod_intg": None}
        },
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            *(m.__table__ for m in (*DEVICE_MODELS, SendPolicy)),
            *(
                m.__table__
                for m in (
                    TenantConnectorInstallation,
                    TenantConnectorSecret,
                    TenantConnectorConfigRevision,
                    TenantCapabilityBinding,
                    TenantProvisionOperation,
                    TenantProvisionStepAttempt,
                    AuditEvent,
                )
            ),
        ],
    )
    contracts = CapabilityRegistry(
        (
            CapabilityContract(
                capability_id=DEVICE_CHANGE_CAPABILITY,
                owner=CapabilityOwner(application="alpha", module="network"),
                summary="synthetic device change contract",
                schema_grace=SchemaGrace(
                    reason="the owning module publishes no schema yet",
                    retire_after=date(2099, 12, 31),
                    tracked_by="tests/unit/test_shutting_with_the_real_carrier.py",
                ),
            ),
        )
    )
    registry = fake_registry(plugins=[PLUGIN])
    monkeypatch.setattr(device_carrier, "connector_registry", lambda: registry)
    monkeypatch.setattr(device_carrier, "capability_registry", lambda: contracts)
    record_app_key(engine)
    with Session(engine, expire_on_commit=False) as session:
        yield session, registry


class Real(Carrier):
    """The made-up device answers the reads; sending is the integrator's own."""

    def send(self, *args, **more):
        return device_carrier.IntegratorCarrier().send(*args, **more)


def _connection(db, registry, tenant):
    installation = create_draft(
        db, registry=registry, connector_key="genieacs", name="acs", tenant_id=tenant
    )
    binding = add_binding(
        db, installation, registry=registry, capability_id=DEVICE_CHANGE_CAPABILITY
    )
    put_config_revision(
        db,
        installation,
        registry=registry,
        config={"address": "192.0.2.10", "port": 7557, "tls": False},
        secret_refs={},
    )
    enable(db, installation, registry=registry, secrets={})
    set_binding_enabled(db, installation, binding, registry=registry, enabled=True)


def _queued(db):
    return db.scalar(select(func.count()).select_from(TenantProvisionOperation))


def test_the_real_engine_takes_the_shut_and_nothing_else(both, held, off):
    db, registry = both
    tenant, ask = _outside(db, held)
    _connection(db, registry, tenant)
    carrier = Real(ACS_ANSWER)
    held["remote_access_parameters"] = _paths("Example.SSID")
    desired.carry_remote_access(db, opened=True, **ask)
    part = db.scalar(select(DeviceSection).where(DeviceSection.tenant_id == tenant))
    opening = planned(db, tenant, part.id, carrier)
    wifi = device_carrier.IntegratorCarrier()
    for key, path in (
        (f"device-change:{opening}", "Example.SSID"),
        (f"device-change:{uuid4()}", "Example.Wifi"),
    ):
        with pytest.raises(ValueError, match="ProvisionUnavailable"):
            wifi.send(
                db,
                tenant,
                "acs",
                DEVICE_CHANGE_CAPABILITY,
                "parameters.set",
                {
                    "device": "made-up-id",
                    "expect": {},
                    "set": [{"path": path, "value": "new-name", "type": "xsd:string"}],
                },
                key,
            )
    assert _queued(db) == 0
    carrier.answer = _OPENED
    desired.carry_remote_access(db, opened=False, **ask)
    desired.run_devices(opener(db), carrier, tenant, NOW, closing_only=True)
    assert _queued(db) == 1


@pytest.mark.parametrize(
    ("mode", "said"),
    [("nothing", sending.SHOWN_ONLY), ("back", sending.PUTTING_BACK), ("all", "")],
)
def test_the_connection_says_why_it_cannot_be_shut(both, held, mode, said):
    db, _ = both
    tenant, _ask = _outside(db, held)
    found = sending.policy(db, tenant, "acs")
    found.mode = mode
    db.flush()
    access = db.scalar(select(desired.DeviceAccess))
    assert sending.refuses_shutting(db, access) == said
