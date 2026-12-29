"""A process that cannot open signing secrets holds the call; the worker checks it."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from dotmac_integration import (
    ConnectorSecret,
    HeldCall,
    InboundEvent,
    InboxReceipt,
    IngressCode,
    held_calls,
    hold_call,
    process_held_calls,
    put_connector_secret,
    receive,
)
from dotmac_kernel import settings_crypto as sc
from dotmac_kernel.models_platform import PlatformAuditEvent
from dotmac_kernel.settings_models import DomainSetting
from sqlalchemy import func, select
from sqlalchemy.exc import OperationalError

from tests.unit import test_integration_ingress as edge
from tests.unit import test_integration_step_secrets as steps

_installed_integration_audit_actions = edge._installed_integration_audit_actions
_app_keys = steps._setup

SIGNING = "generated-" + uuid.uuid4().hex


@pytest.fixture()
def db():
    for session in edge.db.__wrapped__():
        HeldCall.__table__.create(session.get_bind())
        DomainSetting.__table__.create(session.get_bind(), checkfirst=True)
        PlatformAuditEvent.__table__.create(session.get_bind(), checkfirst=True)
        yield session


_KEPT = timedelta(hours=held_calls.KEEP_HOURS.default)


def _setup_endpoint(db, *, verified: bool = True):
    fake = edge.IngressFake(
        events=(InboundEvent(provider_event_id="one", event_type="thing", payload={}),),
        verified=verified,
    )
    registry = edge.registry_for(fake)
    installation, _, key = edge.build(db, registry)
    db.query(ConnectorSecret).delete()
    put_connector_secret(db, installation, "signing-key", SIGNING)
    db.commit()
    keys = [steps._key("ak-held")]
    sc.clear_app_keys()
    sc.install_app_keys(keys)
    put_connector_secret(db, installation, "signing-key", SIGNING)
    db.commit()
    return fake, registry, edge.address(key), keys[0]


def _as_web(key):
    from dataclasses import replace

    sc.clear_app_keys()
    sc.install_app_keys([replace(key, outside_private=None)])


def _as_worker(key):
    sc.clear_app_keys()
    sc.install_app_keys([key])


def _count(db, model) -> int:
    return db.execute(select(func.count()).select_from(model)).scalar_one()


def test_a_web_process_cannot_check_a_signature_itself(db) -> None:
    fake, registry, address, key = _setup_endpoint(db)
    _as_web(key)
    outcome = receive(
        edge.Uow(db),
        endpoint=address,
        request=edge.delivery_request(),
        registry=registry,
    )
    assert outcome.code is IngressCode.SECRETS_UNAVAILABLE
    assert fake.seen == []


def test_a_held_call_is_checked_and_applied_by_the_worker(db) -> None:
    fake, registry, address, key = _setup_endpoint(db)
    _as_web(key)
    held = hold_call(
        edge.Uow(db),
        endpoint=address,
        request=edge.delivery_request(),
        registry=registry,
    )
    assert (held.status_code, held.code) == (202, IngressCode.HELD)
    assert fake.seen == [] and _count(db, InboxReceipt) == 0
    stored = db.execute(select(HeldCall.sealed_value)).scalar_one()
    assert stored.startswith("sealed:v1:")
    assert edge.HEADER_SENTINEL not in stored
    _as_worker(key)
    run = process_held_calls(edge.Uow(db), registry=registry)
    assert (run.accepted, run.rejected, run.kept) == (1, 0, 0)
    assert _count(db, InboxReceipt) == 1 and _count(db, HeldCall) == 0
    verify = fake.seen[0]
    assert verify[1].raw_body == edge.BODY_SENTINEL
    assert verify[3] == {"signing": SIGNING}


def test_an_unverified_call_triggers_nothing(db) -> None:
    fake, registry, address, key = _setup_endpoint(db, verified=False)
    _as_web(key)
    hold_call(
        edge.Uow(db),
        endpoint=address,
        request=edge.delivery_request(),
        registry=registry,
    )
    _as_worker(key)
    run = process_held_calls(edge.Uow(db), registry=registry)
    assert (run.accepted, run.rejected) == (0, 1)
    assert [step for step, *_ in fake.seen] == ["verify"]
    assert _count(db, InboxReceipt) == 0 and _count(db, HeldCall) == 0


def test_held_calls_are_limited_in_size_number_and_age(db, monkeypatch) -> None:
    from dotmac_integration.spi import IngressRequest

    _, registry, address, key = _setup_endpoint(db)
    _as_web(key)

    def hold(request):
        return hold_call(
            edge.Uow(db), endpoint=address, request=request, registry=registry
        )

    for big in (
        IngressRequest(raw_body=b"x" * (held_calls.MAX_HELD_BODY + 1)),
        IngressRequest(headers={"a": "x" * (held_calls.MAX_HELD_FIELDS + 1)}),
    ):
        assert hold(big).code is IngressCode.PAYLOAD_TOO_LARGE
    monkeypatch.setattr(held_calls, "MAX_HELD_PER_BINDING", 2)
    codes = [hold(edge.delivery_request()).status_code for _ in range(3)]
    assert codes == [202, 202, 429]
    assert _count(db, HeldCall) == 2
    later = (
        datetime.now(UTC)
        + timedelta(hours=held_calls.KEEP_HOURS.default)
        + timedelta(minutes=1)
    )
    run = process_held_calls(edge.Uow(db), registry=registry, now=later)
    assert run.expired == 2 and _count(db, HeldCall) == 0


def _held(db, address, registry, request=None, **kwargs):
    return hold_call(
        edge.Uow(db),
        endpoint=address,
        request=request or edge.delivery_request(),
        registry=registry,
        **kwargs,
    )


class _Crashes(edge.IngressFake):
    def ingress_handler_for(self, capability_id):
        handler = super().ingress_handler_for(capability_id)
        verify = handler.verify

        def crashing(request, *, config, secrets):
            if "x-signature" not in request.headers:
                raise KeyError("x-signature")
            return verify(request, config=config, secrets=secrets)

        return type(
            "H",
            (),
            {
                "verify": staticmethod(crashing),
                "normalize": staticmethod(handler.normalize),
                "challenge": staticmethod(handler.challenge),
            },
        )()


def test_a_call_that_crashes_the_check_is_deleted_and_counted(db, monkeypatch) -> None:
    from dotmac_integration.spi import IngressRequest

    fake, registry, address, key = _setup_endpoint(db)
    fake.__class__ = _Crashes
    _as_web(key)
    monkeypatch.setattr(held_calls, "MAX_HELD_PER_BINDING", 2)
    for _ in range(2):
        _held(db, address, registry, IngressRequest(raw_body=b"junk"))
    assert _held(db, address, registry).status_code == 429
    _as_worker(key)
    run = process_held_calls(edge.Uow(db), registry=registry)
    assert (run.crashed, run.kept) == (2, 0)
    assert _count(db, HeldCall) == 0 and _count(db, InboxReceipt) == 0


def test_a_call_waits_while_the_connection_is_off(db) -> None:
    from dotmac_integration import CapabilityBinding

    fake, registry, address, key = _setup_endpoint(db)
    _as_web(key)
    _held(db, address, registry)
    _as_worker(key)
    binding = db.execute(select(CapabilityBinding)).scalar_one()
    state, binding.state = binding.state, "disabled"
    db.commit()
    run = process_held_calls(edge.Uow(db), registry=registry)
    assert (run.kept, _count(db, HeldCall)) == (1, 1) and fake.seen == []
    binding.state = state
    db.commit()
    run = process_held_calls(edge.Uow(db), registry=registry)
    assert (run.accepted, _count(db, HeldCall)) == (1, 0)
    assert _expiries(db) == []


def test_the_check_is_told_when_the_call_arrived(db) -> None:
    fake, registry, address, key = _setup_endpoint(db)
    _as_web(key)
    arrived = datetime.now(UTC) - timedelta(hours=1)
    _held(db, address, registry, now=arrived)
    _as_worker(key)
    process_held_calls(edge.Uow(db), registry=registry)
    assert fake.seen[0][1].received_at == arrived


def _expiries(db) -> list:
    return list(
        db.execute(
            select(PlatformAuditEvent).where(
                PlatformAuditEvent.action == "integration.held_call.expired"
            )
        ).scalars()
    )


def test_old_calls_go_without_a_worker_with_one_line_each(db, monkeypatch) -> None:
    _, registry, address, key = _setup_endpoint(db)
    _as_web(key)
    monkeypatch.setattr(held_calls, "MAX_HELD_PER_BINDING", 1)
    old = (
        datetime.now(UTC)
        - timedelta(hours=held_calls.KEEP_HOURS.default)
        - timedelta(minutes=1)
    )
    assert _held(db, address, registry, now=old).status_code == 202
    assert _held(db, address, registry).status_code == 202
    assert _count(db, HeldCall) == 1
    (line,) = _expiries(db)
    assert set(line.details) == {"binding_id"}


def test_a_failed_store_leaves_no_call_in_the_traceback(db) -> None:
    _, registry, address, key = _setup_endpoint(db)
    _as_web(key)
    HeldCall.__table__.drop(db.get_bind())
    with pytest.raises(OperationalError) as caught:
        _held(db, address, registry)
    trace = caught.value.__traceback__
    while trace and trace.tb_frame.f_code.co_name != "hold_call":
        trace = trace.tb_next
    held = trace.tb_frame.f_locals
    assert (held["written"], held["fields"], held["request"]) == (None, None, None)
