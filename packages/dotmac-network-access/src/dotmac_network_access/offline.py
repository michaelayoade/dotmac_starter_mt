"""Which services have no connection now, for ``services.sessions``.

From the sign-on and accounting records of the logins of each service. Nothing
reported lately at all means the feed is down: it raises, so that nobody is
called offline because nothing was heard.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import and_, case, func, select
from sqlalchemy.orm import Session

from dotmac_network_access import settings
from dotmac_network_access.models import AccessLogin, AccessSession
from dotmac_network_access.online import stopped_elsewhere


class FeedSilent(RuntimeError):
    """Nothing was reported lately: who is offline is not known."""


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


class Sessions:
    code = "network_access"

    def offline_since(
        self,
        db: Session,
        tenant_id: UUID,
        service_ids: Sequence[UUID],
        *,
        now: datetime,
        quiet_minutes: int,
    ) -> dict[UUID, datetime]:
        """The services with no connection, and when they were last seen. One
        never seen is not named, nor one last seen on an access server that has
        reported nothing lately: that is not known. The database groups; one row
        comes back per server, and one per service and server."""
        limit = now - timedelta(minutes=quiet_minutes)
        heard = {
            server
            for server, newest in db.execute(
                select(AccessSession.nas_ref, func.max(AccessSession.last_seen_at))
                .where(AccessSession.tenant_id == tenant_id)
                .group_by(AccessSession.nas_ref)
            )
            if _aware(newest) >= limit
        }
        if not heard:
            raise FeedSilent("no connection was reported lately")
        named = {str(service_id): service_id for service_id in service_ids}
        over = stopped_elsewhere(settings.same_start_seconds(db, tenant_id))
        running = case(
            (
                and_(
                    AccessSession.closed_at.is_(None),
                    AccessSession.last_seen_at >= limit,
                    ~over,
                ),
                1,
            ),
            else_=0,
        )
        online: set[UUID] = set()
        seen: dict[UUID, tuple[datetime, str]] = {}
        for service_ref, server, last, on in db.execute(
            select(
                AccessLogin.service_ref,
                AccessSession.nas_ref,
                func.max(
                    func.coalesce(AccessSession.closed_at, AccessSession.last_seen_at)
                ),
                func.max(running),
            )
            .join(
                AccessSession,
                (AccessSession.tenant_id == AccessLogin.tenant_id)
                & (AccessSession.subject_ref == AccessLogin.username),
            )
            .where(
                AccessLogin.tenant_id == tenant_id,
                AccessLogin.retired_at.is_(None),
                AccessLogin.service_ref.is_not(None),
            )
            .group_by(AccessLogin.service_ref, AccessSession.nas_ref)
        ):
            service_id = named.get(service_ref)
            if service_id is None:
                continue
            if on:
                online.add(service_id)
                continue
            at = _aware(last)
            if service_id not in seen or at > seen[service_id][0]:
                seen[service_id] = (at, server)
        return {
            key: at
            for key, (at, server) in seen.items()
            if key not in online and server in heard
        }


SESSIONS = Sessions()

__all__ = ["SESSIONS", "FeedSilent", "Sessions"]
