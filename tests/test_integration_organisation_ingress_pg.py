# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""An organisation's incoming calls, as app_user."""

from __future__ import annotations

import secrets
import uuid
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import dotmac_kernel.settings_crypto as sc
import pytest
from dotmac_integration import held_calls, jobs
from dotmac_integration.capability_registry import (
    _reset_capability_registry,
    install_capability_registry,
)
from dotmac_integration.conformance import (
    FAKE_CAPABILITY,
    FakePlugin,
    fake_capability_registry,
)
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.execution import payload_digest
from dotmac_integration.ingress import (
    EndpointAddress,
    IngressCode,
    answer_challenge,
    receive,
)
from dotmac_integration.models import (
    TenantCapabilityBinding,
    TenantConnectorConfigRevision,
    TenantConnectorInstallation,
)
from dotmac_integration.spi import InboundEvent, IngressRequest
from sqlalchemy import create_engine, text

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

RANGE = [
    {"cidr": "192.0.2.0/24", "protocol": "tcp", "first_port": 443, "last_port": 443}
]


def _endpoint(app, tenant_id, ranges=None):
    """A saved, enabled connection with a minted endpoint."""
    event = InboundEvent(provider_event_id="one", event_type="made.up", payload={})
    plugin = FakePlugin(inbound=(event,))
    key = secrets.token_hex(24)
    snapshot = {"config": {}, "secret_refs": {}, "schema_version": "1"}
    if ranges:
        snapshot["network_targets"] = ranges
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
        revision = TenantConnectorConfigRevision(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            installation_id=installation.id,
            revision=1,
            schema_version="1",
            config_json={},
            secret_refs={},
            network_targets_json=ranges,
            config_digest=payload_digest(snapshot),
        )
        db.add(revision)
        db.flush()
        installation.current_config_revision_id = revision.id
        db.add(
            TenantCapabilityBinding(
                id=uuid.uuid4(),
                tenant_id=tenant_id,
                installation_id=installation.id,
                capability_id=FAKE_CAPABILITY,
                state="enabled",
                ingress_endpoint_key=key,
            )
        )
        db.commit()
    return plugin, ConnectorRegistry((plugin,)), EndpointAddress(key)


def _unit_of_work(app, tenant_id):
    @contextmanager
    def unit():
        with app(tenant_id) as db:
            yield db
            db.commit()

    return unit


def _call() -> IngressRequest:
    return IngressRequest(raw_body=b"made up", headers={}, params={})


def _receive(app, session_of, address, registry, **options):
    return receive(
        _unit_of_work(app, session_of),
        endpoint=address,
        request=_call(),
        registry=registry,
        capabilities=fake_capability_registry(),
        **options,
    )


def _hold(app, tenant_id, address, registry, **options):
    return held_calls.hold_call(
        _unit_of_work(app, tenant_id),
        endpoint=address,
        request=_call(),
        registry=registry,
        tenant_id=tenant_id,
        **options,
    )


@pytest.mark.parametrize("ranges", [None, RANGE], ids=["no ranges", "with ranges"])
def test_a_call_is_recorded_for_the_endpoints_organisation(app, organisations, ranges):
    first, _ = organisations
    _, registry, address = _endpoint(app, first, ranges)
    outcome = _receive(app, first, address, registry, tenant_id=first)
    assert (outcome.code, outcome.recorded) == (IngressCode.ACCEPTED, 1)


def test_an_endpoint_answers_nobody_elses_organisation(app, organisations):
    first, second = organisations
    plugin, registry, address = _endpoint(app, first)
    other = _receive(app, second, address, registry, tenant_id=second)
    assert other.code is IngressCode.ENDPOINT_UNKNOWN
    # Without an organisation it is the platform's lookup, which this login
    # may not make at all.
    unnamed = _receive(app, first, address, registry)
    assert unnamed.code is IngressCode.ENDPOINT_LOOKUP_FAILED
    answered = answer_challenge(
        _unit_of_work(app, second),
        endpoint=address,
        request=_call(),
        registry=registry,
        tenant_id=second,
    )
    assert answered.code is IngressCode.ENDPOINT_UNKNOWN
    assert plugin.verified == []


def test_the_organisations_job_clears_only_its_own_held_calls(
    app, organisations, monkeypatch
):
    first, second = organisations
    _, registry, mine = _endpoint(app, first)
    _, _, theirs = _endpoint(app, second)
    assert _hold(app, first, mine, registry).code is IngressCode.HELD
    assert _hold(app, second, theirs, registry).code is IngressCode.HELD
    with app(second) as db:
        assert _count(db, "tenant_held_calls") == 1

    class _Sessions:
        transaction = staticmethod(_unit_of_work(app, first))

    class _Context:
        tenant_id = first

    monkeypatch.setattr(jobs, "connector_registry", lambda: registry)
    install_capability_registry(fake_capability_registry())
    try:
        done = jobs.clear_organisation_held_calls(_Sessions(), None, _Context())
    finally:
        _reset_capability_registry()
    assert done.counters["accepted"] == 1, done.detail
    with app(first) as db:
        assert _count(db, "tenant_held_calls") == 0
        assert _count(db, "tenant_inbox_receipts") >= 1
    with app(second) as db:
        assert _count(db, "tenant_held_calls") == 1


def test_an_old_held_call_is_removed_and_noted_in_the_organisations_trail(
    app, organisations
):
    first, second = organisations
    _, registry, address = _endpoint(app, first)
    _hold(app, first, address, registry)
    later = datetime.now(UTC) + timedelta(
        hours=held_calls.KEEP_HOURS.default, minutes=1
    )
    run = held_calls.process_held_calls(
        _unit_of_work(app, first), registry=registry, now=later, tenant_id=first
    )
    assert run.expired >= 1
    with app(first) as db:
        assert db.execute(
            text(
                "SELECT count(*) FROM audit_events"
                " WHERE action = 'integration.held_call.expired'"
            )
        ).scalar_one()


def test_a_copied_call_does_not_open_and_a_new_key_takes_it_along(
    app,
    organisations,
    keys,
    migrated_scratch,  # noqa: F811
):
    first, second = organisations
    _, registry, mine = _endpoint(app, first)
    _, _, theirs = _endpoint(app, second)
    _hold(app, first, mine, registry)
    _hold(app, second, theirs, registry)
    with app(first) as db:
        sealed = db.execute(
            text("SELECT sealed_value FROM mod_intg.tenant_held_calls LIMIT 1")
        ).scalar_one()
        ids = db.execute(
            text(
                "SELECT installation_id, capability_binding_id"
                " FROM mod_intg.tenant_held_calls LIMIT 1"
            )
        ).one()
    with pytest.raises(sc.SealedValueError):
        sc.open_secret(sealed, held_calls._context(ids[0], ids[1], second))
    newer = _key("ak-next-held")
    sc.clear_app_keys()
    sc.install_app_keys([newer, replace(keys, active=False)])
    _activate(migrated_scratch[0], newer.key_id)
    admin = create_engine(migrated_scratch[0])
    with admin.begin() as conn:
        assert held_calls._Store().rewrite(conn, newer.key_id) >= 2
    admin.dispose()
    sc.clear_app_keys()
    sc.install_app_keys([newer])
    with app(first) as db:
        value = db.execute(
            text("SELECT sealed_value FROM mod_intg.tenant_held_calls LIMIT 1")
        ).scalar_one()
    assert sc.open_secret(value, held_calls._context(ids[0], ids[1], first))
