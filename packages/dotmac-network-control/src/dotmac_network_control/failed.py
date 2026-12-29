"""Changes that did not reach their equipment, and peers not confirmed, for the
alarms."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import exists, or_, select
from sqlalchemy.orm import Session, aliased

from dotmac_network_control import peers, settings
from dotmac_network_control.models import (
    ChangeStatus,
    DeviceAccess,
    DeviceChange,
    DeviceSection,
)

_FAILED = (ChangeStatus.REFUSED, ChangeStatus.NOT_SENT, ChangeStatus.UNKNOWN)


def _told_before(db: Session, tenant_id: UUID) -> datetime | None:
    """The moment something must be older than to be an alarm; None: never."""
    minutes = int(
        resolve_value(
            db,
            settings.NETWORK_DOMAIN,
            settings.FAILURES_TOLD_MINUTES.key,
            tenant_id=tenant_id,
        )
        or 0
    )
    return datetime.now(UTC) - timedelta(minutes=minutes) if minutes else None


class UnconfirmedPeers:
    """One line a WireGuard peer that has not been as wished for longer than the
    minutes set, whether something failed or still waits."""

    def rising(self, db: Session, tenant_id: UUID) -> list[str]:
        before = _told_before(db, tenant_id)
        return [] if before is None else peers.unconfirmed(db, tenant_id, before)


class FailedChanges:
    """One line a sign-in server or device with a change that failed longer ago
    than the minutes set and none carried out since."""

    def rising(self, db: Session, tenant_id: UUID) -> list[str]:
        before = _told_before(db, tenant_id)
        if before is None:
            return []
        since = aliased(DeviceChange)
        found = db.execute(
            select(DeviceAccess.connection, DeviceAccess.device_ref)
            .join(DeviceChange, DeviceChange.access_id == DeviceAccess.id)
            .outerjoin(DeviceSection, DeviceSection.id == DeviceChange.section_id)
            .where(
                DeviceAccess.tenant_id == tenant_id,
                DeviceChange.tenant_id == tenant_id,
                DeviceChange.state.in_(_FAILED),
                # counted from the first failure: a retry starts nothing anew
                DeviceChange.before_at < before,
                ~exists().where(
                    since.access_id == DeviceChange.access_id,
                    since.state == ChangeStatus.DONE,
                    since.before_at > DeviceChange.before_at,
                ),
                # read since and found as wished: nothing is left undone
                or_(DeviceSection.difference.is_(None), DeviceSection.difference != ""),
            )
        )
        # one line a server: a dead one would otherwise be a line a login
        return sorted(
            {f"Changes not carried out: {server or ref}" for server, ref in found}
        )
