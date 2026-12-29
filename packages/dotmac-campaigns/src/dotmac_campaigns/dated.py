"""Who a campaign "on a date of each person" goes to on a day.

Worked out again every day: whose date falls then, among whom the campaign
chose, less those left out, who said yes on its channel. One message a person,
date and year, at most so many a day. A day missed longer ago than the setting
is not made up for.
"""

from __future__ import annotations

from datetime import date, timedelta
from uuid import UUID

from dotmac_kernel.settings_resolver import resolve
from dotmac_party import agreed_addresses, dates
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_campaigns.models import Campaign, CampaignDateSend
from dotmac_campaigns.settings import DATE_DAILY_LIMIT, DATE_LATE_DAYS, LEAP_DAY

__all__ = ["due", "upcoming", "years_of"]


def years_of(said: str | None) -> frozenset[int]:
    """As "1, 5, 10"; ValueError where it isn't whole numbers above nought."""
    found = frozenset(int(part) for part in (said or "").split(",") if part.strip())
    if any(number < 1 for number in found):
        raise ValueError("years count from one")
    return found


def _on(db: Session, campaign: Campaign, day: date) -> dict[UUID, int]:
    """``{party: year of the date}`` for those due on ``day``, before consent."""
    held = dates.DATES.get(campaign.date_code or "")
    if held is None:
        return {}
    tenant_id = campaign.tenant_id
    event = dates.event_day(day, campaign.date_days_after)
    leap = str(resolve(db, LEAP_DAY, tenant_id=tenant_id))
    only = years_of(campaign.date_years)
    found = {}
    for party, was in held.on(db, tenant_id, event, leap).items():
        number = event.year - was.year
        # not on the day it began: an anniversary is a year on at least
        if held.yearly and (number < 1 or (only and number not in only)):
            continue
        found[party] = event.year
    if not found:
        return {}
    ids = list(found)
    kept = set(ids)
    for code, value in (campaign.date_narrow or {}).items():
        narrow = dates.NARROWS.get(code)
        # a choice whose owner is gone keeps nobody, never everybody
        kept &= narrow.keep(db, tenant_id, ids, value) if narrow else set()
    also = set(campaign.date_also or ())
    for code, leave in dates.LEAVES.items():
        if code not in also:
            kept -= leave.drop(db, tenant_id, ids)
    return {party: year for party, year in found.items() if party in kept}


def _sent(db: Session, campaign: Campaign, people: dict[UUID, int]) -> set[UUID]:
    rows = db.execute(
        select(CampaignDateSend.party_id, CampaignDateSend.year).where(
            CampaignDateSend.tenant_id == campaign.tenant_id,
            CampaignDateSend.date_code == campaign.date_code,
            CampaignDateSend.party_id.in_(list(people)),
        )
    )
    return {party for party, year in rows if people[party] == year}


def due(
    db: Session, campaign: Campaign, channel: str, today: date, began: date
) -> list[tuple[UUID, str]]:
    """``(party, address)`` to write to now, noted as written to. Never more
    than the day's limit, counting what already went today."""
    tenant_id = campaign.tenant_id
    late = int(resolve(db, DATE_LATE_DAYS, tenant_id=tenant_id))
    wanted: dict[UUID, int] = {}
    for back in range(late, -1, -1):
        day = today - timedelta(days=back)
        if day >= began:
            wanted.update(_on(db, campaign, day))
    if not wanted:
        return []
    done = _sent(db, campaign, wanted)
    limit = int(resolve(db, DATE_DAILY_LIMIT, tenant_id=tenant_id))
    limit = min(limit, campaign.date_daily_limit or limit)
    already = db.scalar(
        select(func.count())
        .select_from(CampaignDateSend)
        .where(
            CampaignDateSend.tenant_id == tenant_id,
            CampaignDateSend.campaign_id == campaign.id,
            CampaignDateSend.sent_on == today,
        )
    )
    people = [
        (party, address)
        for party, address in agreed_addresses(db, tenant_id, channel)
        if party in wanted and party not in done
    ][: max(limit - int(already or 0), 0)]
    for party, _ in people:
        db.add(
            CampaignDateSend(
                tenant_id=tenant_id,
                campaign_id=campaign.id,
                date_code=campaign.date_code,
                party_id=party,
                year=wanted[party],
                sent_on=today,
            )
        )
    db.flush()
    return people


def upcoming(
    db: Session, campaign: Campaign, channel: str, today: date, days: int
) -> int:
    """How many would be written to in the next ``days``: a number only."""
    agreed = {party for party, _ in agreed_addresses(db, campaign.tenant_id, channel)}
    found: set[UUID] = set()
    for ahead in range(days):
        people = _on(db, campaign, today + timedelta(days=ahead))
        if people:
            found |= (set(people) & agreed) - _sent(db, campaign, people)
    return len(found)
