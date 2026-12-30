"""Today, where the organisation is.

Exact moments are stored in UTC. Anything counted in DAYS (a due date, a
delegation's first and last day, "overdue") uses the calendar date in the
organisation's display time zone, the kernel setting `display.timezone`, which
is UTC when unset.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta, tzinfo
from uuid import UUID

from sqlalchemy.orm import Session


def organisation_zone(db: Session, tenant_id: UUID) -> tzinfo:
    # Imported here: the kernel's display seam pulls in the web and settings
    # stacks, which importing this module's manifest must not.
    from dotmac_kernel.display import load_display

    return load_display(db, tenant_id).timezone


def organisation_today(db: Session, tenant_id: UUID) -> date:
    return datetime.now(organisation_zone(db, tenant_id)).date()


def period_start(db: Session, tenant_id: UUID, period: str) -> datetime:
    """The instant the current calendar `day`, `week` (from Monday), `month`,
    `quarter` or `year` began where the organisation is, in UTC."""
    zone = organisation_zone(db, tenant_id)
    today = datetime.now(zone).date()
    first = {
        "day": today,
        "week": today - timedelta(days=today.weekday()),
        "month": today.replace(day=1),
        "quarter": date(today.year, 3 * ((today.month - 1) // 3) + 1, 1),
        "year": date(today.year, 1, 1),
    }[period]
    return datetime.combine(first, time(), tzinfo=zone).astimezone(UTC)
