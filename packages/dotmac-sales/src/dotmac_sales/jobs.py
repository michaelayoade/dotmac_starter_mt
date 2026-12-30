"""Sales' own jobs."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.commands import Key
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.record_actions import carry_out
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_sales.contracts import QuoteStatus
from dotmac_sales.models import Quote

logger = logging.getLogger(__name__)


def expire_quotes(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """A sent quote is expired from the company's day after the one it is
    valid until. Each in a save of its own: one that can't be expired is tried
    again next run and stops nobody else's. A second run finds nothing."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        found = db.scalars(select(Quote.id).where(*_due(tenant_id, now))).all()
    done = 0
    for quote_id in found:
        try:
            with sessions.transaction() as db:
                done += _expire(db, tenant_id, quote_id, now)
        except Exception:
            logger.exception("quote %s not expired", quote_id)
    return JobOutcome(counters={"expired": done})


def _due(tenant_id: UUID, now: datetime) -> tuple[Any, ...]:
    return (
        Quote.tenant_id == tenant_id,
        Quote.status == QuoteStatus.SENT.value,
        Quote.expires_at.is_not(None),
        Quote.expires_at < now,
    )


def _expire(db: Session, tenant_id: UUID, quote_id: UUID, now: datetime) -> bool:
    quote = db.scalar(
        select(Quote)
        .where(Quote.id == quote_id, *_due(tenant_id, now))
        .with_for_update(skip_locked=True)
    )
    if quote is None:
        return False
    expires = quote.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=UTC)
    if company_day(db, tenant_id, expires) >= company_day(db, tenant_id, now):
        return False
    ctx = ListContext(db, tenant_id, None, running_job() or "", now, audience=STAFF)
    carry_out(
        ctx,
        Quote,
        "expire",
        quote.id,
        # sent again with another day: another expiry
        key=Key("job", f"quote-expire:{quote.id}:{expires.date()}"),
    )
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="system",
        actor_id=None,
        action="sales.quote.expired",
        entity_type="sales.quote",
        entity_id=str(quote.id),
    )
    return True
