"""The engine accepts the ACS connector's password reference, not a password."""

from __future__ import annotations

from datetime import date

import pytest

pytest.importorskip("dotmac_connector_genieacs")

from dotmac_connector_genieacs import DEVICE_CHANGE_CAPABILITY, PLUGIN  # noqa: E402
from dotmac_integration import (  # noqa: E402
    CapabilityBinding,
    CapabilityContract,
    CapabilityOwner,
    CapabilityRegistry,
    ConnectorConfigRevision,
    ConnectorInstallation,
    SchemaGrace,
    equipment,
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
from dotmac_integration.provisioning import (  # noqa: E402
    ProvisionOperation,
    ProvisionStepAttempt,
    submit_provision_operation,
)
from dotmac_integration.sealed_store import ConnectorSecret  # noqa: E402
from dotmac_integration.secret_refs import SecretValueError  # noqa: E402
from dotmac_integration.spi import ProvisionStep  # noqa: E402
from dotmac_kernel.audit_actions import (  # noqa: E402
    AuditActionRegistry,
    install_audit_actions,
)
from dotmac_kernel.models_platform import (  # noqa: E402
    PlatformAdmin,
    PlatformAuditEvent,
)
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import Session  # noqa: E402

from tests.integration_secret_rows import list_stored  # noqa: E402
from tests.record_app_key import record_app_key

KEY = (
    "InternetGatewayDevice.LANDevice.1.WLANConfiguration.1"
    ".PreSharedKey.1.PreSharedKey"
)


LOGIN = "InternetGatewayDevice.WANDevice.1.WANPPPConnection.1.Password"


@pytest.fixture(autouse=True)
def _may_send(monkeypatch):
    """The send gate has its own tests; here the engine is what is tested."""
    monkeypatch.setattr(equipment, "why_not", lambda *a: "")


def _submit(body: dict[str, object]):
    install_audit_actions(AuditActionRegistry.from_manifests([integration_module]))
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_intg": None}},
    )
    for model in (
        ConnectorInstallation,
        ConnectorSecret,
        ConnectorConfigRevision,
        CapabilityBinding,
        ProvisionOperation,
        ProvisionStepAttempt,
        PlatformAdmin,
        PlatformAuditEvent,
    ):
        model.__table__.create(engine)
    contracts = CapabilityRegistry(
        (
            CapabilityContract(
                capability_id=DEVICE_CHANGE_CAPABILITY,
                owner=CapabilityOwner(application="alpha", module="network"),
                summary="synthetic device change contract",
                schema_grace=SchemaGrace(
                    reason="the owning module publishes no schema yet",
                    retire_after=date(2099, 12, 31),
                    tracked_by="tests/unit/test_connector_genieacs_submit.py",
                ),
            ),
        )
    )
    registry = fake_registry(plugins=[PLUGIN])
    record_app_key(engine)
    with Session(engine) as db:
        installation = create_draft(
            db, registry=registry, connector_key="genieacs", name="one"
        )
        binding = add_binding(
            db,
            installation,
            registry=registry,
            capability_id=DEVICE_CHANGE_CAPABILITY,
        )
        list_stored(db, installation, "wifi-key")
        put_config_revision(
            db,
            installation,
            registry=registry,
            config={"address": "192.0.2.10", "port": 7557, "tls": False},
            secret_refs={"wifi_key": "wifi-key"},
        )
        enable(db, installation, registry=registry, secrets={"wifi_key": "x"})
        set_binding_enabled(db, installation, binding, registry=registry, enabled=True)
        return submit_provision_operation(
            db,
            capability_binding_id=binding.id,
            command_id="command-1",
            steps=(
                ProvisionStep(
                    step_key="one",
                    endpoint_code="parameters.set",
                    input={"operation": "parameters.set", "device": "unit-1", **body},
                ),
            ),
            registry=registry,
            contracts=contracts,
        )


def test_a_password_reference_passes_the_engine() -> None:
    reference = {"path": KEY, "secret_ref": "wifi_key", "type": "xsd:string"}
    _operation, new = _submit({"expect": {}, "set_by_ref": [reference]})
    assert new


@pytest.mark.parametrize("path", [LOGIN, KEY])
@pytest.mark.parametrize("place", ["set", "expect"])
def test_a_named_password_never_passes_the_engine(place: str, path: str) -> None:
    value = {"value": "planted", "type": "xsd:string"} if place == "set" else "planted"
    with pytest.raises(SecretValueError):
        _submit({"expect": {}, "set_by_ref": [], place: {path: value}})
