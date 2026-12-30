"""A first answer written in the Inbox counts as the lead's first contact.

It only measures: the lead's stage and its follow-up stay as they are. Once
per lead: the earliest message a person really sent in one of the lead's
conversations, with its author and its time."""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from dotmac_sales import moments
from dotmac_sales.contracts import LeadStatus
from dotmac_sales.models import Lead, LeadEnquiry, LeadMoment
from dotmac_sales.settings import INBOX_ANSWER_COUNTS, INBOX_ANSWER_DAYS

logger = logging.getLogger(__name__)

#: ``Partner(code, fn)``; ``fn(db, tenant_id, conversation_ref) -> (asked_at,
#: answer)``: when the customer first wrote in this round, and the first message
#: a person really sent after it as ``(message_id, author_id, at)``. Either may
#: be None. The inbox answers.
CHAT_ANSWERS_POINT: Final = "sales.conversation_answers"

_CLOSED: Final = (LeadStatus.WON, LeadStatus.LOST)

Said = tuple[datetime | None, tuple[UUID, UUID, datetime] | None]


def _asked() -> Any:
    try:
        entries = active_contributions(CHAT_ANSWERS_POINT)
    except ContributionError:
        return None
    return next((one.target for one in entries), None)  # type: ignore[attr-defined]


def said(db: Session, tenant_id: UUID, conversation_ref: str) -> Said:
    """Nothing where no inbox is composed or the setting is off."""
    ask = _asked()
    if ask is None or not resolve(db, INBOX_ANSWER_COUNTS, tenant_id=tenant_id):
        return None, None
    return ask(db, tenant_id, conversation_ref)


def _counted(tenant_id: UUID) -> Any:
    return exists().where(
        LeadMoment.tenant_id == tenant_id,
        LeadMoment.lead_id == Lead.id,
        LeadMoment.moment == moments.CONTACTED,
        LeadMoment.by_id.is_not(None),
    )


def note(db: Session, tenant_id: UUID, lead_id: UUID) -> bool:
    """The lead locked first, so two at once count it once."""
    if _asked() is None:
        return False
    lead = db.scalar(
        select(Lead.id)
        .where(
            Lead.tenant_id == tenant_id,
            Lead.id == lead_id,
            Lead.status.notin_(_CLOSED),
        )
        .with_for_update()
    )
    if lead is None or db.scalar(
        select(Lead.id).where(Lead.id == lead_id, _counted(tenant_id))
    ):
        return False
    refs = db.scalars(
        select(LeadEnquiry.conversation_ref).where(
            LeadEnquiry.tenant_id == tenant_id,
            LeadEnquiry.lead_id == lead_id,
            LeadEnquiry.conversation_ref.is_not(None),
        )
    )
    found = [
        answer
        for ref in refs
        if (answer := said(db, tenant_id, str(ref))[1]) is not None
    ]
    if not found:
        return False
    message_id, author_id, at = min(found, key=lambda answer: answer[2])
    days = resolve(db, INBOX_ANSWER_DAYS, tenant_id=tenant_id)
    if at < datetime.now(UTC) - timedelta(days=days):
        return False  # an old contact stays as the figures have it
    moments.note(
        db,
        tenant_id=tenant_id,
        lead_id=lead_id,
        moment=moments.CONTACTED,
        at=at,
        by_id=author_id,
        about_id=message_id,
    )
    return True


def note_answers(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """Open leads with a conversation and no contact yet, each in its own save:
    a message is known to be sent only after its delivery."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    if _asked() is None:
        return JobOutcome(counters={"counted": 0})
    with sessions.transaction() as db:
        waiting = db.scalars(
            select(Lead.id).where(
                Lead.tenant_id == tenant_id,
                Lead.status.notin_(_CLOSED),
                ~_counted(tenant_id),
                exists().where(
                    LeadEnquiry.tenant_id == tenant_id,
                    LeadEnquiry.lead_id == Lead.id,
                    LeadEnquiry.conversation_ref.is_not(None),
                ),
            )
        ).all()
    counted = 0
    for lead_id in waiting:
        try:
            with sessions.transaction() as db:
                counted += note(db, tenant_id, lead_id)
        except Exception:
            logger.exception("lead %s: its inbox answer is not counted", lead_id)
    return JobOutcome(counters={"counted": counted})
