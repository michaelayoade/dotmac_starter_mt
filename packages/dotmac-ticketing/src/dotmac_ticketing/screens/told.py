"""What other modules tell ticketing, and ask it, about the customer side of a
ticket. Loading this file loads nothing of the messages: an application that
only needs ticketing's door needs none of what they stand on. Each call hands
on to :mod:`dotmac_ticketing.screens.notices`, which says what each does and
needs the ``notices`` extra."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.orm import Session


def customer_wrote(
    db: Session,
    tenant_id: UUID,
    ticket_id: UUID,
    *,
    key: str,
    written: datetime | None = None,
) -> None:
    """The customer answered. ``key``: the answer's own id; ``written``: when
    they wrote it, else now."""
    from dotmac_ticketing.screens import notices

    notices.customer_wrote(db, tenant_id, ticket_id, key=key, written=written)


def outage_over(db: Session, tenant_id: UUID, incident_id: UUID) -> None:
    """The outage is over: its unfinished tickets' handlers are told."""
    from dotmac_ticketing.screens import notices

    notices.outage_over(db, tenant_id, incident_id)


def recipient_of(db: Session, tenant_id: UUID, ticket: Any) -> UUID | None:
    """Who an answer on this ticket is mailed to, if anybody."""
    from dotmac_ticketing.screens import notices

    return notices.recipient_of(db, tenant_id, ticket)


__all__ = ["customer_wrote", "outage_over", "recipient_of"]
