"""What this module says of a customer on their timeline (``customers.timeline``):
its own tables, one account, newest first."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Final

from dotmac_customers import Account, Moment, Source
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ticketing.models import TenantTicket


def _tickets(db: Session, a: Account, limit: int, offset: int) -> Sequence[Moment]:
    rows = db.execute(
        select(
            TenantTicket.id,
            TenantTicket.created_at,
            TenantTicket.number,
            TenantTicket.title,
            TenantTicket.status,
        )
        .where(TenantTicket.tenant_id == a.tenant_id, TenantTicket.customer_id == a.id)
        .order_by(TenantTicket.created_at.desc(), TenantTicket.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return tuple(
        Moment(str(key), when, f"{number}: {title}", str(status).replace("_", " "))
        for key, when, number, title, status in rows
    )


TICKETS: Final = Source("ticketing.tickets", "ticket", "Ticket", _tickets)

__all__ = ["TICKETS"]
