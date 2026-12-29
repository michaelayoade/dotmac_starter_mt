# ruff: noqa: F401, F811 - pytest fixtures imported from the sibling modules
"""An organisation's receipts, outbox, cursors and once-only records, as app_user."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta

import pytest
import sqlalchemy as sa
from dotmac_integration import (
    execution,
    held_calls,
    idempotency,
    poll_schedule,
    provisioning,
    retention,
    sealed_inputs,
)
from dotmac_integration.models import (
    TenantDeliveryAttempt,
    TenantInboxReceipt,
    TenantPollingCheckpoint,
)
from dotmac_integration.retry import Outcome, OutcomeStatus
from dotmac_kernel.settings_crypto import seal_secret
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from tests.test_integration_isolation import (
    INTEGRATION_VERSIONS,
    KERNEL_VERSIONS,
    REPO_ROOT,
    migrated_scratch,
)
from tests.test_integration_organisation_pg import (
    ENGINE_TABLES,
    _audit_wiring,
    _connection,
    _count,
    app,
    keys,
    organisations,
)


def _bound(app, tenant_id: uuid.UUID) -> tuple[uuid.UUID, uuid.UUID]:
    """A saved connection of this organisation and its binding."""
    with app(tenant_id) as db:
        installation = _connection(db, tenant_id)
        binding = db.scalar(
            text(
                "SELECT id FROM mod_intg.tenant_capability_bindings"
                " WHERE installation_id = :i"
            ),
            {"i": installation},
        )
        db.commit()
    return installation, binding


def _receive(db: Session, tenant_id, installation, binding, event="e1", body="a"):
    return execution.receive_verified(
        db,
        installation_id=installation,
        capability_binding_id=binding,
        provider_event_id=event,
        event_type="made.up",
        payload={"body": body},
        tenant_id=tenant_id,
    )


def _enqueue(db: Session, tenant_id, installation, key="k1", body="a"):
    return execution.enqueue_delivery(
        db,
        installation_id=installation,
        event_type="made.up",
        idempotency_key=key,
        payload={"body": body},
        tenant_id=tenant_id,
    )


def _everything(app, tenant_id) -> None:
    """One row in every engine table, written by the module's own functions."""
    installation, binding = _bound(app, tenant_id)
    with app(tenant_id) as db:
        _receive(db, tenant_id, installation, binding)
        _enqueue(db, tenant_id, installation)
        job = TenantPollingCheckpoint(
            tenant_id=tenant_id, capability_binding_id=binding, job_key="j"
        )
        db.add(job)
        db.flush()
        poll_schedule.record_poll_failure(
            db, checkpoint_id=job.id, error=ValueError("x"), tenant_id=tenant_id
        )
        db.add(
            held_calls.TenantHeldCall(
                tenant_id=tenant_id,
                installation_id=installation,
                capability_binding_id=binding,
                sealed_value=seal_secret(
                    "made up",
                    held_calls._context(installation, binding, tenant_id),
                ),
                received_at=datetime.now(UTC),
            )
        )
        for table, column, source in (
            (retention.TenantReceiptLegalHold, "receipt_id", TenantInboxReceipt),
            (retention.TenantDeliveryLegalHold, "delivery_id", TenantDeliveryAttempt),
        ):
            held = db.execute(
                sa.select(source.id).where(source.installation_id == installation)
            ).scalar_one()
            db.add(
                table(
                    tenant_id=tenant_id,
                    reason="made up",
                    policy_owner="made up",
                    placed_by="made up",
                    **{column: held},
                )
            )
        operation = provisioning.TenantProvisionOperation(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            installation_id=installation,
            capability_binding_id=binding,
            capability_id="made.up.v1",
            command_id=uuid.uuid4().hex,
            plan_hash="0" * 64,
        )
        db.add(operation)
        db.flush()
        step = provisioning.TenantProvisionStepAttempt(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            operation_id=operation.id,
            step_index=0,
            step_key="one",
            endpoint_code="made.up",
            depends_on_json=[],
            input_json={},
            idempotency_key="made-up",
        )
        db.add(step)
        db.flush()
        db.add(
            sealed_inputs.TenantProvisionStepSecret(
                tenant_id=tenant_id,
                operation_id=operation.id,
                step_id=step.id,
                step_key="one",
                name="admin",
                sealed_value=seal_secret(
                    "made up",
                    held_calls._context(installation, binding, tenant_id),
                ),
            )
        )
        db.commit()


