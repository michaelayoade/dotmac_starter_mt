"""A change that failed and stayed failed is an alarm, one a server."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from dotmac_kernel.audit_record import _steps_by_action
from dotmac_network_control import failed
from dotmac_network_control.models import ChangeStatus, DeviceAccess, DeviceChange

from tests.unit.test_device_changes import db

__all__ = ["db"]


def change(db, tenant, access, state, ago):
    with _steps_by_action([], [DeviceChange.__table__]):  # born as it stood
        db.add(
            DeviceChange(
                id=uuid4(),
                tenant_id=tenant,
                access_id=access.id,
                section_id=uuid4(),
                title="made up",
                state=state,
                steps="{}",
                before_at=datetime.now(UTC) - timedelta(minutes=ago),
                requested_by="p",
            )
        )
        db.flush()


def test_a_later_change_that_goes_through_ends_it(db, monkeypatch):
    monkeypatch.setattr(failed, "resolve_value", lambda *a, **k: 30)
    tenant = uuid4()
    access = DeviceAccess(
        id=uuid4(),
        tenant_id=tenant,
        device_ref="login:made-up",
        device_type="radius",
        connection="made-up",
    )
    db.add(access)
    change(db, tenant, access, ChangeStatus.UNKNOWN, 60)
    said = ["Changes not carried out: made-up"]
    assert failed.FailedChanges().rising(db, tenant) == said
    change(db, tenant, access, ChangeStatus.DONE, 1)
    assert failed.FailedChanges().rising(db, tenant) == []


def test_a_retry_does_not_start_the_wait_again(db, monkeypatch):
    monkeypatch.setattr(failed, "resolve_value", lambda *a, **k: 30)
    tenant = uuid4()
    access = DeviceAccess(
        id=uuid4(),
        tenant_id=tenant,
        device_ref="login:made-up",
        device_type="radius",
        connection="made-up",
    )
    db.add(access)
    change(db, tenant, access, ChangeStatus.NOT_SENT, 60)
    change(db, tenant, access, ChangeStatus.NOT_SENT, 1)
    assert failed.FailedChanges().rising(db, tenant)
