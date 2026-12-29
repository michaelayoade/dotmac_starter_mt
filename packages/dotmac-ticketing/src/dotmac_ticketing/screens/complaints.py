"""Complaints of a period: number, kind, days to solve and whether still open at
its end. The regulator's file is a layout made on the page over this data.

A complaint is a ticket with a complaint class, or whose sort (or a sort above
it) counts as one. Cancelled, merged and deleted tickets are not.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.measures import Measure
from dotmac_kernel.report_declarations import (
    LayoutExample,
    ReportDefinition,
    ReportShape,
    Total,
)
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from dotmac_ticketing.models import (
    TenantTicket,
    TicketCategory,
    TicketComplaintClass,
)

__all__ = ["DATASETS", "LAYOUTS", "MEASURES", "REPORTS"]

_DATA: Final = "ticketing.complaints"
_FLAGS: Final = ("received", "solved", "open_at_end")


def _sorts(db: Session, tenant_id: UUID) -> tuple[dict[UUID, str], set[UUID]]:
    """Each sort's name, and those that count as complaints."""
    every = {
        row.id: row
        for row in db.scalars(
            select(TicketCategory).where(TicketCategory.tenant_id == tenant_id)
        )
    }
    counted: set[UUID] = set()
    for key in every:
        at, seen = every.get(key), set()
        while at is not None and at.id not in seen:
            seen.add(at.id)
            if at.counts_as_complaint:
                counted.add(key)
                break
            at = every.get(at.parent_id)
    return {key: row.name for key, row in every.items()}, counted


class _Reader:
    def _asked(self, db: Session, scope: TenantScope, query: DatasetQuery) -> Any:
        """Everything that was open at some time in the period."""
        names, counted = _sorts(db, scope.tenant_id)
        today: date = query.moment.astimezone(query.zone).date()
        last = min(query.period_end or today, today)
        first = query.period_start
        closed = func.coalesce(TenantTicket.resolved_at, TenantTicket.closed_at)
        after_end = datetime.combine(last + timedelta(1), time(), tzinfo=query.zone)
        found = select(TenantTicket).where(
            TenantTicket.tenant_id == scope.tenant_id,
            TenantTicket.deleted_at.is_(None),
            TenantTicket.status.not_in(("cancelled", "merged")),
            TenantTicket.created_at < after_end,
            or_(
                TenantTicket.complaint_class_id.is_not(None),
                TenantTicket.category_id.in_(counted),
            ),
        )
        opening = None
        if first is not None:
            opening = datetime.combine(first, time(), tzinfo=query.zone)
            found = found.where(or_(closed.is_(None), closed >= opening))
        flag = [name for name in _FLAGS if query.filters.get(name) == "true"]
        if "received" in flag and opening is not None:
            found = found.where(TenantTicket.created_at >= opening)
        if "solved" in flag:
            found = found.where(closed < after_end)
        if "open_at_end" in flag:
            found = found.where(or_(closed.is_(None), closed >= after_end))
        if query.ids:
            found = found.where(TenantTicket.id.in_([UUID(x) for x in query.ids]))
        return found, names, last

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        counted = self._asked(db, scope, query)[0].subquery()
        return int(db.scalar(select(func.count()).select_from(counted)) or 0)

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        asked, names, last = self._asked(db, scope, query)
        first = query.period_start
        if query.after is not None:
            asked = asked.where(TenantTicket.id > UUID(query.after))
        found = db.scalars(asked.order_by(TenantTicket.id).limit(query.limit + 1)).all()
        classes = dict(
            db.execute(
                select(TicketComplaintClass.id, TicketComplaintClass.name).where(
                    TicketComplaintClass.tenant_id == scope.tenant_id
                )
            )
            .tuples()
            .all()
        )

        def day(moment: datetime | None) -> date | None:
            if moment is None:
                return None
            if moment.tzinfo is None:
                moment = moment.replace(tzinfo=query.moment.tzinfo)
            return moment.astimezone(query.zone).date()

        rows = []
        for ticket in found[: query.limit]:
            received = day(ticket.created_at)
            assert received is not None
            solved = day(ticket.resolved_at or ticket.closed_at)
            if solved is not None and solved > last:
                solved = None  # not yet, as the period ended
            rows.append(
                {
                    "id": str(ticket.id),
                    "at": ticket.created_at,
                    "record_kind": "ticket",
                    "record": str(ticket.id),
                    "number": ticket.number,
                    "kind": classes.get(ticket.complaint_class_id)
                    or names.get(ticket.category_id, ""),
                    "received_on": received,
                    "solved_on": solved,
                    "days": None if solved is None else (solved - received).days,
                    "received": first is None or received >= first,
                    "solved": solved is not None,
                    "open_at_end": solved is None,
                }
            )
        more = len(found) > query.limit
        return DatasetPage(rows, rows[-1]["id"] if more else None)


