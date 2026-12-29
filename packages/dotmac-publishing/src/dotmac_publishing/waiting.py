"""A send that ended without an answer: whoever pressed "Publish" is told, and
it stands on "What waits for me" until a person says what is at the channel.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.page_addresses import outside_address, page_of
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.waiting import LIMIT, MINE, MyTeam, WorkItem, WorkRows
from sqlalchemy import select

from dotmac_publishing.lifecycle import DeliveryState, PublicationState
from dotmac_publishing.models import (
    PublicationAttempt,
    PublicationDelivery,
    PublicationRelease,
)
from dotmac_publishing.settings import HOURS_TO_WAIT

__all__ = [
    "NOTICE",
    "SENDS",
    "TARGETS_POINT",
    "TEXT",
    "latest",
    "partners",
    "still_due",
    "tell",
    "unanswered",
]

#: ``Partner(code, target)``: ``target.offered(db, tenant_id)`` gives
#: ``(ref, label)`` of every connection that can be published to now;
#: ``target.waits_for_person(db, tenant_id, attempt_id)`` whether a hand-over
#: was never answered and will not be tried again by itself;
#: ``target.close(db, tenant_id, attempt_id, published, actor_id)`` closes the
#: old send once a person has spoken or tries again (False while it is being
#: sent); ``target.take_back(db, tenant_id, attempt_id, actor_id)`` is True when
#: the connection hasn't had it and now never will; ``target.going(...)`` whether
#: it is being sent this moment.
TARGETS_POINT: Final = "publishing.targets"

_CODE: Final = "publishing.unanswered"
NOTICE: Final = NoticeDeclaration(
    code=_CODE,
    label="A post was sent and nothing answered",
    variables=("title", "link"),
    audiences=("asker",),
    outside=(),
    else_right="publishing.release.change",
    channels=("screen", "email"),
    sample={"title": "Made-up news", "link": "/"},
)
TEXT: Final = MessageText(
    _CODE,
    "No answer: {title}",
    "{title} was sent and nothing answered. Look at the channel and say "
    "whether it is there: {link}",
)
SCREEN_TEXT: Final = replace(TEXT, channel="screen")


def partners(point: str) -> list[Any]:
    try:
        return [one.target for one in active_contributions(point)]  # type: ignore[attr-defined]
    except ContributionError:
        return []


def _late(db: Any, tenant_id: UUID, since: datetime, now: datetime) -> bool:
    hours = int(resolve(db, HOURS_TO_WAIT, tenant_id=tenant_id))
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    return now - since > timedelta(hours=hours)


def _since(attempt: PublicationAttempt, release: PublicationRelease) -> datetime:
    """A first try counts from the time it was wanted; a later one from when
    somebody asked for it."""
    return (
        release.requested_for if attempt.attempt_number == 1 else attempt.requested_at
    )


def still_due(db: Any, tenant_id: UUID, attempt_id: UUID, now: datetime) -> bool:
    """Asked before a hand-over. The release is held, so that a cancellation and
    a hand-over can't both happen."""
    attempt = db.get(PublicationAttempt, attempt_id)
    if attempt is None or attempt.tenant_id != tenant_id:
        return False
    release = db.scalar(
        select(PublicationRelease)
        .join(PublicationDelivery)
        .where(PublicationDelivery.id == attempt.publication_delivery_id)
        .with_for_update(of=PublicationRelease)
    )
    db.refresh(attempt)
    return (
        release is not None
        and attempt.state == DeliveryState.INTENT_PUBLISHED
        and not _late(db, tenant_id, _since(attempt, release), now)
    )


def latest(db: Any, tenant_id: UUID, delivery_id: UUID) -> PublicationAttempt | None:
    return db.scalar(
        select(PublicationAttempt)
        .where(
            PublicationAttempt.tenant_id == tenant_id,
            PublicationAttempt.publication_delivery_id == delivery_id,
        )
        .order_by(PublicationAttempt.attempt_number.desc())
        .limit(1)
    )


def unanswered(db: Any, tenant_id: UUID, release: PublicationRelease) -> list[UUID]:
    """The attempts a person has to settle: nothing answered and nothing will try
    again, or on their way longer than the set hours."""
    now = datetime.now(UTC)
    found = []
    for delivery in release.deliveries:
        if delivery.state not in (
            DeliveryState.INTENT_PUBLISHED,
            DeliveryState.ACCEPTED,
        ):
            continue
        attempt = latest(db, tenant_id, delivery.id)
        if attempt is None:
            continue
        asked = partners(TARGETS_POINT)
        if any(one.waits_for_person(db, tenant_id, attempt.id) for one in asked) or (
            _late(db, tenant_id, _since(attempt, release), now)
            and not any(one.going(db, tenant_id, attempt.id) for one in asked)
        ):
            found.append(attempt.id)
    return found


def _open(db: Any, tenant_id: UUID, *where: Any) -> list[PublicationRelease]:
    return list(
        db.scalars(
            select(PublicationRelease)
            .where(
                PublicationRelease.tenant_id == tenant_id,
                PublicationRelease.state == PublicationState.DISPATCHING,
                *where,
            )
            .order_by(PublicationRelease.requested_for)
            .limit(LIMIT)
        )
    )


def tell(db: Any, tenant_id: UUID, now: datetime) -> None:
    """Once for each attempt, to who pressed. Looked for by the job, so that
    every road to "unknown" is caught (an answer that says so, a lease that ran
    out)."""
    for release in _open(db, tenant_id):
        for attempt in unanswered(db, tenant_id, release):
            # what the connection hasn't had is taken back: it never goes late
            for partner in partners(TARGETS_POINT):
                partner.take_back(db, tenant_id, attempt)
            try:
                who = UUID(release.actor_ref)
            except ValueError:
                continue
            path = page_of(str(release.id), kind="publication_release")
            raise_notice(
                db,
                tenant_id,
                _CODE,
                key=f"{_CODE}:{attempt}",
                values={
                    "title": release.title,
                    "link": outside_address(db, tenant_id, path),
                },
                audiences={"asker": [who]},
                now=now,
            )


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    if view != MINE:
        return []
    return [
        WorkItem(
            source=_CODE,
            record_id=str(release.id),
            title=f"No answer yet: {release.title}",
            kind=PublicationRelease.__kind__.name,  # type: ignore[attr-defined]
            held=view,
            href=page_of(str(release.id), kind="publication_release"),
            since=release.created_at,
        )
        for release in _open(
            ctx.db, ctx.tenant_id, PublicationRelease.actor_ref == str(ctx.actor_id)
        )
        if unanswered(ctx.db, ctx.tenant_id, release)
    ]


SENDS: Final = WorkRows(_CODE, _rows, model=PublicationRelease)
