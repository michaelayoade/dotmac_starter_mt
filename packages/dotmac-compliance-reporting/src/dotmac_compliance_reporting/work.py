"""This module's part of "what waits for me": open periods of the duties a
person holds; a duty nobody holds is "not taken" for who keeps the calendar."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.lists import ListContext
from dotmac_kernel.page_addresses import page_of
from dotmac_kernel.waiting import (
    FREE,
    LIMIT,
    MINE,
    TEAM,
    MyTeam,
    WorkItem,
    WorkRows,
    work_seen,
)

from dotmac_compliance_reporting import calendar, holders
from dotmac_compliance_reporting.definitions import MANAGE
from dotmac_compliance_reporting.models import DutyPeriod


def _rows(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    if view == FREE and not holds(MANAGE):
        return []
    seen = work_seen(ctx, DutyPeriod, holds)
    if seen is None:
        return []
    visible = set.intersection(*(set(ctx.db.scalars(ids)) for ids in seen))
    me = UUID(ctx.actor_id)
    kind = DutyPeriod.__kind__
    found: list[WorkItem] = []
    for period, duty in calendar.open_periods(ctx.db, tenant_id=ctx.tenant_id):
        if period.id not in visible:
            continue
        held = holders.holders(ctx.db, ctx.tenant_id, duty)
        wanted = {
            MINE: me in held,
            FREE: not held,
            TEAM: bool(held & team.people),
        }[view]
        if not wanted:
            continue
        found.append(
            WorkItem(
                source="compliance_reporting.duties",
                record_id=str(period.id),
                title=f"{duty.title} {period.period_start} to {period.period_end}",
                kind=kind.name,
                held=view,
                href=page_of(str(period.id), kind=kind.code),
                since=period.created_at,
                due=period.due_on,
            )
        )
        if len(found) == LIMIT:
            break
    return found


DUTIES: Final = WorkRows("compliance_reporting.duties", _rows, model=DutyPeriod)

__all__ = ["DUTIES"]
