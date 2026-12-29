"""Tickets another application may find, to name one on a record there."""

from __future__ import annotations

from typing import Final

from dotmac_kernel import other_work

from dotmac_ticketing.models import TenantTicket

FIND_RIGHT: Final = "ticketing.ticket.find_share"

other_work.can_be_found(
    other_work.Findable(
        "ticket",
        FIND_RIGHT,
        TenantTicket,
        number="number",
        closed=("closed_at",),
        live=lambda model: (model.deleted_at.is_(None),),
        merged="merged_into_id",
    )
)
