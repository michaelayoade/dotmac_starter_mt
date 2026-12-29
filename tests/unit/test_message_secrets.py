"""A one-time link is not left in storage, nor sent after it stops working."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet
from dotmac_kernel import settings_crypto
from dotmac_kernel.delivery_dispatch import (
    DispatchWithdrawn,
    create_dispatch,
    expire_secrets,
    load_for_sending,
    require_secret_key,
    settle_dispatch,
)
from dotmac_kernel.delivery_models import CommunicationDispatch


def _queue(db, tenant_id: uuid.UUID, until: datetime) -> uuid.UUID:
    return create_dispatch(
        db,
        tenant_id,
        idempotency_key=str(uuid.uuid4()),
        on_conflict="return_existing",
        channel="email",
        category="account.link",
        address="someone@example.com",
        subject="Sign in",
        text="https://example.com/link/made-up",
        template_provenance="test:link",
        secret_until=until,
    ).dispatch_id


def test_the_text_goes_as_soon_as_it_is_sent(db, tenant_row) -> None:
    later = datetime.now(UTC) + timedelta(hours=1)
    dispatch_id = _queue(db, tenant_row.id, later)

    settle_dispatch(db, tenant_row.id, dispatch_id, "sent")

    row = db.get(CommunicationDispatch, dispatch_id)
    db.refresh(row)
    assert row.text_body is None
    assert row.address is None
    assert row.redacted_at is not None


def test_a_link_that_has_stopped_working_is_neither_sent_nor_kept(
    db, tenant_row
) -> None:
    dispatch_id = _queue(db, tenant_row.id, datetime.now(UTC) - timedelta(seconds=1))

    with pytest.raises(DispatchWithdrawn):
        load_for_sending(db, tenant_row.id, dispatch_id)

    assert expire_secrets(db, tenant_row.id) == 1


def test_the_secret_part_is_stored_sealed_and_put_in_to_send(
    db, tenant_row, monkeypatch
) -> None:
    monkeypatch.setenv(settings_crypto.KEY_ENV_VAR, Fernet.generate_key().decode())
    dispatch_id = create_dispatch(
        db,
        tenant_row.id,
        idempotency_key=str(uuid.uuid4()),
        on_conflict="return_existing",
        channel="email",
        category="account.link",
        address="someone@example.com",
        subject="Sign in",
        text="https://example.com/link#{secret}",
        template_provenance="test:link",
        secret_until=datetime.now(UTC) + timedelta(hours=1),
        secret="made-up-code",
    ).dispatch_id

    row = db.get(CommunicationDispatch, dispatch_id)
    assert "made-up-code" not in row.text_body
    loaded = load_for_sending(db, tenant_row.id, dispatch_id)
    assert loaded.message.text == "https://example.com/link#made-up-code"


def test_a_finished_message_keeps_its_text_without_the_link(
    db, tenant_row, monkeypatch
) -> None:
    monkeypatch.setenv(settings_crypto.KEY_ENV_VAR, Fernet.generate_key().decode())
    dispatch_id = create_dispatch(
        db,
        tenant_row.id,
        idempotency_key=str(uuid.uuid4()),
        on_conflict="return_existing",
        channel="email",
        category="account.link",
        address="someone@example.com",
        subject="Sign in",
        text="Choose a password: {secret}",
        template_provenance="test:link",
        secret_until=datetime.now(UTC) + timedelta(hours=1),
        secret="made-up-code",
    ).dispatch_id

    settle_dispatch(db, tenant_row.id, dispatch_id, "sent")

    row = db.get(CommunicationDispatch, dispatch_id)
    db.refresh(row)
    assert row.text_body == "Choose a password: link sent"


def test_without_the_app_key_a_sealed_message_is_refused(
    db, tenant_row, monkeypatch
) -> None:
    monkeypatch.delenv(settings_crypto.KEY_ENV_VAR, raising=False)
    with pytest.raises(settings_crypto.SettingsEncryptionError):
        require_secret_key(tenant_row.id)
