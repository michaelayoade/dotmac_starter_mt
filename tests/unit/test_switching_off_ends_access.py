"""Switching remote access off ends every grant in that press, what is still
closing stays said, and an integrator going off says what it leaves open
(D-1613)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_integration.manifest import module as integration
from dotmac_kernel import module_choice, session_runtime, tenancy
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_network_control import sending_link
from dotmac_network_control.manifest import module as network_control
from dotmac_network_control.remote_carrier import RemoteCarrier
from dotmac_remote_access import manifest, service
from dotmac_remote_access.models import RemoteAccessGrant
from sqlalchemy.orm import Session

from tests.unit.test_remote_access import _Device, _give, _tenant, db  # noqa: F401

AT = datetime(2026, 3, 14, 9, 10, tzinfo=UTC)
HERE = frozenset({"mod_remoteaccess"})
INTEGRATOR = frozenset({"mod_intg"})


@pytest.fixture
def device(monkeypatch: pytest.MonkeyPatch) -> _Device:
    made = _Device()
    monkeypatch.setattr(service, "_carrier", lambda: made)
    monkeypatch.setattr(manifest, "write_audit_event", lambda *a, **k: None)
    return made


def test_one_press_ends_both_grants_and_asks_the_device_to_shut(
    db: Session,  # noqa: F811
    device: _Device,
) -> None:
    tenant = _tenant(db)
    first = _give(db, tenant, "first", AT, 60)
    second = _give(db, tenant, "second", AT, 120)
    device.wished.clear()
    manifest._switched_off(db, tenant.id, HERE, AT, "admin")
    assert {first.status, second.status} == {"not_confirmed_closed"}
    assert first.revocation_reason == "switched off"
    assert device.wished == [False, False]


def test_another_module_going_off_ends_nothing(
    db: Session,  # noqa: F811
    device: _Device,
) -> None:
    tenant = _tenant(db)
    grant = _give(db, tenant, "kept", AT, 60)
    manifest._switched_off(db, tenant.id, INTEGRATOR, AT, "admin")
    assert grant.status == "opening"


def test_what_is_still_closing_is_said_until_the_device_answers(
    db: Session,  # noqa: F811
    device: _Device,
) -> None:
    tenant = _tenant(db)
    grant = _give(db, tenant, "shown", AT, 60)
    manifest._switched_off(db, tenant.id, HERE, AT, "admin")
    assert manifest._still_open(db, tenant.id, HERE) == [
        "Closing: 1 devices have not confirmed, the oldest since 14 March 09:10 UTC"
    ]
    grant.status = "closed"
    db.flush()
    assert manifest._still_open(db, tenant.id, HERE) == []


def test_on_the_page_of_a_module_already_off_it_ends_at_the_restart(
    db: Session,  # noqa: F811
    device: _Device,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = _tenant(db)
    _give(db, tenant, "between", AT, 60)
    monkeypatch.setattr(manifest, "saved_off", lambda: True)
    assert manifest._still_open(db, tenant.id, HERE) == [
        "Access to 1 devices is open and ends at the restart"
    ]


def test_an_integrator_going_off_says_what_stays_open(
    db: Session,  # noqa: F811
    device: _Device,
) -> None:
    tenant = _tenant(db)
    assert manifest._still_open(db, tenant.id, INTEGRATOR) == []
    _give(db, tenant, "open", AT, 60)
    (said,) = manifest._still_open(db, tenant.id, INTEGRATOR)
    assert said.startswith("1 devices are still open from outside")


def test_what_is_said_follows_what_the_carrier_sends_through(
    db: Session,  # noqa: F811
    device: _Device,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tenant = _tenant(db)
    _give(db, tenant, "other-road", AT, 60)
    monkeypatch.setattr(device, "sends_through", lambda: frozenset({"mod_other"}))
    assert manifest._still_open(db, tenant.id, INTEGRATOR) == []
    (said,) = manifest._still_open(db, tenant.id, frozenset({"mod_other"}))
    assert said.startswith("1 devices are still open from outside")


def test_network_control_names_the_integrator_and_not_itself() -> None:
    # equipment control off still shuts: it is not a part the sending stops with
    assert RemoteCarrier().sends_through() == INTEGRATOR
    assert sending_link.module.joins == ("network_control", "integration")


def test_said_with_equipment_control_off(
    db: Session,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Closing still goes through the integrator then, so its going off is said:
    the real carrier, asked of a module that is off (A1)."""
    tenant = _tenant(db)
    with monkeypatch.context() as opening:
        opening.setattr(service, "_carrier", _Device)
        _give(db, tenant, "open", AT, 60)
    off = {"network_control", "network_control_sending"}
    registry = ContributionRegistry(
        [manifest.module, integration, network_control, sending_link.module]
    )
    install_contributions(registry, disabled=off)
    monkeypatch.setattr(module_choice, "_applied", set(off))
    (said,) = manifest._still_open(db, tenant.id, INTEGRATOR)
    assert said.startswith("1 devices are still open from outside")


def test_a_failure_at_switching_off_refuses_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked: list[str] = []

    @contextmanager
    def session(*args: object) -> Iterator[object]:
        yield object()

    def broken(held, tenant_id, schemas, at, by):  # type: ignore[no-untyped-def]
        asked.append(by)
        raise RuntimeError("made up")

    monkeypatch.setattr(
        session_runtime,
        "resolve_database_runtime",
        lambda: SimpleNamespace(platform_session=session, tenant_session=session),
    )
    monkeypatch.setattr(
        tenancy, "resolve_single_tenant", lambda held: SimpleNamespace(id=uuid4())
    )
    monkeypatch.setattr(module_choice, "_switching_off", [broken, broken])
    module_choice.end_at_switching_off(HERE, at=AT + timedelta(0), by="admin")
    assert asked == ["admin", "admin"]


def test_the_remote_access_module_registers_for_its_switching_off() -> None:
    assert manifest._switched_off in module_choice._switching_off
    assert RemoteAccessGrant.__table__.schema == "mod_remoteaccess"
