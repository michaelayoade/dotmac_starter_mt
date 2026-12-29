"""Taking in session reports and saying which counters went quiet."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, partner
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_resolver import resolve_value
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_usage.counting import (
    SessionReport,
    mark_no_stop,
    mark_unknown,
    read_place,
    take_in,
    upgraded_from,
)
from dotmac_usage.models import UsageFeedPlace
from dotmac_usage.settings import LOOKBACK_DAYS, STALE_HOURS

#: One link gives the feed, where the logins and their services run.
SESSION_FEED_POINT: Final = "usage.session_feed"


#: Kept reports read in one save: each takes two locks until it is saved.
GROUP: Final = 1000
#: A report's moment of keeping is not the order of saving: the saved place stays
#: this far behind the newest one read, and what is read again falls away.
OVERLAP: Final = timedelta(minutes=10)
#: How often a run asks for a moment before which every report is saved.
_ASKS: Final = 3
#: ``(moment of keeping, id)`` of the last report of a group.
Cursor = tuple[datetime, UUID]


@dataclass(frozen=True, slots=True)
class Group:
    reports: Sequence[tuple[SessionReport, UUID | None]]
    #: Where the group ended; None: nothing was left.
    last: Cursor | None
    #: Whether there may be more after it.
    more: bool


class SessionFeed(Protocol):
    """Where session reports come from."""

    def kept(
        self,
        db: Session,
        tenant_id: UUID,
        *,
        since: datetime | None,
        after: Cursor | None,
        limit: int,
        until: datetime | None = None,
    ) -> Group:
        """Up to ``limit`` reports in the order they were kept, of those kept
        before ``until`` where it is given."""
        ...

    def named_late(
        self,
        db: Session,
        tenant_id: UUID,
        since: datetime,
        *,
        made_since: datetime,
        after: Cursor | None,
        limit: int,
    ) -> Group:
        """Up to ``limit`` of the reports kept since ``since`` whose login was
        made only afterwards and since ``made_since``: they belonged to nobody
        when the reading place passed them."""
        ...

    def kept_up_to(self, db: Session, tenant_id: UUID) -> datetime | None:
        """A moment before which every report is saved; None: not known now, as
        one is still being saved. In its own save."""
        ...

    def ended_without_stop(
        self, db: Session, tenant_id: UUID, since: datetime
    ) -> Sequence[tuple[str, str]]:
        """``(source, session_ref)`` of sessions since then that are over and
        never said stop."""
        ...


_FEED: list[SessionFeed] = []


def bind_feed(feed: SessionFeed | None) -> None:
    _FEED[:] = [] if feed is None else [feed]


def _feed() -> SessionFeed | None:
    """The bound feed wins; else the running link's."""
    if _FEED:
        return _FEED[0]
    try:
        found: SessionFeed | None = partner(SESSION_FEED_POINT)
    except ContributionError:
        return None
    return found


def _number(db: Session, tenant_id: UUID, spec: Any) -> int:
    return int(str(resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id)))


def read_late(
    db: Session,
    tenant_id: UUID,
    feed: SessionFeed,
    *,
    since: datetime,
    made_since: datetime,
    now: datetime,
    after: Cursor | None = None,
    limit: int = GROUP,
) -> tuple[int, Cursor | None]:
    """Count one group of the reports whose login was made only after them. How
    many were counted, and where to go on; None: nothing is left."""
    group = feed.named_late(
        db, tenant_id, since, made_since=made_since, after=after, limit=limit
    )
    counted = take_in(db, tenant_id=tenant_id, reports=group.reports, now=now)
    return counted, group.last if group.more else None


def read_group(
    db: Session,
    tenant_id: UUID,
    feed: SessionFeed,
    *,
    since: datetime,
    now: datetime,
    after: Cursor | None = None,
    limit: int = GROUP,
    horizon: datetime | None = None,
    moves: bool = True,
) -> tuple[int, Cursor | None]:
    """Count one group of kept reports and save the place with it. How many were
    counted, and where to go on; None: nothing is left. ``moves`` False: the
    saved place stays, so what is read now is read again. A report with no
    moment of keeping is from before and is not read again: what stood on its
    counter comes with the session's next report."""
    place = db.scalar(
        select(UsageFeedPlace)
        .where(UsageFeedPlace.tenant_id == tenant_id)
        .with_for_update()
    )
    if place is None:
        place = UsageFeedPlace(
            tenant_id=tenant_id, countable_from=upgraded_from(db, tenant_id, now)
        )
        db.add(place)
    group = feed.kept(
        db, tenant_id, since=place.read_to, after=after, limit=limit, until=horizon
    )
    counted = take_in(db, tenant_id=tenant_id, reports=group.reports, now=now)
    if moves:
        # never past what may still be saved behind it; with nothing left,
        # everything up to there is read
        read = horizon or now
        if group.more and group.last is not None:
            read = min(_aware(group.last[0]), read)
        newest = read - OVERLAP
        if place.read_to is None or newest > _aware(place.read_to):
            place.read_to = newest
    db.flush()
    return counted, group.last if group.more else None


def _aware(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=UTC)


def count_usage(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    now = datetime.now(UTC)
    counted = 0
    busy = False
    feed = _feed()
    if feed is not None:
        # saves longer than the wait may follow one another: asked again
        horizon = None
        for _ in range(_ASKS):
            with sessions.transaction() as db:  # its own, ended at once
                horizon = feed.kept_up_to(db, tenant_id)
            if horizon is not None:
                break
        # still being saved: read what is there and leave the place
        busy = horizon is None
        with sessions.transaction() as db:
            made_since = read_place(db, tenant_id)
        after: Cursor | None = None
        # logins made since the last reading: their earlier reports, first
        while made_since is not None:
            with sessions.transaction() as db:
                since = now - timedelta(days=_number(db, tenant_id, LOOKBACK_DAYS))
                group, after = read_late(
                    db,
                    tenant_id,
                    feed,
                    since=since,
                    made_since=made_since,
                    now=now,
                    after=after,
                )
            counted += group
            if after is None:
                break
        while True:
            with sessions.transaction() as db:
                since = now - timedelta(days=_number(db, tenant_id, LOOKBACK_DAYS))
                group, after = read_group(
                    db,
                    tenant_id,
                    feed,
                    since=since,
                    now=now,
                    after=after,
                    horizon=horizon or now,
                    moves=not busy,
                )
            counted += group
            if after is None:
                break
    with sessions.transaction() as db:
        if feed is not None:
            since = now - timedelta(days=_number(db, tenant_id, LOOKBACK_DAYS))
            for source, ref in feed.ended_without_stop(db, tenant_id, since):
                mark_no_stop(db, tenant_id=tenant_id, source=source, session_ref=ref)
        quiet = mark_unknown(
            db,
            tenant_id=tenant_id,
            now=now,
            stale_hours=_number(db, tenant_id, STALE_HOURS),
        )
    return JobOutcome(
        detail="no_feed" if feed is None else "busy" if busy else None,
        counters={"counted": counted, "not_known": quiet},
    )


__all__ = [
    "GROUP",
    "SESSION_FEED_POINT",
    "Group",
    "SessionFeed",
    "bind_feed",
    "count_usage",
    "read_group",
    "read_late",
    "read_place",
]
