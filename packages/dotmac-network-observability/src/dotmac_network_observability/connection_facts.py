"""Whether the device answered when last read, for "Check my connection".

For the point ``services.connection_facts``.

Only what is already recorded: nothing is asked of equipment. ``words`` are for
staff and name no device or address; a customer is told from ``code`` and
``state``. Nothing recorded is no answer, never "fine".
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from uuid import UUID

from dotmac_kernel.identity import normalize_serial
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_observability.models import WatchedDevice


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
    rows = db.execute(
        select(WatchedDevice.reachable, WatchedDevice.read_at).where(
            WatchedDevice.tenant_id == tenant_id,
            WatchedDevice.watched.is_(True),
            # never the shared equipment the service is served from
            func.upper(func.trim(WatchedDevice.device_ref)).in_(
                [normalize_serial(ref) for ref in own_refs]
            ),
            WatchedDevice.reachable.is_not(None),
        )
    ).all()
    if not rows:
        return []
    down = [row for row in rows if row.reachable == "down"]
    said = (down or rows)[0]
    return [
        {
            "code": "device",
            "state": "bad" if down else "good",
            "words": "Did not answer" if down else "Answered",
            "at": said.read_at,
        }
    ]


__all__ = ["facts"]
