"""Off for money alone and off for more than that reach the network apart."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime

import dotmac_customers.models  # noqa: F401  the table a service points to
import pytest
from dotmac_kernel.models import Tenant
from dotmac_services import models, ports, running
from dotmac_services.contracts import CauseKind, CauseSource, ServiceStatus
from dotmac_services.jobs import to_run
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

TENANT = uuid.uuid4()


class _Road:
    def __init__(self, waits: str = "") -> None:
        self.said: list[bool] = []
        self.waits = waits

    def want(self, db, tenant_id, service_id, *, on, actor_ref, now) -> str:
        self.said.append(on)
        return self.waits

    def hold(self, db, tenant_id, service_id, *, on) -> str:
        return ""


@pytest.fixture
def db(monkeypatch: pytest.MonkeyPatch) -> Iterator[Session]:
    monkeypatch.setattr(running, "resolve_value", lambda *a, **k: "")
    engine = create_engine(
        "sqlite:///:memory:",
        execution_options={
            "schema_translate_map": {
                "mod_services": None,
                "mod_customers": None,
                "mod_netctrl": None,
            }
        },
    )
    Tenant.__table__.create(engine)
    for name in models.TENANT_TABLES:
        models.metadata_table(name).create(engine)
    with Session(engine) as session:
        session.add(Tenant(id=TENANT, slug="a", name="A"))
        session.flush()
        yield session
    engine.dispose()


def test_the_network_is_told_again_when_more_than_money_keeps_it_off(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    road = _Road()
    monkeypatch.setattr(ports, "network", lambda: road)
    row = models.ServiceInstance(
        tenant_id=TENANT,
        customer_reference=f"customer:{uuid.uuid4()}",
        specification_reference="spec",
        label="Home",
        activated_at=datetime.now(UTC),
        status=ServiceStatus.ACTIVE,
    )
    db.add(row)
    db.flush()

    def cause(kind: CauseKind, source: CauseSource, ref: str, *, lift=False) -> None:
        said = running.lift_cause if lift else running.raise_cause
        kwargs = {} if lift else {"kind": kind}
        said(
            db,
            tenant_id=TENANT,
            service_id=row.id,
            source=source,
            source_ref=ref,
            actor_ref="test",
            now=datetime.now(UTC),
            **kwargs,
        )

    cause(CauseKind.NOT_PAID, CauseSource.SUBSCRIPTIONS, "prepaid")
    assert road.said == [False]
    cause(CauseKind.HOLD, CauseSource.STAFF, "held")
    assert road.said == [False, False]
    cause(CauseKind.HOLD, CauseSource.STAFF, "held", lift=True)
    assert road.said == [False, False, False]
    cause(CauseKind.NOT_PAID, CauseSource.SUBSCRIPTIONS, "prepaid", lift=True)
    assert road.said == [False, False, False, True]
    assert row.status == ServiceStatus.ACTIVE


def test_paid_before_the_switch_off_was_confirmed_is_told_too(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    road = _Road(waits="waiting to be sent")
    monkeypatch.setattr(ports, "network", lambda: road)
    row = models.ServiceInstance(
        tenant_id=TENANT,
        customer_reference=f"customer:{uuid.uuid4()}",
        specification_reference="spec",
        label="Home",
        activated_at=datetime.now(UTC),
        status=ServiceStatus.ACTIVE,
        network_on=True,  # confirmed on
    )
    db.add(row)
    db.flush()
    money = {
        "tenant_id": TENANT,
        "service_id": row.id,
        "source": CauseSource.SUBSCRIPTIONS,
        "source_ref": "prepaid",
        "actor_ref": "test",
        "now": datetime.now(UTC),
    }
    running.raise_cause(db, kind=CauseKind.NOT_PAID, **money)
    assert row.network_on is None
    running.lift_cause(db, **money)
    assert road.said == [False, True]


def test_no_service_changes_a_device_another_service_names(db: Session) -> None:
    from dotmac_network_control.models import DeviceAccess
    from dotmac_services.network_link import _device_is_anothers

    DeviceAccess.__table__.create(db.connection())
    ended = _service(db, status=ServiceStatus.TERMINATED, device_ref="abc")
    assert not _device_is_anothers(db, TENANT, ended)
    held = _service(db, status=ServiceStatus.SUSPENDED, device_ref="ABC")
    assert _device_is_anothers(db, TENANT, ended)
    assert not _device_is_anothers(db, TENANT, held)
    # a held one too: then neither sends
    other = _service(db, status=ServiceStatus.ACTIVE, device_ref="abc")
    assert _device_is_anothers(db, TENANT, held)
    assert _device_is_anothers(db, TENANT, other)


def test_the_run_takes_an_ended_service_only_when_told_and_not_confirmed(
    db: Session,
) -> None:
    now = datetime.now(UTC)
    gone = {"status": ServiceStatus.TERMINATED, "activated_at": now}
    never = _service(db, network_on=None, **gone)
    waiting = _service(db, network_on=None, network_problem="no answer", **gone)
    done = _service(db, network_on=False, **gone)
    running = _service(db, status=ServiceStatus.ACTIVE)
    taken = set(db.scalars(to_run(TENANT).with_only_columns(models.ServiceInstance.id)))
    assert taken == {waiting.id, running.id}
    assert never.id not in taken and done.id not in taken


def test_a_check_off_counts_for_that_stop_only(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    road = _Road()
    monkeypatch.setattr(ports, "network", lambda: road)
    now = datetime.now(UTC)
    # stopped by hand, on again, put back and ticked, then ended
    row = _service(
        db,
        status=ServiceStatus.TERMINATED,
        activated_at=now,
        terminated_at=now,
        network_on=True,
        stopped_by_hand_at=now,
        put_back_done_at=now,
    )
    taken = set(db.scalars(to_run(TENANT).with_only_columns(models.ServiceInstance.id)))
    assert row.id in taken
    running.tell_network(db, row, actor_ref="test", now=now)
    assert road.said == [False]
    assert row.stopped_by_hand_at is None


def _service(db: Session, **kwargs: object) -> models.ServiceInstance:
    row = models.ServiceInstance(
        tenant_id=TENANT,
        customer_reference=f"customer:{uuid.uuid4()}",
        specification_reference="spec",
        label="Home",
        **kwargs,
    )
    db.add(row)
    db.flush()
    return row
