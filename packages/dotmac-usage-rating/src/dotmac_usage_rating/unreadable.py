"""Rated use whose service reference is no service's id, kept from before the
door refused it. Nothing asks a charge for it. Each is listed until a person
says which service and month it is, or that it is not to be charged. Nothing is
guessed, and saying the service charges nothing by itself."""

from __future__ import annotations

from datetime import UTC, date, datetime
from uuid import UUID

from dotmac_kernel.app_health import (
    NOT_WORKING,
    WORKING,
    HealthContext,
    HealthLine,
    HealthSection,
)
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.display import company_day
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_usage_rating.jobs import can_ask
from dotmac_usage_rating.models import MonthState, RatedUsageObligation, UsageMonth
from dotmac_usage_rating.months import _rated, keep
from dotmac_usage_rating.periods import (
    is_settled,
    late_from,
    reference,
    settled_months,
)

AUDIT_ASSIGNED = "usage_rating.rated_usage.assign"
AUDIT_SET_ASIDE = "usage_rating.rated_usage.set_aside"
_WHY = "the service reference is no service's id: nothing is charged"
_SHOWN = 50


class NotSettled(ValueError):
    """Why a person's choice can't be taken, in words."""


class ByHand(NotSettled):
    """No press here could charge that month of that service, or the nightly
    run would ask it without one."""


def readable(value: str) -> bool:
    try:
        UUID(value)
    except ValueError:
        return False
    return True


def waiting_use(db: Session, tenant_id: UUID) -> list[RatedUsageObligation]:
    row = RatedUsageObligation
    open_ones = (row.tenant_id == tenant_id, row.set_aside_at.is_(None))
    refs = db.scalars(select(row.service_reference).where(*open_ones).distinct())
    bad = [value for value in refs if not readable(value)]
    if not bad:
        return []
    return list(
        db.scalars(
            select(row)
            .where(*open_ones, row.service_reference.in_(bad))
            .order_by(row.usage_occurred_at, row.id)
        )
    )


def _held(db: Session, tenant_id: UUID, use_id: UUID) -> RatedUsageObligation:
    row = db.scalar(
        select(RatedUsageObligation)
        .where(
            RatedUsageObligation.tenant_id == tenant_id,
            RatedUsageObligation.id == use_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or row.set_aside_at or readable(row.service_reference):
        raise NotSettled("This use waits for nothing.")
    return row


def assign(
    db: Session,
    *,
    tenant_id: UUID,
    actor: UUID,
    use_id: UUID,
    service_id: UUID,
    month: date,
) -> None:
    """It is this service's use of this month. The month then waits for the
    press that shows the amount and charges it."""
    row = _held(db, tenant_id, use_id)
    first = month.replace(day=1)
    left = db.scalar(
        select(UsageMonth.id).where(
            UsageMonth.tenant_id == tenant_id,
            UsageMonth.service_id == service_id,
            UsageMonth.period_start == first,
            or_(UsageMonth.state == MonthState.prepaid_left_out, is_settled()),
        )
    )
    if left or _rated(db, tenant_id, service_id, first):
        # one amount for a month of a service: never booked twice
        raise NotSettled("That month of that service is already settled.")
    today = company_day(db, tenant_id, datetime.now(UTC))
    if not can_ask(db, tenant_id, service_id, first) or first >= late_from(
        db, tenant_id, today
    ):
        raise ByHand(
            'Put it on an invoice by hand and choose "Do not charge": this month '
            "can't be charged by a press here."
        )
    was = row.service_reference
    row.service_reference = str(service_id)
    row.usage_reference = reference(service_id, first, 1)
    db.flush()
    keep(db, tenant_id, service_id, first, MonthState.waits_for_press)
    # asked again with the month held: a run may have settled it meanwhile
    if first in settled_months(db, tenant_id, service_id):
        raise NotSettled("That month of that service is already settled.")
    _record(db, tenant_id, actor, AUDIT_ASSIGNED, row.id, was=was)


def set_aside(
    db: Session, *, tenant_id: UUID, actor: UUID, use_id: UUID, why: str
) -> None:
    row = _held(db, tenant_id, use_id)
    if not why.strip():
        raise NotSettled("Say why.")
    row.set_aside_at = datetime.now(UTC)
    row.set_aside_why, row.set_aside_by = why.strip()[:400], actor
    db.flush()
    _record(db, tenant_id, actor, AUDIT_SET_ASIDE, row.id)


def _record(
    db: Session,
    tenant_id: UUID,
    actor: UUID,
    action: str,
    use_id: UUID,
    **details: object,
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_party_id=actor,
        actor_type="user",
        actor_id=str(actor),
        action=action,
        entity_type="rated_usage",
        entity_id=str(use_id),
        details=dict(details),
    )


def _lines(context: HealthContext) -> list[HealthLine]:
    if context.tenant_id is None:
        return []
    found = waiting_use(context.db, context.tenant_id)
    if not found:
        return [HealthLine("use", "0", WORKING)]
    lines = [HealthLine("use", f"{len(found)}: {_WHY}", NOT_WORKING)]
    lines.extend(
        HealthLine(
            f"{row.service_reference}: {row.net_amount} {row.currency}",
            str(row.id),
            NOT_WORKING,
            row.usage_occurred_at,
            of_record="usage_rating.rated_usage",
        )
        for row in found[:_SHOWN]
    )
    return lines


SECTION = HealthSection(
    "usage_rating.unreadable",
    LocalizedText("usage_rating.health.unreadable", "Use that can't be charged"),
    _lines,
    order=77,
    alarm="workday",
)

__all__ = [
    "AUDIT_ASSIGNED",
    "AUDIT_SET_ASIDE",
    "SECTION",
    "ByHand",
    "NotSettled",
    "assign",
    "readable",
    "set_aside",
    "waiting_use",
]
