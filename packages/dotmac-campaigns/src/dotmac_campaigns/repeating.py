"""A campaign that goes out again every day, week or month, until stopped.

Each time is a campaign of its own, with the people who agree on that day. The
first one carries the rhythm: pausing, cancelling or stopping it ends the
repeats. Times missed while nothing ran are skipped, never sent in a burst.
"""

from __future__ import annotations

import calendar
from datetime import UTC, date, datetime, timedelta
from typing import Final
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import acting
from dotmac_kernel.display import company_zone
from dotmac_kernel.settings_resolver import resolve
from dotmac_party import agreed_addresses
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_campaigns import dated, service
from dotmac_campaigns.audience import take_agreed
from dotmac_campaigns.contracts import (
    CampaignKind,
    CampaignStatus,
    CreateCampaign,
    DeliveryState,
    SequenceStep,
)
from dotmac_campaigns.models import Campaign, CampaignRevision, CampaignStep
from dotmac_campaigns.sender import may_still_send
from dotmac_campaigns.settings import ADDRESS_DAYS, EVIDENCE_DAYS

__all__ = ["EVERY", "REPEATED", "arm", "occurrence", "repeat_due"]

#: "date": every day, to those whose own date falls then.
EVERY: Final = ("day", "week", "month", "date")
REPEATED: Final = "campaigns.campaign.repeated"
_REPEATS_FROM: Final = (
    CampaignStatus.SCHEDULED.value,
    CampaignStatus.SENDING.value,
    CampaignStatus.COMPLETED.value,
)


def occurrence(anchor: datetime, every: str, count: int, zone: str | None) -> datetime:
    """The ``count``-th time after ``anchor``, at the same clock time there. A
    month without the day takes its last day."""
    local = anchor.astimezone(ZoneInfo(zone or "UTC"))
    if every in ("day", "date"):
        return (local + timedelta(days=count)).astimezone(UTC)
    if every == "week":
        return (local + timedelta(weeks=count)).astimezone(UTC)
    if every != "month":
        raise ValueError(f"unknown repeat {every!r}")
    month = local.month - 1 + count
    year, month = local.year + month // 12, month % 12 + 1
    day = min(local.day, calendar.monthrange(year, month)[1])
    return local.replace(year=year, month=month, day=day).astimezone(UTC)


def _revision(db: Session, campaign: Campaign) -> CampaignRevision:
    found = db.scalar(
        select(CampaignRevision)
        .where(
            CampaignRevision.tenant_id == campaign.tenant_id,
            CampaignRevision.campaign_id == campaign.id,
        )
        .order_by(CampaignRevision.revision_number.desc())
        .limit(1)
    )
    if found is None:
        raise service.CampaignError("fault: campaign has no revision")
    return found


def _steps(db: Session, campaign: Campaign) -> list[CampaignStep]:
    return list(
        db.scalars(
            select(CampaignStep)
            .where(
                CampaignStep.tenant_id == campaign.tenant_id,
                CampaignStep.revision_id == _revision(db, campaign).id,
            )
            .order_by(CampaignStep.position)
        )
    )


def _past(last: date | None, when: datetime, zone: str | None) -> bool:
    return last is not None and when.astimezone(ZoneInfo(zone or "UTC")).date() > last


def arm(db: Session, campaign: Campaign) -> None:
    """Set the first repeat, when a campaign that repeats is planned."""
    if not campaign.repeat_every or campaign.scheduled_at is None:
        return
    zone = _revision(db, campaign).timezone
    anchor = campaign.scheduled_at
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=UTC)
    campaign.repeat_anchor = anchor
    # on people's dates the first day counts too
    first = 0 if campaign.repeat_every == "date" and anchor > datetime.now(UTC) else 1
    campaign.repeat_count = first
    when = occurrence(anchor, campaign.repeat_every, first, zone)
    campaign.next_run_at = None if _past(campaign.repeat_until, when, zone) else when


