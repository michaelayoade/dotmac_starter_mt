"""Later messages of one mailing: "Add a later message" on a draft makes a new
version of it with one message more, sent the set days after the one before to
whoever that one reached. One press then reaches somebody more than once, so
each message must carry its own way to stop, and the last must leave while that
way still works."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_template_studio import published_words
from sqlalchemy.orm import Session

from dotmac_campaigns import service
from dotmac_campaigns.contracts import (
    CampaignKind,
    DeliveryState,
    ReviseCampaign,
    SequenceStep,
)
from dotmac_campaigns.models import Campaign
from dotmac_campaigns.sending import NO_STOP, NOT_ONE_LINE, no_way_to_stop
from dotmac_campaigns.settings import SERIES_MESSAGES

__all__ = [
    "REFUSALS",
    "add_later_message",
    "check",
    "messages",
    "refusal",
]

#: The link to stop dies with the address: the last message leaves this long
#: before, at the least.
_STOP_LINK_DAYS: Final = 30
_DAY: Final = 86400
_MOST_DAYS: Final = 365

NOT_A_SERIES: Final = T(
    "campaigns.series.not_here",
    "Only a draft marketing mailing with a fixed list can have later messages",
)
TOO_MANY: Final = T(
    "campaigns.series.too_many",
    "That is more messages than one mailing may have (see the campaign settings)",
)
TOO_LATE: Final = T(
    "campaigns.series.too_late",
    "The last message would leave too near the day the addresses are cleared, "
    "and its way to stop would not work",
)
NO_TEXT: Final = T(
    "campaigns.series.no_text",
    "Choose a published template of this channel, and whole days from 1 to 365",
)
REFUSALS: Final = (
    NOT_A_SERIES,
    NO_STOP,
    NOT_ONE_LINE,
    TOO_MANY,
    TOO_LATE,
    NO_TEXT,
)


def refusal(
    db: Session,
    row: Campaign,
    channel: str,
    delays: Sequence[int],
    now: datetime,
    *,
    until: datetime | None = None,
) -> T | None:
    """Why a mailing with these seconds between its messages can't go, or
    nothing. Asked at the press and again at "Plan" and "Send now": the day it
    is sent and the settings can still change. ``until``: when the addresses
    are cleared, where that is not this mailing's own day (a repeat's)."""
    if len(delays) < 2:
        return None
    if len(delays) > int(resolve(db, SERIES_MESSAGES, tenant_id=row.tenant_id)):
        return TOO_MANY
    start = max(service._as_utc(row.scheduled_at) if row.scheduled_at else now, now)
    last = start + timedelta(seconds=sum(delays))
    cleared = until or service._as_utc(row.pii_expires_at)
    if last > cleared - timedelta(days=_STOP_LINK_DAYS):
        return TOO_LATE
    return None


def messages(db: Session, row: Campaign) -> list[tuple[int, str, int]]:
    """(number, template, days after the one before) of the latest version."""
    revision = service._revision(db, row.tenant_id, row)
    return [
        (step.position + 1, step.template_slug or "", step.delay_seconds // _DAY)
        for step in service._steps(db, row.tenant_id, revision.id)
    ]


def check(
    db: Session, row: Campaign, now: datetime, *, until: datetime | None = None
) -> T | None:
    """Why the mailing as it stands can't go: a marketing message without its
    way to stop, or what `refusal` says of a series."""
    revision = service._revision(db, row.tenant_id, row)
    steps = service._steps(db, row.tenant_id, revision.id)
    if revision.kind != CampaignKind.SERVICE.value and (
        why := no_way_to_stop(
            db,
            row.tenant_id,
            revision.channel,
            row.connection_id,
            [step.template_slug for step in steps],
        )
    ):
        return why
    delays = [step.delay_seconds for step in steps]
    return refusal(db, row, revision.channel, delays, now, until=until)


def add_later_message(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(Campaign, record_id)
    if (
        row is None
        or row.tenant_id != ctx.tenant_id
        or row.status != "draft"
        or row.date_code
        or row.repeat_every == "date"
    ):
        raise ActionRefused(NOT_A_SERIES)
    before = service._revision(ctx.db, ctx.tenant_id, row)
    if before.kind == CampaignKind.SERVICE.value:
        raise ActionRefused(NOT_A_SERIES)
    slug = str(values.get("template") or "").strip()
    try:
        days = int(str(values.get("days") or ""))
    except ValueError:
        raise ActionRefused(NO_TEXT) from None
    if not 1 <= days <= _MOST_DAYS or not slug:
        raise ActionRefused(NO_TEXT)
    if not published_words(ctx.db, ctx.tenant_id, slug, before.channel):
        raise ActionRefused(NO_TEXT)
    steps = service._steps(ctx.db, ctx.tenant_id, before.id)
    now = datetime.now(UTC)
    delays = [step.delay_seconds for step in steps] + [days * _DAY]
    slugs = [step.template_slug for step in steps] + [slug]
    if why := no_way_to_stop(
        ctx.db, ctx.tenant_id, before.channel, row.connection_id, slugs
    ):
        raise ActionRefused(why)
    if why := refusal(ctx.db, row, before.channel, delays, now):
        raise ActionRefused(why)
    kept = tuple(
        SequenceStep(
            step.position,
            timedelta(seconds=step.delay_seconds),
            step.template_slug,
            step.template_channel,
            frozenset(DeliveryState(state) for state in step.advance_on),
        )
        for step in steps
    )
    # on from a message that was taken or arrived; never from one that failed,
    # bounced or was stopped
    added = SequenceStep(
        len(steps),
        timedelta(days=days),
        slug,
        before.channel,
        frozenset({DeliveryState.ACCEPTED, DeliveryState.DELIVERED}),
    )
    scheduled, ends = row.scheduled_at, before.delivery_expires_at
    service.revise_campaign(
        ctx.db,
        tenant_id=ctx.tenant_id,
        campaign_id=row.id,
        command=ReviseCampaign(
            name=row.name,
            kind=CampaignKind.NURTURE,
            channel=before.channel,
            timezone=before.timezone,
            scheduled_at=service._as_utc(scheduled) if scheduled else None,
            send_window_start=before.send_window_start,
            send_window_end=before.send_window_end,
            sender_key=before.sender_key,
            steps=(*kept, added),
            evidence_expires_at=service._as_utc(row.evidence_expires_at),
            pii_expires_at=service._as_utc(row.pii_expires_at),
            delivery_expires_at=service._as_utc(ends) if ends else None,
        ),
        idempotency_key=f"add_later:{row.id}:{before.id}",
        idempotency_expires_at=now + timedelta(days=1),
        recorded_at=now,
    )
