"""What happened on a lead, and when: kept as it happens, for what is measured
later. Added to, never changed.

A follow-up's task keeps when it was done; ``about_id`` leads there, so that is
not copied.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_sales.models import LeadEnquiry, LeadMoment

#: A person was first in touch at the earliest ``contacted``.
TAKEN: Final = "taken"
GIVEN: Final = "given"
CONTACTED: Final = "contacted"
FOLLOW_UP_DUE: Final = "follow_up_due"


def note(
    db: Session,
    *,
    tenant_id: UUID,
    lead_id: UUID,
    moment: str,
    at: datetime,
    by_id: UUID | None,
    person_id: UUID | None = None,
    about_id: UUID | None = None,
    due_on: date | None = None,
) -> None:
    """``by_id`` empty: it happened by itself and counts for nobody."""
    is_first, since_at = False, None
    earlier = select(LeadMoment.id).where(
        LeadMoment.tenant_id == tenant_id, LeadMoment.lead_id == lead_id
    )
    if moment == CONTACTED and by_id is not None:
        is_first = (
            db.scalar(
                earlier.where(
                    LeadMoment.moment == CONTACTED, LeadMoment.by_id.is_not(None)
                ).limit(1)
            )
            is None
        )
        if is_first:
            # an enquiry that came after the contact is not what was answered
            since_at = db.scalar(
                select(func.min(LeadEnquiry.received_at)).where(
                    LeadEnquiry.tenant_id == tenant_id,
                    LeadEnquiry.lead_id == lead_id,
                    LeadEnquiry.received_at <= at,
                )
            )
    elif moment in (TAKEN, GIVEN) and person_id is not None:
        is_first = (
            db.scalar(
                earlier.where(
                    LeadMoment.moment.in_((TAKEN, GIVEN)),
                    LeadMoment.person_id == person_id,
                ).limit(1)
            )
            is None
        )
    db.add(
        LeadMoment(
            tenant_id=tenant_id,
            lead_id=lead_id,
            moment=moment,
            at=at,
            by_id=by_id,
            person_id=person_id,
            about_id=about_id,
            due_on=due_on,
            is_first=is_first,
            since_at=since_at,
        )
    )
    db.flush()


__all__ = ["CONTACTED", "FOLLOW_UP_DUE", "GIVEN", "TAKEN", "note"]
