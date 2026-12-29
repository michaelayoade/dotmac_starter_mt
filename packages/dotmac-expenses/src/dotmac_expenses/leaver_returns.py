"""A claim or advance that came back to a draft, of somebody who has left. They
sign in nowhere: those who look after what they left are told, and the leaver
hears it at a private address they confirmed. Such a claim may be handed in for
them, unchanged."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses.contracts import ClaimStatus
from dotmac_expenses.models import ExpenseLifecycleEvent

#: Who hands in, or cancels, what a leaver left: the right that already lets
#: somebody act on another's claim.
KEEPER_RIGHT: Final = "expenses.claims.cancel"
#: How the history line of a claim begins that came back without its maker
#: asking for it: an approver sent it back (by the vote, or found so later), or
#: it waited too long. Written by code, before anything a person typed.
SENT_BACK_BY_VOTE: Final = "Sent back: "
SENT_BACK_FOUND: Final = "approval sent_back: "
EXPIRED: Final = "Not decided within "
CLAIM: Final = "claim"
ADVANCE: Final = "advance"

#: ``tell(db, tenant_id, what, leaver, record_id, number, key)``; set where
#: notices are kept.
Teller = Callable[[Session, UUID, str, UUID, UUID, str, str], None]
_tell: Teller | None = None


def use_teller(tell: Teller | None) -> None:
    global _tell
    _tell = tell


def has_left(db: Session, tenant_id: UUID, person: UUID, at: datetime) -> bool:
    from dotmac_expenses.cards import left_before  # it imports approval

    today = company_day(db, tenant_id, at)
    return person in (left_before(db, tenant_id, today) or ())


def came_back(db: Session, tenant_id: UUID, claim_id: UUID) -> bool:
    """The draft is one its maker had handed in, and it was sent back or expired:
    never a new draft, never a refused claim reopened, never one whose approval
    was ended on purpose (by its maker, or by who manages requests)."""
    last = db.execute(
        select(
            ExpenseLifecycleEvent.from_status,
            ExpenseLifecycleEvent.to_status,
            ExpenseLifecycleEvent.reason,
        )
        .where(
            ExpenseLifecycleEvent.tenant_id == tenant_id,
            ExpenseLifecycleEvent.claim_id == claim_id,
            ExpenseLifecycleEvent.from_status.is_distinct_from(
                ExpenseLifecycleEvent.to_status
            ),
        )
        .order_by(ExpenseLifecycleEvent.occurred_at.desc())
        .limit(1)
    ).first()
    return (
        last is not None
        and (last.from_status, last.to_status)
        == (ClaimStatus.SUBMITTED.value, ClaimStatus.DRAFT.value)
        and str(last.reason or "").startswith(
            (SENT_BACK_BY_VOTE, SENT_BACK_FOUND, EXPIRED)
        )
    )


def returned(
    db: Session,
    tenant_id: UUID,
    what: str,
    person: UUID,
    record_id: UUID,
    number: str,
    key: str,
    at: datetime,
) -> bool:
    """True: its maker has left, and whoever is to hear it has been told."""
    if not has_left(db, tenant_id, person, at):
        return False
    if _tell is not None:
        _tell(db, tenant_id, what, person, record_id, number, key)
    return True


__all__ = [
    "ADVANCE",
    "CLAIM",
    "KEEPER_RIGHT",
    "came_back",
    "has_left",
    "returned",
    "use_teller",
]
