"""A lead's team and their project time: for each person, the approved hours
against the hours they were there to work, over a period.

Only the people the asker leads, one line each, by name. No total and no order by
the figure: it is not a league table. The hours a person was there to work come
from whoever keeps shifts and leave (``bind_working_hours``).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.lists import (
    FilterSpec,
    ListContext,
    ListSpec,
    list_slot,
)
from dotmac_kernel.models import Party
from dotmac_kernel.waiting import my_team
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import ColumnCatalogueSpec, ColumnSpec
from fastapi import APIRouter
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_projects.contracts import TimeStatus
from dotmac_projects.definitions import TIME_READ, TimeEntry

#: ``(db, tenant_id, people, first, last) -> {person: hours}``: what each was
#: there to work, leave and days off taken out.
WorkingHours = Callable[
    [Session, UUID, Sequence[UUID], date, date], Mapping[UUID, Decimal]
]
_HOURS: list[WorkingHours] = []


def bind_working_hours(hours: WorkingHours | None) -> None:
    _HOURS[:] = [] if hours is None else [hours]


def period(said: str, today: date) -> tuple[date, date]:
    """``first..last``; without one, this month so far. Never past today: hours
    to come were not yet there to work."""
    low, _, high = said.partition("..")
    try:
        last = min(date.fromisoformat(high), today) if high else today
        first = date.fromisoformat(low) if low else last.replace(day=1)
    except ValueError:
        first, last = today.replace(day=1), today
    # at most a year, whatever is typed
    first = max(first, date.fromordinal(max(1, last.toordinal() - 365)))
    return first, max(first, last)


def share(approved: Decimal, working: Decimal | None) -> str:
    if not working:
        return "-"
    found = (approved * 100 / working).quantize(Decimal(1), ROUND_HALF_UP)
    return f"{found}%"


class TeamTimeReader:
    def _all(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        # who I lead, not who works beside me
        team = sorted(my_team(ctx).led, key=str)
        if not team:
            return []
        first, last = period(
            str(query.filter_value("day") or ""),
            company_day(ctx.db, ctx.tenant_id, ctx.now),
        )
        names = dict(
            ctx.db.execute(
                select(Party.id, Party.display_name).where(
                    Party.tenant_id == ctx.tenant_id, Party.id.in_(team)
                )
            )
            .tuples()
            .all()
        )
        approved = dict(
            ctx.db.execute(
                select(TimeEntry.person_id, func.sum(TimeEntry.hours))
                .where(
                    TimeEntry.tenant_id == ctx.tenant_id,
                    TimeEntry.person_id.in_(team),
                    TimeEntry.status == TimeStatus.APPROVED.value,
                    TimeEntry.worked_on >= first,
                    TimeEntry.worked_on <= last,
                )
                .group_by(TimeEntry.person_id)
            )
            .tuples()
            .all()
        )
        working = (
            _HOURS[0](ctx.db, ctx.tenant_id, list(names), first, last) if _HOURS else {}
        )
        needle = (query.search or "").strip().casefold()
        rows = []
        for person, name in names.items():
            if needle and needle not in str(name).casefold():
                continue
            done = Decimal(approved.get(person) or 0)
            there = working.get(person)
            rows.append(
                {
                    "id": str(person),
                    "name": str(name),
                    "approved": f"{done:.2f}",
                    "working": "-" if there is None else f"{there:.2f}",
                    "share": share(done, there),
                }
            )
        rows.sort(
            key=lambda row: (row["name"].casefold(), row["id"]),
            reverse=query.sort_dir == "desc",
        )
        return rows

    def page(self, ctx: ListContext, query: Any) -> list[dict[str, Any]]:
        return self._all(ctx, query)[query.offset : query.offset + query.per_page]

    def count(self, ctx: ListContext, query: Any) -> int:
        return len(self._all(ctx, query))

    def records(
        self, ctx: ListContext, ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        return {}

    def ids(self, ctx: ListContext, query: Any, *, limit: int) -> list[str]:
        return [row["id"] for row in self._all(ctx, query)[:limit]]

    def rows(self, ctx: ListContext, query: Any, *, limit: int) -> list[dict[str, Any]]:
        return self._all(ctx, query)[:limit]


def _word(code: str, english: str) -> LocalizedText:
    return LocalizedText(f"projects.team_time.{code}", english)


_CODE: Final = "projects.team_time"
CATALOGUE: Final = ColumnCatalogueSpec(
    _CODE,
    tuple(
        ColumnSpec(key, _word(key, label), True, **how)
        for key, label, how in (
            ("name", "Person", {"sortable": True, "priority": 1}),
            ("approved", "Approved project hours", {"priority": 1}),
            ("working", "Working hours", {}),
            ("share", "On projects", {"priority": 1}),
        )
    ),
    default_sort="name",
    default_direction="asc",
    page_size=50,
    page_sizes=(25, 50, 100),
)

LIST: Final = ListSpec(
    code=_CODE,
    title=_word("title", "Team time"),
    route="team_time",
    read=TIME_READ,
    columns=_CODE,
    reader=TeamTimeReader(),
    filters=(FilterSpec("day", _word("period", "Period"), kind="date"),),
)

router = APIRouter()
list_slot(router, LIST.code, name=LIST.route, path="/team-time", permission=TIME_READ)

SURFACE: Final = WebSurfaceContribution(
    code="team_time",
    facet="staff_admin",
    routers=(router,),
    navigation=(
        WebNavItem(
            code="projects.team_time",
            region="primary",
            label=None,
            route_name=LIST.route,
            order=64,
            required_any_permissions=(TIME_READ,),
        ),
    ),
    pages=(WebPage(LIST.route, LIST.title),),
    supported_ui_contract_versions=frozenset({1}),
)

__all__ = [
    "CATALOGUE",
    "LIST",
    "SURFACE",
    "bind_working_hours",
    "period",
    "share",
]
