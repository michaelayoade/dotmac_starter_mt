"""Planned work going on where the service is, for "Check my connection".

For the point ``services.connection_facts``.

Only what is already recorded: nothing is asked of equipment. ``words`` are for
staff and name no device or address; a customer is told from ``code`` and
``state``. Nothing recorded is no answer, never "fine".
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_assurance.contracts import MaintenanceState
from dotmac_network_assurance.models import MaintenanceWindow
from dotmac_network_assurance.outages import _with_what_is_behind


def facts(
    db: Session,
    tenant_id: UUID,
    *,
    service_id: UUID,
    refs: Sequence[str],
    own_refs: Sequence[str],
    now: datetime,
    quiet_minutes: int,
) -> list[dict[str, object]]:
    here = {str(service_id), *[ref for ref in refs if ref]}
    for window in db.scalars(
        select(MaintenanceWindow)
        .where(
            MaintenanceWindow.tenant_id == tenant_id,
            MaintenanceWindow.state != MaintenanceState.CANCELLED,
            MaintenanceWindow.starts_at <= now,
            MaintenanceWindow.ends_at >= now,
        )
        .order_by(MaintenanceWindow.ends_at.desc())
    ):
        if here & set(
            _with_what_is_behind(db, tenant_id, list(window.scope_refs or ()))
        ):
            return [
                {
                    "code": "maintenance",
                    "state": "bad",
                    "words": window.summary,
                    "at": window.ends_at,
                }
            ]
    return []


__all__ = ["facts"]