def _again(db: Session, source: Campaign, now: datetime) -> None:
    tenant_id = source.tenant_id
    revision = _revision(db, source)
    if source.repeat_every == "date":
        local = ZoneInfo(revision.timezone or str(company_zone(db, tenant_id)))
        anchor = source.repeat_anchor
        assert anchor is not None
        if anchor.tzinfo is None:
            anchor = anchor.replace(tzinfo=UTC)
        people = dated.due(
            db,
            source,
            revision.channel,
            now.astimezone(local).date(),
            anchor.astimezone(local).date(),
        )
    else:
        people = agreed_addresses(db, tenant_id, revision.channel)
    details: dict[str, object] = {"time": source.repeat_count, "people": len(people)}
    if people:
        steps = _steps(db, source)

        def kept(spec: object) -> timedelta:
            return timedelta(days=resolve(db, spec, tenant_id=tenant_id))  # type: ignore[arg-type]

        key = f"repeat:{source.id}:{source.repeat_count}"
        made = service.create_campaign(
            db,
            tenant_id=tenant_id,
            command=CreateCampaign(
                code=f"{source.code[:72]}-{source.repeat_count + 1}",
                name=source.name,
                kind=CampaignKind(revision.kind),
                channel=revision.channel,
                timezone=revision.timezone,
                scheduled_at=now,
                send_window_start=revision.send_window_start,
                send_window_end=revision.send_window_end,
                sender_key=revision.sender_key,
                steps=tuple(
                    SequenceStep(
                        step.position,
                        timedelta(seconds=step.delay_seconds),
                        step.template_slug,
                        step.template_channel,
                        frozenset(DeliveryState(s) for s in step.advance_on),
                    )
                    for step in steps
                ),
                evidence_expires_at=now + kept(EVIDENCE_DAYS),
                pii_expires_at=now + kept(ADDRESS_DAYS),
            ),
            idempotency_key=key,
            idempotency_expires_at=now + timedelta(days=1),
            recorded_at=now,
        )
        made.repeated_from = source.id
        # the yes covers every repeat, with the words it was given for
        for new, old in zip(_steps(db, made), steps, strict=True):
            new.approved_words = old.approved_words
        made.marketing_campaign_id = source.marketing_campaign_id
        made.connection_id = source.connection_id
        made.link_page = source.link_page
        made.sent_by_party_id = source.sent_by_party_id
        take_agreed(db, tenant_id, made.id, revision.channel, people, now)
        # here, not at the top: sending imports this module
        from dotmac_campaigns.manifest import module
        from dotmac_campaigns.sending import Timers

        # nobody pressed "Plan": the time of the next one has come
        with acting(db, module, Campaign, "plan", cause="repeats"):
            service.schedule_campaign(
                db,
                tenant_id=tenant_id,
                campaign_id=made.id,
                timers=Timers(),
                idempotency_key=f"{key}:plan",
                idempotency_expires_at=now + timedelta(days=1),
                recorded_at=now,
            )
        details["campaign"] = str(made.id)
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="system",
        actor_id="campaigns.send_due",
        action=REPEATED,
        entity_type="campaign",
        entity_id=str(source.id),
        details=details,
    )


def repeat_due(db: Session, tenant_id: UUID, now: datetime, limit: int = 20) -> int:
    """One run for every campaign whose time has come."""
    sources = db.scalars(
        select(Campaign)
        .where(
            Campaign.tenant_id == tenant_id,
            Campaign.next_run_at <= now,
            Campaign.status.in_(_REPEATS_FROM),
        )
        .order_by(Campaign.next_run_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    ).all()
    ran = 0
    for source in sources:
        # its sender's rights, asked for every run; without them it waits here
        from dotmac_campaigns import series
        from dotmac_campaigns.sending import tell_waiting

        if not may_still_send(db, tenant_id, source, now):
            tell_waiting(db, tenant_id, source, now)
            continue
        # the number allowed and the days addresses are kept may have changed
        kept = timedelta(days=resolve(db, ADDRESS_DAYS, tenant_id=tenant_id))
        if why := series.check(db, source, now, until=now + kept):
            tell_waiting(db, tenant_id, source, now, str(why))
            continue
        ran += 1
        _again(db, source, now)
        zone = _revision(db, source).timezone
        every, anchor = source.repeat_every, source.repeat_anchor
        assert every is not None and anchor is not None
        if anchor.tzinfo is None:
            anchor = anchor.replace(tzinfo=UTC)
        count = source.repeat_count + 1
        when = occurrence(anchor, every, count, zone)
        while when <= now:
            count += 1
            when = occurrence(anchor, every, count, zone)
        source.repeat_count = count
        source.next_run_at = None if _past(source.repeat_until, when, zone) else when
    db.flush()
    return ran
