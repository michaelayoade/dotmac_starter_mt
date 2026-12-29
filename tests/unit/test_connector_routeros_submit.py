"""The engine accepts the router connector's key reference, not a key."""

from __future__ import annotations

from datetime import date

import pytest

pytest.importorskip("dotmac_connector_routeros")

from dotmac_connector_routeros import RouterOsPlugin  # noqa: E402
from dotmac_connector_routeros.connection import parse_router  # noqa: E402
from dotmac_connector_routeros.errors import NotSent  # noqa: E402
from dotmac_connector_routeros.plugin import ROW_CHANGE_CAPABILITY  # noqa: E402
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
from dotmac_integration.spi import NetworkTarget, ProvisionStep  # noqa: E402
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

CONFIG = {
    "address": "192.0.2.10",
    "transport": "api",
    "username": "admin",
    "owner_mark": "owned",
}


@pytest.fixture(autouse=True)
def _may_send(monkeypatch):
    """The send gate has its own tests; here the engine is what is tested."""
    monkeypatch.setattr(equipment, "why_not", lambda *a: "")


def _submit(shared_key: object):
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
                capability_id=ROW_CHANGE_CAPABILITY,
                owner=CapabilityOwner(application="alpha", module="network"),
                summary="synthetic router change contract",
                schema_grace=SchemaGrace(
                    reason="the owning module publishes no schema yet",
                    retire_after=date(2099, 12, 31),
                    tracked_by="tests/unit/test_connector_routeros_submit.py",
                ),
            ),
        )
    )
    registry = fake_registry(plugins=[RouterOsPlugin()])
    step = {
        "operation": "row.ensure",
        "resource": "wireguard_peer",
        "key": "p",
        "values": {
            "interface": "wg1",
            "public-key": "peer-public",
            "allowed-address": "198.51.100.2/32",
            "preshared-key": shared_key,
        },
        "expect": "absent",
    }
    with Session(engine) as db:
        installation = create_draft(
            db, registry=registry, connector_key="routeros", name="one"
        )
        binding = add_binding(
            db, installation, registry=registry, capability_id=ROW_CHANGE_CAPABILITY
        )
        list_stored(db, installation, "router-password", "psk")
        put_config_revision(
            db,
            installation,
            registry=registry,
            config=CONFIG,
            network_targets=[NetworkTarget("192.0.2.0/24", "tcp", 8729, 8729)],
            secret_refs={"router_password": "router-password", "psk": "psk"},
        )
        enable(
            db,
            installation,
            registry=registry,
            secrets={"router_password": "x", "psk": "y"},
        )
        set_binding_enabled(db, installation, binding, registry=registry, enabled=True)
        return submit_provision_operation(
            db,
            capability_binding_id=binding.id,
            command_id="command-1",
            steps=(
                ProvisionStep(step_key="one", endpoint_code="row.ensure", input=step),
            ),
            registry=registry,
            contracts=contracts,
        )


def test_without_bound_targets_nothing_is_connected_to() -> None:
    """The engine validates without targets; a read or change still needs them."""
    unbound = dict(CONFIG)
    with pytest.raises(NotSent, match="target_refused"):
        parse_router(unbound, {"router_password": "invented"})
    assert parse_router(unbound, {"router_password": "invented"}, validating=True)


def test_a_key_reference_passes_the_engine() -> None:
    _operation, new = _submit({"secret_ref": "psk"})
    assert new


@pytest.mark.parametrize("shape", ["secret_ref", "secret"])
def test_a_name_the_connection_does_not_list_does_not(shape: str) -> None:
    with pytest.raises(SecretValueError):
        _submit({shape: "not-listed"})
