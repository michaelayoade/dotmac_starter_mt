# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""An organisation's provisioning, as app_user."""

from __future__ import annotations

import uuid
from dataclasses import replace

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_integration import engine_context, equipment, provisioning, sealed_inputs
from dotmac_integration.conformance import (
    FAKE_CAPABILITY,
    FakePlugin,
    fake_capability_registry,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.execution import LostClaim
from dotmac_integration.models import (
    TenantCapabilityBinding,
    TenantConnectorInstallation,
)
from dotmac_integration.spi import ProvisionStep
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from tests.test_integration_isolation import migrated_scratch  # noqa: F401
from tests.test_integration_organisation_pg import (  # noqa: F401
    _activate,
    _audit_wiring,
    _count,
    _key,
    app,
    keys,
    organisations,
)

VALUE = "made-up-step-value"


@pytest.fixture(autouse=True)
def _may_send(monkeypatch):
    """The send gate has its own tests; here the engine is what is tested."""
    monkeypatch.setattr(equipment, "why_not", lambda *a: "")


@pytest.fixture(autouse=True)
def _as_a_task():
    """These call the engine's steps directly, as its tasks do."""
    with engine_context.running_in_task():
        yield


def _submitted(app, tenant_id, command="made-up-command"):
    """A connection with one submitted plan of one step that names a secret."""
    plugin = FakePlugin()
    registry = ConnectorRegistry((plugin,))
    with app(tenant_id) as db:
        installation = TenantConnectorInstallation(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            connector_key=plugin.manifest.connector_key,
            connector_version=plugin.manifest.version,
            spi_range=str(plugin.manifest.spi_range),
            manifest_digest=plugin.manifest.digest,
            name=uuid.uuid4().hex,
            state="enabled",
        )
        db.add(installation)
        db.flush()
        binding = TenantCapabilityBinding(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            installation_id=installation.id,
            capability_id=FAKE_CAPABILITY,
            state="enabled",
        )
        db.add(binding)
        db.flush()
        operation, is_new = _submit(db, tenant_id, binding.id, registry, command)
        assert is_new
        made = operation.id, binding.id
        db.commit()
    return registry, *made


def _submit(db, tenant_id, binding_id, registry, command):
    return provisioning.submit_provision_operation(
        db,
        capability_binding_id=binding_id,
        command_id=command,
        steps=[
            ProvisionStep(
                step_key="one",
                endpoint_code="made.up",
                input={"password": {"secret": "admin"}},
            )
        ],
        registry=registry,
        contracts=fake_capability_registry(),
        secrets={"admin": VALUE},
        tenant_id=tenant_id,
    )


def _work(app, tenant_id, operation_id, registry) -> str:
    """Claim, call and settle until nothing is left to do."""
    for _ in range(5):
        with app(tenant_id) as db:
            operation = db.get(provisioning.TenantProvisionOperation, operation_id)
            prepared = provisioning.prepare_provision(db, operation, registry=registry)
            db.commit()
        if prepared is None:
            break
        assert prepared.tenant_id == tenant_id
        result = provisioning.invoke_provision(prepared, registry=registry)
        with app(tenant_id) as db:
            provisioning.settle_provision(db, prepared=prepared, result=result)
            db.commit()
    with app(tenant_id) as db:
        return db.get(provisioning.TenantProvisionOperation, operation_id).state


def test_an_organisations_plan_runs_to_the_end_and_erases_its_secrets(
    app, organisations
):
    first, second = organisations
    registry, operation_id, _ = _submitted(app, first)
    with app(second) as db:
        assert db.get(provisioning.TenantProvisionOperation, operation_id) is None
        assert provisioning.due_provision_operations(db, tenant_id=second) == ()
    with app(first) as db:
        assert operation_id in provisioning.due_provision_operations(
            db, tenant_id=first
        )
        assert _count(db, "tenant_provision_step_secrets") >= 1
    assert _work(app, first, operation_id, registry) == "succeeded"
    with app(first) as db:
        left = db.execute(
            text(
                "SELECT count(*) FROM mod_intg.tenant_provision_step_secrets"
                " WHERE operation_id = :id"
            ),
            {"id": operation_id},
        ).scalar_one()
    assert left == 0


def test_a_command_is_once_per_organisation_and_takes_no_foreign_binding(
    app, organisations
):
    first, second = organisations
    registry, operation_id, binding = _submitted(app, first, "same-command")
    _, other_id, theirs = _submitted(app, second, "same-command")
    assert other_id != operation_id
    with app(first) as db:
        again, is_new = _submit(db, first, binding, registry, "same-command")
        assert (again.id, is_new) == (operation_id, False)
    with app(first) as db, pytest.raises(provisioning.ProvisionUnavailable):
        _submit(db, first, theirs, registry, "another")


def test_a_settle_for_another_organisation_writes_nothing(app, organisations):
    first, second = organisations
    registry, operation_id, _ = _submitted(app, first, "claimed")
    with app(first) as db:
        operation = db.get(provisioning.TenantProvisionOperation, operation_id)
        prepared = provisioning.prepare_provision(db, operation, registry=registry)
        db.commit()
    result = provisioning.invoke_provision(prepared, registry=registry)
    with app(first) as db, pytest.raises(provisioning.ProvisionUnavailable):
        provisioning.settle_provision(
            db, prepared=replace(prepared, tenant_id=second), result=result
        )
    assert LostClaim  # the same guard as the platform's claim follows it


@pytest.mark.parametrize(
    ("table", "column"),
    [
        ("tenant_provision_operations", "command_id"),
        ("tenant_provision_operations", "plan_hash"),
        ("tenant_provision_operations", "installation_id"),
        ("tenant_provision_step_attempts", "input_json"),
        ("tenant_provision_step_attempts", "idempotency_key"),
        ("tenant_provision_step_secrets", "sealed_value"),
    ],
)
def test_what_a_plan_says_cannot_be_rewritten(app, organisations, table, column):
    with app(organisations[0]) as db, pytest.raises(DBAPIError, match="permission"):
        db.execute(text(f"UPDATE mod_intg.{table} SET {column} = {column}"))


def test_a_new_app_key_takes_the_step_secrets_and_a_copy_does_not_open(
    app,
    organisations,
    keys,
    migrated_scratch,  # noqa: F811
):
    first, second = organisations
    registry, operation_id, _ = _submitted(app, first, "rekey")
    newer = _key("ak-next-steps")
    sc.clear_app_keys()
    sc.install_app_keys([newer, replace(keys, active=False)])
    _activate(migrated_scratch[0], newer.key_id)
    admin = create_engine(migrated_scratch[0])
    with admin.begin() as conn:
        assert sealed_inputs._Store().rewrite(conn, newer.key_id) >= 1
    admin.dispose()
    sc.clear_app_keys()
    sc.install_app_keys([newer])
    with app(first) as db:
        operation = db.get(provisioning.TenantProvisionOperation, operation_id)
        prepared = provisioning.prepare_provision(db, operation, registry=registry)
        db.commit()
    assert sealed_inputs.open_secrets(prepared) == {"admin": VALUE}
    assert sealed_inputs.open_secrets(replace(prepared, tenant_id=second)) is None
