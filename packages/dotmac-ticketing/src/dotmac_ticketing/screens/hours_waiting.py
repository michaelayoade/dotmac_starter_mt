"""Hours whose day has passed and that no deadline clock was told of: one line
for each category, for whoever keeps the categories."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final

from dotmac_kernel.lists import ListContext
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.waiting import FREE, MyTeam, WorkItem, WorkRows
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_ticketing.category_hours import company_day
from dotmac_ticketing.models import TicketCategory, TicketCategoryHours
from dotmac_ticketing.rights import ADMINISTER

_SOURCE: Final = "ticketing.hours_not_applied"


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """The job applies them each run; one still untold after its day failed."""
    if view != FREE:
        return []
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    found = ctx.db.execute(
        select(
            TicketCategory.id,
            TicketCategory.name,
            func.min(TicketCategoryHours.set_at),
        )
        .join(
            TicketCategoryHours,
            (TicketCategoryHours.tenant_id == TicketCategory.tenant_id)
            & (TicketCategoryHours.category_id == TicketCategory.id),
        )
        .where(
            TicketCategory.tenant_id == ctx.tenant_id,
            TicketCategoryHours.told_at.is_(None),
            TicketCategoryHours.from_day < today,
        )
        .group_by(TicketCategory.id, TicketCategory.name)
    )
    return [
        WorkItem(
            source=_SOURCE,
            record_id=str(category),
            title=f"{name}: the deadline hours are not applied",
            kind=LocalizedText("ticketing.work.hours", "Deadline hours"),
            held=FREE,
            href=page_of(str(category), kind="ticketing.ticket_category"),
            since=since,
        )
        for category, name, since in found
    ]


HOURS_NOT_APPLIED: Final = WorkRows(_SOURCE, rows=_rows, right=ADMINISTER)
