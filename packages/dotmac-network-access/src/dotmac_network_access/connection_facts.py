"""The last connection of a service's logins, for "Check my connection".

For the point ``services.connection_facts``.

Only what is already recorded: nothing is asked of equipment. ``words`` are for
staff and name no device or address; a customer is told from ``code`` and
``state``. Nothing recorded is no answer, never "fine".
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_network_access import settings
from dotmac_network_access.models import AccessLogin, AccessSession
from dotmac_network_access.online import stopped_elsewhere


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
    of_service = (
        select(AccessSession.last_seen_at, AccessSession.closed_at)
        .join(
            AccessLogin,
            (AccessSession.tenant_id == AccessLogin.tenant_id)
            & (AccessSession.subject_ref == AccessLogin.username),
        )
        .where(
            AccessLogin.tenant_id == tenant_id,
            AccessLogin.retired_at.is_(None),
            AccessLogin.service_ref == str(service_id),
        )
        .order_by(AccessSession.last_seen_at.desc())
        .limit(1)
    )
    row = db.execute(of_service).first()
    if row is None:
        return []
    # any connection that has one running says it is on
    limit = now - timedelta(minutes=quiet_minutes)
    over = stopped_elsewhere(settings.same_start_seconds(db, tenant_id))
    running = db.execute(
        of_service.where(
            AccessSession.closed_at.is_(None),
            AccessSession.last_seen_at >= limit,
            ~over,
        )
    ).first()
    last, closed = running or row
    if running is None and closed is None:
        # its newest is only reported running where another has its stop
        stop = db.execute(of_service.where(over)).first()
        closed = stop[0] if stop is not None and stop[0] >= last else None
    seen = closed or last
    seen = seen if seen.tzinfo else seen.replace(tzinfo=UTC)
    on = closed is None and seen >= limit
    return [
        {
            "code": "session",
            # silence may be the report's, not the line's
            "state": "good" if on else "bad" if closed else "unknown",
            "words": "Connected" if on else "Last connected",
            "at": seen,
        }
    ]


__all__ = ["facts"]
