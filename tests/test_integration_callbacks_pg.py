# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""Provider callbacks and sending a failed message again, as app_user."""

from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest
from dotmac_integration import callbacks, connections, failed, tasks
from dotmac_integration.capability_registry import (
    _reset_capability_registry,
    install_capability_registry,
)
from dotmac_integration.conformance import FAKE_CAPABILITY, fake_capability_registry
from dotmac_integration.flows import CALLBACK_POINT, CallbackSpec
from dotmac_integration.manifest import module as integration_module
from dotmac_integration.models import (
    TenantCapabilityBinding,
    TenantConnectorInstallation,
    TenantDeliveryAttempt,
)
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.deps import get_db, require_tenant
from dotmac_kernel.modules import ModuleManifest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.test_integration_isolation import migrated_scratch  # noqa: F401
from tests.test_integration_organisation_ingress_pg import (
    _endpoint,
    _unit_of_work,
)
from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    _count,
    app,
    keys,
    organisations,
)


def _client(app, tenant_id, registry, monkeypatch) -> TestClient:
    monkeypatch.setattr(callbacks, "connector_registry", lambda: registry)
    web = FastAPI()
    web.include_router(callbacks.router)

    def _db():
        with app(tenant_id) as db:
            yield db
            db.commit()

    web.dependency_overrides[get_db] = _db
    web.dependency_overrides[require_tenant] = lambda: SimpleNamespace(id=tenant_id)
    return TestClient(web)


def test_a_call_is_answered_at_once_and_the_same_one_twice_counts_once(
    app, organisations, monkeypatch
):
    first, _ = organisations
    _, registry, address = _endpoint(app, first)
    client = _client(app, first, registry, monkeypatch)
    path = f"{callbacks.PREFIX}/{address.key}"
    assert client.post(path, content=b"made up").status_code == 200
    assert client.post(path, content=b"made up").status_code == 200
    with app(first) as db:
        assert _count(db, "tenant_inbox_receipts") == 0  # nothing checked yet

    applied = []
    made_up = ModuleManifest(
        code="made_up",
        version="1.0.0",
        dependencies=("integration",),
        contributions=(
            Contribution(
                CALLBACK_POINT,
                CallbackSpec(
                    code="made_up",
                    connector_key=next(iter(registry.keys)),
                    capability_id=FAKE_CAPABILITY,
                    apply=lambda db, record: applied.append(record.provider_event_id),
                ),
            ),
        ),
    )
    declared = ContributionRegistry([integration_module, made_up])
    install_contributions(declared)
    install_capability_registry(fake_capability_registry())
    monkeypatch.setattr(tasks, "connector_registry", lambda: registry)
    sessions = SimpleNamespace(transaction=_unit_of_work(app, first))
    try:
        tasks.receive_callbacks(sessions, None, SimpleNamespace(tenant_id=first))
    finally:
        _reset_capability_registry()
    assert applied == ["one"]


def test_an_unknown_address_and_a_body_too_large_are_refused(
    app, organisations, monkeypatch
):
    first, _ = organisations
    _, registry, _ = _endpoint(app, first)
    client = _client(app, first, registry, monkeypatch)
    assert (
        client.post(f"{callbacks.PREFIX}/{'0' * 48}", content=b"x").status_code >= 400
    )
    too_large = b"x" * (callbacks.MAX_HELD_BODY + 1)
    assert (
        client.post(f"{callbacks.PREFIX}/{'0' * 48}", content=too_large).status_code
        == 413
    )


@pytest.mark.parametrize(
    ("state", "confirmed", "sent"),
    [
        ("dead_letter", False, True),
        ("reconciliation_required", False, False),
        ("reconciliation_required", True, True),
        ("delivered", True, False),
    ],
)
def test_only_a_failed_message_is_sent_again(
    app, organisations, state, confirmed, sent
):
    first, _ = organisations
    _, _, address = _endpoint(app, first)
    message = uuid.uuid4()
    with app(first) as db:
        binding = db.execute(
            select(TenantCapabilityBinding).where(
                TenantCapabilityBinding.ingress_endpoint_key == address.key
            )
        ).scalar_one()
        db.add(
            TenantDeliveryAttempt(
                id=message,
                tenant_id=first,
                capability_binding_id=binding.id,
                idempotency_key=uuid.uuid4().hex,
                event_type="made.up",
                payload_json={},
                payload_digest="0" * 64,
                state=state,
                attempt_count=3,
            )
        )
        db.commit()
        installation_id = binding.installation_id
    with app(first) as db:
        installation = db.get(TenantConnectorInstallation, installation_id)
        try:
            failed.send_again(
                db,
                installation,
                kind="sent",
                row_id=message,
                actor_party_id=uuid.uuid4(),
                may_arrive_twice=confirmed,
            )
            db.commit()
        except connections.ConnectionRefused:
            db.rollback()
    with app(first) as db:
        found = db.get(TenantDeliveryAttempt, message)
        assert (found.state == "pending") is sent


def test_a_question_without_the_token_gets_nothing(app, organisations, monkeypatch):
    first, _ = organisations
    _, registry, address = _endpoint(app, first)
    client = _client(app, first, registry, monkeypatch)
    answered = client.get(f"{callbacks.PREFIX}/{address.key}?hub.challenge=12345")
    assert (answered.status_code, answered.content) == (404, b"")
