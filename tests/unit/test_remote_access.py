"""Approval-bound finite remote-access behavior."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_remote_access import (
    AccessRefused,
    RemoteAccessRequestInput,
    admit_request,
    create_request,
    expire_grants,
    record_observation,
    revoke_grant,
    service,
)
from dotmac_remote_access.models import TENANT_MODELS, RemoteAccessObservation
from dotmac_remote_access.service import is_open
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session


@pytest.fixture
def db() -> Session:
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={"schema_translate_map": {"mod_remoteaccess": None}},
    )
    Base.metadata.create_all(
        engine, tables=[Tenant.__table__, *(m.__table__ for m in TENANT_MODELS)]
    )
    session = Session(engine)
    try:
        yield session
    finally:
        session.close()
        engine.dispose()


def _tenant(db: Session):
    row = Tenant(slug=f"tenant-{uuid4().hex[:8]}", name="Tenant")
    db.add(row)
    db.flush()
    return row


def test_admission_binds_exact_approval_and_emits_provider_neutral_intent(
    db: Session,
) -> None:
    tenant = _tenant(db)
    at = datetime(2026, 8, 21, 8, tzinfo=UTC)
    request = create_request(
        db,
        tenant_id=tenant.id,
        command=RemoteAccessRequestInput(
            "access:1",
            "ont:opaque:7",
            "diagnose optical levels",
            ("diagnostics.read",),
            "operator:2",
        ),
        requested_at=at,
    )
    with pytest.raises(AccessRefused, match="digest"):
        admit_request(
            db,
            tenant_id=tenant.id,
            request_id=request.id,
            approval_evidence_ref="approval:1",
            approved_request_digest="f" * 64,
            duration=timedelta(minutes=30),
            admitted_at=at,
        )
    grant, intent = admit_request(
        db,
        tenant_id=tenant.id,
        request_id=request.id,
        approval_evidence_ref="approval:1",
        approved_request_digest=request.request_digest,
        duration=timedelta(minutes=30),
        admitted_at=at,
    )
    assert intent.action == "activate" and intent.target_ref == "ont:opaque:7"
    assert intent.grant_id == grant.id and not hasattr(intent, "provider")


def test_expiry_and_revocation_fail_closed_and_observations_are_idempotent(
    db: Session,
) -> None:
    tenant = _tenant(db)
    at = datetime(2026, 8, 21, 8, tzinfo=UTC)
    first = create_request(
        db,
        tenant_id=tenant.id,
        command=RemoteAccessRequestInput(
            "a:1", "device:1", "repair", ("shell.read",), "op:1"
        ),
        requested_at=at,
    )
    grant, _ = admit_request(
        db,
        tenant_id=tenant.id,
        request_id=first.id,
        approval_evidence_ref="approval",
        approved_request_digest=first.request_digest,
        duration=timedelta(minutes=5),
        admitted_at=at,
    )
    intents = expire_grants(db, tenant_id=tenant.id, as_of=at + timedelta(minutes=6))
    assert intents[0].action == "revoke"
    # ended, and nothing has confirmed the device is shut
    assert grant.status == "not_confirmed_closed"
    assert grant.revocation_reason == "expired"
    obs = record_observation(
        db,
        tenant_id=tenant.id,
        grant_id=grant.id,
        observation_key="receipt:1",
        action="revoke",
        outcome="applied",
        observed_at=at + timedelta(minutes=7),
        evidence_ref="network:receipt:1",
    )
    assert (
        record_observation(
            db,
            tenant_id=tenant.id,
            grant_id=grant.id,
            observation_key="receipt:1",
            action="revoke",
            outcome="applied",
            observed_at=at + timedelta(minutes=7),
            evidence_ref="network:receipt:1",
        ).id
        == obs.id
    )
    assert len(db.scalars(select(RemoteAccessObservation)).all()) == 1
    second = create_request(
        db,
        tenant_id=tenant.id,
        command=RemoteAccessRequestInput(
            "a:2", "device:2", "repair", ("shell.read",), "op:1"
        ),
        requested_at=at,
    )
    active, _ = admit_request(
        db,
        tenant_id=tenant.id,
        request_id=second.id,
        approval_evidence_ref="approval:2",
        approved_request_digest=second.request_digest,
        duration=timedelta(minutes=5),
        admitted_at=at,
    )
    intent = revoke_grant(
        db,
        tenant_id=tenant.id,
        grant_id=active.id,
        revoked_at=at + timedelta(minutes=1),
        actor_ref="op:2",
        reason="done",
    )
    assert active.status == "not_confirmed_closed" and intent.action == "revoke"


def test_a_grant_is_closed_at_its_time_without_the_job() -> None:
    now = datetime.now(UTC)
    grant = SimpleNamespace(status="opening", expires_at=now + timedelta(minutes=1))
    assert is_open(grant, at=now)
    assert not is_open(grant, at=now + timedelta(minutes=1))


def test_nothing_is_available_until_something_carries_intents_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "_carrier", lambda: None)
    assert not service.available()
    monkeypatch.setattr(service, "_carrier", _Device)
    assert service.available()


def test_with_the_carrier_off_nothing_is_given(db: Session, monkeypatch) -> None:
    device = _Device()
    device.on = False
    monkeypatch.setattr(service, "_carrier", lambda: device)
    assert not service.available()
    with pytest.raises(AccessRefused, match="can reach"):
        _give(db, _tenant(db), "off", datetime(2026, 8, 21, 8, tzinfo=UTC), 30)
    assert device.wished == []


def _give(db: Session, tenant, key: str, at: datetime, minutes: int):
    request = create_request(
        db,
        tenant_id=tenant.id,
        command=RemoteAccessRequestInput(
            key, "device:9", "repair", ("shell.read",), "op:1"
        ),
        requested_at=at,
    )
    return admit_request(
        db,
        tenant_id=tenant.id,
        request_id=request.id,
        approval_evidence_ref="approval",
        approved_request_digest=request.request_digest,
        duration=timedelta(minutes=minutes),
        admitted_at=at,
    )[0]


def test_ending_the_longest_grant_early_shortens_the_devices_own_end(
    db: Session, monkeypatch
) -> None:
    tenant, device = _tenant(db), _Device()
    at = datetime(2026, 8, 21, 8, tzinfo=UTC)
    monkeypatch.setattr(service, "_carrier", lambda: device)
    long = _give(db, tenant, "long", at, 360)
    short = _give(db, tenant, "short", at, 240)
    revoke_grant(
        db,
        tenant_id=tenant.id,
        grant_id=long.id,
        revoked_at=at + timedelta(hours=1),
        actor_ref="op:2",
        reason="done",
    )
    assert device.wished[-1] is True
    assert device.until[-1] == short.expires_at.replace(tzinfo=UTC)


class _Device:
    """Made up: answers what it is told to have confirmed."""

    def __init__(self) -> None:
        self.wished: list[bool] = []
        self.until: list[datetime] = []
        self.says = False
        self.on = True

    def running(self) -> bool:
        return self.on

    def wish(self, db, tenant_id, target_ref, *, opened, until, **more) -> None:
        self.wished.append(opened)
        self.until.append(until)

    def confirmed(self, db, tenant_id, target_ref, *, opened, until) -> bool:
        return self.says

    def why_not_shut(self, db, tenant_id, target_ref) -> str:
        return ""

    def sends_through(self) -> frozenset[str]:
        return frozenset({"mod_intg"})


def test_closed_only_when_the_device_says_so_and_a_person_is_told(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant(db)
    at = datetime(2026, 8, 21, 8, tzinfo=UTC)
    device, told = _Device(), []
    monkeypatch.setattr(service, "_carrier", lambda: device)
    monkeypatch.setattr(service, "resolve", lambda db, spec, tenant_id: 30)
    monkeypatch.setattr(
        service.notices,
        "tell_giver",
        stand_in(
            service.notices.tell_giver,
            lambda db, tenant_id, **said: told.append(said["giver"]) or True,
        ),
    )
    request = create_request(
        db,
        tenant_id=tenant.id,
        command=RemoteAccessRequestInput(
            "a:3", "device:3", "repair", ("shell.read",), "op:1"
        ),
        requested_at=at,
    )
    giver = uuid4()
    grant, _ = admit_request(
        db,
        tenant_id=tenant.id,
        request_id=request.id,
        approval_evidence_ref=f"party:{giver}",
        approved_request_digest=request.request_digest,
        duration=timedelta(minutes=5),
        admitted_at=at,
    )
    device.says = True
    service.follow(db, tenant_id=tenant.id, now=at)
    assert grant.status == "open"
    device.says = False
    expire_grants(db, tenant_id=tenant.id, as_of=at + timedelta(minutes=6))
    service.follow(db, tenant_id=tenant.id, now=at + timedelta(minutes=10))
    assert grant.status == "not_confirmed_closed" and not told
    service.follow(db, tenant_id=tenant.id, now=at + timedelta(minutes=40))
    service.follow(db, tenant_id=tenant.id, now=at + timedelta(minutes=50))
    assert told == [giver]
    with pytest.raises(AccessRefused):
        service.end_by_hand(db, tenant_id=tenant.id, grant_id=grant.id, reason=" ")
    # shutting is asked again at every round until the device confirms
    assert device.wished.count(False) >= 3
    device.says = True
    service.follow(db, tenant_id=tenant.id, now=at + timedelta(minutes=60))
    assert grant.status == "closed" and grant.closed_at is not None
    with pytest.raises(AccessRefused):
        service.end_by_hand(db, tenant_id=tenant.id, grant_id=grant.id, reason="x")


def test_switching_off_ends_every_open_grant_at_once(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    tenant = _tenant(db)
    at = datetime(2026, 8, 21, 8, tzinfo=UTC)
    monkeypatch.setattr(service, "_carrier", lambda: None)
    request = create_request(
        db,
        tenant_id=tenant.id,
        command=RemoteAccessRequestInput(
            "a:4", "device:4", "repair", ("shell.read",), "op:1"
        ),
        requested_at=at,
    )
    grant, _ = admit_request(
        db,
        tenant_id=tenant.id,
        request_id=request.id,
        approval_evidence_ref="approval",
        approved_request_digest=request.request_digest,
        duration=timedelta(minutes=60),
        admitted_at=at,
    )
    assert service.end_all(db, tenant_id=tenant.id, at=at) == 1
    assert grant.status == "not_confirmed_closed"
