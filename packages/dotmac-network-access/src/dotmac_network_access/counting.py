"""Which sign-in connection counts each access server.

Several may report one access server. Only one of them is counted: the first
that reports it, until a person moves it. The others only say who is signed in
and what to end. Sessions are never matched between connections."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_network_access import settings
from dotmac_network_access.models import AccessCounting, AccessSession

FIRST_REPORT = "first report"
#: Chosen by the step that brought in one counting connection (nac_0011).
UPGRADE = "upgrade"


class CountingRefused(ValueError):
    """The counting can't be moved so."""


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def _current(db: Session, tenant_id: UUID, nas_ref: str) -> AccessCounting | None:
    return db.scalar(
        select(AccessCounting)
        .where(
            AccessCounting.tenant_id == tenant_id,
            AccessCounting.nas_ref == nas_ref,
            AccessCounting.until_at.is_(None),
        )
        .with_for_update()
    )


def chosen(
    db: Session, *, tenant_id: UUID, nas_ref: str, connection_ref: str, at: datetime
) -> None:
    """The first connection that reports an access server counts it."""
    if db.scalar(
        select(AccessCounting.id)
        .where(
            AccessCounting.tenant_id == tenant_id,
            AccessCounting.nas_ref == nas_ref,
        )
        .limit(1)
    ):
        return
    from dotmac_kernel.db import conflict_savepoint

    try:
        with conflict_savepoint(db):
            db.add(
                AccessCounting(
                    tenant_id=tenant_id,
                    nas_ref=nas_ref,
                    connection_ref=connection_ref,
                    from_at=at,
                    chosen_by=FIRST_REPORT,
                )
            )
            db.flush()
    except IntegrityError:
        pass  # another connection's first report was in the same moment


def periods(db: Session, tenant_id: UUID) -> dict[str, list[AccessCounting]]:
    """Every access server's counting, oldest first."""
    found: dict[str, list[AccessCounting]] = {}
    for row in db.scalars(
        select(AccessCounting)
        .where(AccessCounting.tenant_id == tenant_id)
        .order_by(AccessCounting.from_at)
    ):
        found.setdefault(row.nas_ref, []).append(row)
    return found


def counted(
    rows: Sequence[AccessCounting], connection_ref: str, at: datetime
) -> AccessCounting | None:
    """The period that counts a report of ``connection_ref`` dated ``at``; None
    where it is not counted."""
    for row in rows:
        if row.connection_ref != connection_ref:
            continue
        # what came before the upgrade is never counted anew
        if row.chosen_by == UPGRADE and at < _aware(row.from_at):
            continue
        if row.counts_from is not None and at < _aware(row.counts_from):
            continue
        if row.until_at is not None and at >= _aware(row.until_at):
            continue
        return row
    return None


def move_counting(
    db: Session,
    *,
    tenant_id: UUID,
    nas_ref: str,
    connection_ref: str,
    actor_ref: str,
    now: datetime,
    at: datetime | None = None,
) -> None:
    """A person moves the counting of one access server, from ``at`` on. The
    former connection counts what is dated before it, the new one what is dated
    the set minutes after it; between them nothing counts. Never back in time:
    what was counted already would be counted again."""
    held = _current(db, tenant_id, nas_ref)
    if held is None:
        raise CountingRefused("no connection counts that access server")
    if held.connection_ref == connection_ref:
        raise CountingRefused("that connection counts it already")
    if held.counts_from is not None and _aware(held.counts_from) > now:
        raise CountingRefused("a move is still under way")
    if not db.scalar(
        select(AccessSession.id)
        .where(
            AccessSession.tenant_id == tenant_id,
            AccessSession.nas_ref == nas_ref,
            AccessSession.connection_ref == connection_ref,
        )
        .limit(1)
    ):
        raise CountingRefused("that connection never reported this access server")
    at = at or now
    if at < now:
        raise CountingRefused("never from a moment that is past")
    held.until_at = at
    db.flush()
    db.add(
        AccessCounting(
            tenant_id=tenant_id,
            nas_ref=nas_ref,
            connection_ref=connection_ref,
            from_at=at,
            counts_from=at
            + timedelta(minutes=settings.counting_gap_minutes(db, tenant_id)),
            chosen_by=actor_ref[:160],
        )
    )
    db.flush()


__all__ = [
    "FIRST_REPORT",
    "UPGRADE",
    "CountingRefused",
    "chosen",
    "counted",
    "move_counting",
    "periods",
]
