# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""An organisation's dispatch, as app_user."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_integration import dispatch, engine_context
from dotmac_integration.conformance import (
    FAKE_CAPABILITY,
    FakePlugin,
    fake_capability_registry,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.execution import LostClaim, enqueue_delivery
from dotmac_integration.models import (
    TenantCapabilityBinding,
    TenantConnectorInstallation,
    TenantDeliveryAttempt,
)
from dotmac_integration.policy import ExecutionPolicy
from dotmac_integration.retry import Outcome, OutcomeStatus

from tests.test_integration_isolation import migrated_scratch  # noqa: F401
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    app,
    keys,
    organisations,
)


@pytest.fixture(autouse=True)
def _as_a_task():
    """These call the engine's steps directly, as its tasks do."""
    with engine_context.running_in_task():
        yield


def _queued(app, tenant_id, count=1):
    """An enabled connection with `count` deliveries waiting."""
    plugin = FakePlugin()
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
        ids = []
        for n in range(count):
            delivery, _ = enqueue_delivery(
                db,
                installation_id=installation.id,
                capability_binding_id=binding.id,
                event_type="made.up",
                idempotency_key=f"k{n}",
                payload={"n": n},
                registry=fake_capability_registry(),
                tenant_id=tenant_id,
            )
            ids.append(delivery.id)
        db.commit()
    return ConnectorRegistry((plugin,)), ids


def _prepare(app, tenant_id, delivery_id, registry, **options):
    with app(tenant_id) as db:
        row = db.get(TenantDeliveryAttempt, delivery_id)
        prepared = dispatch.prepare(db, row, registry=registry, **options)
        db.commit()
    return prepared


def test_an_organisations_delivery_is_dispatched_and_settled(app, organisations):
    first, second = organisations
    registry, (delivery_id,) = _queued(app, first)
    prepared = _prepare(app, first, delivery_id, registry)
    assert prepared.tenant_id == first
    outcome = dispatch.invoke(prepared, registry=registry)
    with app(second) as db:
        assert db.get(TenantDeliveryAttempt, delivery_id) is None
    with app(first) as db:
        row = db.get(TenantDeliveryAttempt, delivery_id)
        dispatch.settle(
            db,
            row,
            outcome,
            prepared=prepared,
            registry=fake_capability_registry(),
        )
        assert row.state == "delivered", (row.state, row.error_code)
        db.commit()


def test_a_throttle_delays_only_the_same_connections_deliveries(app, organisations):
    first, second = organisations
    registry, ids = _queued(app, first, 2)
    _, others = _queued(app, second, 1)
    prepared = _prepare(app, first, ids[0], registry)
    with app(first) as db:
        row = db.get(TenantDeliveryAttempt, ids[0])
        dispatch.settle(
            db,
            row,
            Outcome(
                status=OutcomeStatus.RETRYABLE,
                retry_after_seconds=600,
                provider_status_code=429,
            ),
            prepared=prepared,
        )
        db.commit()
    soon = datetime.now(UTC) + timedelta(seconds=300)
    with app(first) as db:
        assert db.get(TenantDeliveryAttempt, ids[1]).next_attempt_at > soon
    with app(second) as db:
        assert db.get(TenantDeliveryAttempt, others[0]).next_attempt_at < soon


def test_the_ceiling_counts_the_organisations_own_deliveries(app, organisations):
    first, _ = organisations
    registry, ids = _queued(app, first, 2)
    policy = ExecutionPolicy(max_in_flight_per_installation=1)
    assert _prepare(app, first, ids[0], registry, policy=policy) is not None
    with pytest.raises(dispatch.DispatchNotAdmitted):
        _prepare(app, first, ids[1], registry, policy=policy)


def test_a_settle_from_the_other_side_writes_nothing(app, organisations):
    first, second = organisations
    registry, (delivery_id,) = _queued(app, first)
    prepared = _prepare(app, first, delivery_id, registry)
    with app(first) as db:
        row = db.get(TenantDeliveryAttempt, delivery_id)
        with pytest.raises(LostClaim):
            dispatch.settle(
                db,
                row,
                Outcome(status=OutcomeStatus.RETRYABLE),
                prepared=replace(prepared, tenant_id=second),
            )
        assert row.state == "in_flight"
