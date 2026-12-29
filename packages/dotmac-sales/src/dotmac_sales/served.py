"""Telling who asked to be told when their place is served, once, and deleting
the ask after the time set. Part of the sales with papers (notices)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.keeping_times import removal_held
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales import coverage, served_stop
from dotmac_sales.messages import NOW_SERVED, WILL_TELL, NoticeType, send_served
from dotmac_sales.models import Lead
from dotmac_sales.settings import TELL_KEPT_MONTHS

_PER_RUN: Final = 500


def _send(db: Session, lead: Lead, notice: NoticeType) -> bool:
    stop = served_stop.link(db, lead.tenant_id, lead.id)
    if stop is None or lead.party_id is None or lead.tell_when_served_at is None:
        return False
    return send_served(db, lead, notice, stop)


def can_tell(db: Session, tenant_id: UUID) -> bool:
    """No message can carry its stop link without the application's address."""
    return bool(app_address(db, tenant_id))


def asked(db: Session, tenant_id: UUID, lead: Any) -> None:
    """Said at once, so the way to stop it is in their hands."""
    _send(db, lead, WILL_TELL)


def tell(db: Session, tenant_id: UUID, now: datetime) -> tuple[int, int]:
    """``(told, forgotten)``. Told only where coverage now answers yes for the
    lead's own area; anything else waits."""
    months = int(resolve(db, TELL_KEPT_MONTHS, tenant_id=tenant_id))
    before = now - timedelta(days=months * 365 // 12)
    told = forgotten = 0
    past = (
        select(Lead)
        .where(
            Lead.tenant_id == tenant_id,
            Lead.tell_when_served_at.is_not(None),
            Lead.tell_when_served_at < before,
        )
        .limit(_PER_RUN)
        .with_for_update(skip_locked=True)
    )
    # a legal hold keeps what was asked
    for lead in () if removal_held(db, tenant_id) else db.scalars(past).all():
        served_stop.forget(db, lead, "kept the time set")
        forgotten += 1
    for lead in db.scalars(
        select(Lead)
        .where(
            Lead.tenant_id == tenant_id,
            Lead.tell_when_served_at.is_not(None),
            Lead.tell_when_served_told_at.is_(None),
            Lead.installation_place_id.is_not(None),
        )
        .order_by(Lead.coverage_asked_on, Lead.id)
        .limit(_PER_RUN)
        .with_for_update(skip_locked=True)
    ).all():
        point = (
            None
            if lead.installation_latitude is None
            else (
                float(lead.installation_latitude),
                float(lead.installation_longitude),
            )
        )
        found = coverage.ask(db, tenant_id, lead.installation_place_id, point)
        # asked longest ago first, so a long list is gone through
        lead.coverage_asked_on = company_day(db, tenant_id, now)
        if found is None:
            continue
        lead.coverage_answer = found.reachable
        if found.reachable == coverage.YES and _send(db, lead, NOW_SERVED):
            lead.tell_when_served_told_at = now
            told += 1
    db.flush()
    return told, forgotten


def tell_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        told, forgotten = tell(db, tenant_id, datetime.now(UTC))
    return JobOutcome(counters={"told": told, "forgotten": forgotten})