def _column(name: str, label: str, kind: ColumnType = ColumnType.TEXT) -> SourceColumn:
    return SourceColumn(name, type=kind, label=label)


DATASETS: Final = (
    Dataset(
        code=_DATA,
        label="Complaints in a period",
        permission="ticketing.read",
        export_permission="ticketing.export",
        reader=_Reader(),
        key="id",
        order=("id",),
        dated=True,
        columns=(
            _column("id", "Id"),
            _column("at", "Received at", ColumnType.DATETIME),
            _column("record_kind", "Record kind"),
            _column("record", "Ticket"),
            _column("number", "Number"),
            _column("kind", "Kind of complaint"),
            _column("received_on", "Received", ColumnType.DATE),
            _column("solved_on", "Solved", ColumnType.DATE),
            _column("days", "Days to solve", ColumnType.INTEGER),
            _column("received", "Received in the period", ColumnType.BOOLEAN),
            _column("solved", "Solved by the end", ColumnType.BOOLEAN),
            _column("open_at_end", "Open at the end", ColumnType.BOOLEAN),
        ),
        filters=tuple(
            SourceFilter(name, values=("true",), reads=()) for name in _FLAGS
        ),
        holds_no_money=True,
    ),
)


def _measure(code: str, label: str, meaning: str, flag: str, **over: Any) -> Measure:
    shape: dict[str, Any] = {"operation": "count", "unit": "count"} | over
    return Measure(
        f"ticketing.{code}",
        label,
        meaning,
        _DATA,
        higher_is_better=False,
        person="",
        team="",
        where={flag: "true"},
        split_by=("kind",),
        **shape,
    )


MEASURES: Final = (
    _measure(
        "complaints_received",
        "Complaints received",
        "Complaint tickets opened in the period. Cancelled and merged ones are "
        "not counted.",
        "received",
    ),
    _measure(
        "complaint_days_to_solve",
        "Days to solve a complaint",
        "Calendar days from opening to solving, on average, of the complaints "
        "solved by the period's end that were open during it.",
        "solved",
        operation="average",
        unit="days",
        value="days",
    ),
    _measure(
        "complaints_open_at_end",
        "Complaints open at the end",
        "Complaints not solved by the last day of the period.",
        "open_at_end",
    ),
)

REPORTS: Final = (
    ReportDefinition(
        "ticketing.complaints_by_kind",
        "Complaints by kind",
        ReportShape(_DATA, group_by=("kind", "open_at_end"), totals=(Total("days"),)),
    ),
)

#: A start for the regulator's file: copy it and change it on the page.
LAYOUTS: Final = (
    LayoutExample(
        "ticketing.complaint_return",
        "Complaint return",
        _DATA,
        tuple(
            {"heading": heading, "sources": [{"field": name}]}
            for name, heading in (
                ("number", "Number"),
                ("kind", "Kind"),
                ("received_on", "Received"),
                ("days", "Days to solve"),
                ("open_at_end", "Open at the end"),
            )
        ),
    ),
)