@pytest.mark.parametrize("table", ENGINE_TABLES)
def test_only_the_organisation_sees_its_rows(app, organisations, table) -> None:
    mine, other = organisations
    _everything(app, mine)
    with app(mine) as db:
        assert _count(db, table) >= 1
    for tenant_id in (other, None):
        with app(tenant_id) as db:
            assert _count(db, table) == 0
    if table in (
        "tenant_polling_attempt_failures",
        "tenant_held_calls",
        "tenant_provision_step_secrets",
        "tenant_inbox_receipts",  # retention removes finished ones
    ):
        return  # the engine removes rows there
    with app(mine) as db, pytest.raises(DBAPIError, match="permission"):
        db.execute(sa.delete(sa.table(table, schema="mod_intg")))


def test_a_receipt_is_recorded_once_and_with_its_callers_save(
    app, organisations
) -> None:
    mine, other = organisations
    installation, binding = _bound(app, mine)
    with app(mine) as db:
        _receive(db, mine, installation, binding)
        db.rollback()
    with app(mine) as db:
        first, is_new = _receive(db, mine, installation, binding)
        assert is_new
        execution.claim_receipt(first)
        execution.record_receipt_outcome(first, Outcome(OutcomeStatus.SUCCEEDED))
        db.commit()
    with app(mine) as db:
        again, is_new = _receive(db, mine, installation, binding)
        assert not is_new and again.state == "processed"
        with pytest.raises(execution.ProviderEventIdentityCollision):
            _receive(db, mine, installation, binding, body="b")
    with app(other) as db, pytest.raises(DBAPIError):
        _receive(db, other, installation, binding, event="e2")


def test_a_delivery_is_queued_claimed_and_swept_in_its_own_organisation(
    app, organisations
) -> None:
    mine, other = organisations
    installation, _ = _bound(app, mine)
    with app(mine) as db:
        delivery, is_new = _enqueue(db, mine, installation)
        assert is_new and isinstance(delivery, TenantDeliveryAttempt)
        assert _enqueue(db, mine, installation) == (delivery, False)
        with pytest.raises(execution.DeliveryIdempotencyConflict):
            _enqueue(db, mine, installation, body="b")
        assert execution.claim_delivery(db, delivery)
        delivery_id = delivery.id
        db.commit()
    later = datetime.now(UTC) + timedelta(days=1)
    with app(other) as db:
        moved = execution.ambiguate_expired_delivery_leases(
            db, now=later, tenant_id=other
        )
        assert moved == []
    with app(mine) as db:
        moved = execution.ambiguate_expired_delivery_leases(
            db, now=later, tenant_id=mine
        )
        assert moved == [delivery_id]
        trail = db.scalar(
            text(
                "SELECT count(*) FROM audit_events WHERE action ="
                " 'integration.leases.released'"
            )
        )
        assert trail == 1
        db.commit()


def test_a_cursor_moves_only_from_the_version_it_was_read_at(
    app, organisations
) -> None:
    mine, _ = organisations
    _, binding = _bound(app, mine)
    with app(mine) as db:
        checkpoint = TenantPollingCheckpoint(
            tenant_id=mine, capability_binding_id=binding, job_key="j"
        )
        db.add(checkpoint)
        db.flush()
        execution.advance_checkpoint(
            db, checkpoint=checkpoint, cursor={"at": 1}, expected_version=1
        )
        with pytest.raises(execution.CheckpointConflict):
            execution.advance_checkpoint(
                db, checkpoint=checkpoint, cursor={"at": 2}, expected_version=1
            )


