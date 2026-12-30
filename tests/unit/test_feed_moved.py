"""When a record read again is the one already received (D-1192). Not run."""

from __future__ import annotations

import uuid
from dataclasses import replace

import pytest
from dotmac_integration import CapabilityBinding, ConnectorInstallation, InboxReceipt
from dotmac_integration.execution import (
    ProviderEventIdentityCollision,
    ReceiptVerificationOrigin,
    ReceiptVerificationOriginConflict,
    receipt_verification_origin,
    receive_verified,
)
from sqlalchemy import create_engine
from sqlalchemy.orm import Session


@pytest.fixture()
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_intg": None}},
    )
    for model in (ConnectorInstallation, CapabilityBinding, InboxReceipt):
        model.__table__.create(engine)
    with Session(engine) as session:
        yield session


def _origin(mode: str = "poll") -> ReceiptVerificationOrigin:
    return ReceiptVerificationOrigin(
        installation_id=uuid.uuid4(),
        capability_binding_id=uuid.uuid4(),
        connector_key="app_feed",
        manifest_digest="a" * 64,
        config_revision_id=uuid.uuid4(),
        config_digest="b" * 64,
        verification_mode=mode,
    )


def _take(db: Session, origin: ReceiptVerificationOrigin, name: str = "made up"):
    return receive_verified(
        db,
        installation_id=origin.installation_id,
        capability_binding_id=origin.capability_binding_id,
        provider_event_id="things:a:1",
        event_type="app.feed.record",
        payload={"name": name},
        verification_origin=origin,
    )


def _later(origin: ReceiptVerificationOrigin) -> ReceiptVerificationOrigin:
    return replace(origin, config_revision_id=uuid.uuid4(), config_digest="c" * 64)


@pytest.mark.parametrize(
    "changed",
    [_later, lambda origin: replace(origin, manifest_digest="d" * 64)],
    ids=["other settings", "newer connector"],
)
def test_a_polled_record_is_recognised_and_its_first_context_stays(
    db: Session, changed
) -> None:
    first = _origin()
    taken, _ = _take(db, first)

    again, is_new = _take(db, changed(first))

    assert (again.id, is_new) == (taken.id, False)
    assert receipt_verification_origin(again) == first


def test_other_content_under_the_same_id_is_still_refused(db: Session) -> None:
    first = _origin()
    _take(db, first)

    with pytest.raises(ProviderEventIdentityCollision):
        _take(db, _later(first), name="another")


@pytest.mark.parametrize(
    ("mode", "changed"),
    [
        ("ingress", _later),
        ("poll", lambda origin: replace(origin, config_digest="c" * 64)),
        ("poll", lambda origin: replace(origin, connector_key="another")),
        ("poll", lambda origin: replace(origin, verification_mode="ingress")),
    ],
    ids=["callback", "same revision other digest", "other connector", "other mode"],
)
def test_the_other_replays_are_refused(db: Session, mode: str, changed) -> None:
    first = _origin(mode)
    _take(db, first)

    with pytest.raises(ReceiptVerificationOriginConflict):
        _take(db, changed(first))