def test_each_organisation_has_its_own_once_only_record(app, organisations) -> None:
    mine, other = organisations
    key = uuid.uuid4().hex
    ran: list[uuid.UUID] = []

    def once(tenant_id):
        with app(tenant_id) as db:
            outcome = idempotency.run_effect_once(
                db,
                mechanism="delivery",
                key=key,
                operation=lambda _: ran.append(tenant_id) or {},
                tenant_id=tenant_id,
            )
            db.commit()
        return outcome.replayed

    assert [once(mine), once(mine), once(other)] == [False, True, False]
    assert ran == [mine, other]


def test_going_back_refuses_while_the_engine_holds_an_organisations_rows(
    app,
    organisations,
    migrated_scratch: tuple[str, str],
) -> None:
    from alembic.config import Config

    from alembic import command

    mine, _ = organisations
    _everything(app, mine)
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    cfg.set_main_option(
        "version_locations", f"{KERNEL_VERSIONS} {INTEGRATION_VERSIONS}"
    )
    os.environ["MIGRATION_DATABASE_URL"] = migrated_scratch[0]
    with pytest.raises(DBAPIError, match="ig_0024 downgrade refuses") as refused:
        command.downgrade(cfg, "ig_0022_organisations")
    message = str(refused.value.orig)
    assert all(table in message for table in ENGINE_TABLES)
    assert str(mine) not in message
    with app(mine) as db:
        assert _count(db, "tenant_delivery_attempts") >= 1


_FIXED = {
    "tenant_inbox_receipts": (
        "id",
        "tenant_id",
        "installation_id",
        "capability_binding_id",
        "provider_event_id",
        "event_type",
        "payload_digest",
        "verification_connector_key",
        "verification_manifest_digest",
        "verification_config_revision_id",
        "verification_config_digest",
        "verification_mode",
        "delivery_snapshot_json",
        "delivery_fingerprint",
        "delivery_idempotency_key",
        "received_at",
    ),
    "tenant_delivery_attempts": (
        "id",
        "tenant_id",
        "installation_id",
        "capability_binding_id",
        "event_type",
        "idempotency_key",
        "payload_digest",
        "created_at",
    ),
    "tenant_polling_checkpoints": (
        "id",
        "tenant_id",
        "capability_binding_id",
        "job_key",
        "created_at",
    ),
    "tenant_polling_attempt_failures": ("failure_code", "observed_at"),
    "tenant_held_calls": ("sealed_value", "received_at"),
}


@pytest.mark.parametrize(
    ("table", "column"),
    [(table, column) for table, columns in _FIXED.items() for column in columns],
)
def test_what_a_row_is_about_cannot_be_rewritten(
    app, organisations, table, column
) -> None:
    mine, _ = organisations
    with app(mine) as db, pytest.raises(DBAPIError, match="permission denied"):
        db.execute(text(f"UPDATE mod_intg.{table} SET {column} = {column}"))


@pytest.mark.parametrize("whose", ["the other organisation's", "nobody's"])
def test_a_delivery_takes_only_its_own_organisations_binding(
    app, organisations, whose
) -> None:
    mine, other = organisations
    installation, _ = _bound(app, mine)
    _, theirs = _bound(app, other)
    binding = theirs if whose == "the other organisation's" else uuid.uuid4()
    with app(mine) as db, pytest.raises(execution.ExecutionError, match="binding"):
        execution.enqueue_delivery(
            db,
            installation_id=installation,
            capability_binding_id=binding,
            event_type="made.up",
            idempotency_key=uuid.uuid4().hex,
            payload={},
            tenant_id=mine,
        )


def test_a_once_only_call_without_an_organisation_is_an_error(
    app, organisations
) -> None:
    with app(organisations[0]) as db, pytest.raises(ValueError, match="PLATFORM"):
        idempotency.run_effect_once(
            db,
            mechanism="made.up",
            key="k",
            operation=lambda db: {},
            tenant_id=None,
        )
