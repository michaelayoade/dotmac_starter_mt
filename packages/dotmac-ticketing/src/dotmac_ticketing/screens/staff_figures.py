"""Answering and solving, by person. Everyone sees their own lines; other
people's only with ``ticketing.staff_figures``, which no role holds unasked."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, time, timedelta
from decimal import Decimal
from typing import Any, Final

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetQuery,
    ListedRows,
    SourceColumn,
)
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.models import Party
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape, Total
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_ticketing.models import TenantTicket, TenantTicketComment
from dotmac_ticketing.screens.ports import working_hours

OTHERS_FIGURES: Final = "ticketing.staff_figures"
#: From this many lines on a report refuses: it is never worked out from a part.
_MOST: Final = 20000


def _within(column: Any, query: DatasetQuery) -> list[Any]:
    asked = []
    if query.period_start is not None:
        start = datetime.combine(query.period_start, time.min, query.zone)
        asked.append(column >= start)
    if query.period_end is not None:
        after = query.period_end + timedelta(days=1)
        asked.append(column < datetime.combine(after, time.min, query.zone))
    return asked


def _rows(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> list[Mapping[str, Any]]:
    tenant_id = scope.tenant_id
    only = None if query.viewer.holds(OTHERS_FIGURES) else query.viewer.person_id
    ticket, said = TenantTicket, TenantTicketComment
    # the first reply staff wrote where the requester reads it, and its author
    first = (
        sa.select(
            said.ticket_id,
            said.author_id,
            said.created_at,
            sa.func.row_number()
            .over(partition_by=said.ticket_id, order_by=(said.created_at, said.id))
            .label("place"),
        )
        .where(
            said.tenant_id == tenant_id,
            said.is_internal.is_(False),
            said.author_kind == "staff",
        )
        .subquery()
    )
    answered = (
        sa.select(
            ticket.id,
            ticket.number,
            ticket.created_at,
            first.c.author_id.label("person_id"),
            first.c.created_at.label("at"),
        )
        .join(first, (first.c.ticket_id == ticket.id) & (first.c.place == 1))
        .where(ticket.tenant_id == tenant_id, *_within(first.c.created_at, query))
    )
    solved = sa.select(
        ticket.id,
        ticket.number,
        ticket.created_at,
        ticket.assigned_to_id.label("person_id"),
        ticket.resolved_at.label("at"),
    ).where(
        ticket.tenant_id == tenant_id,
        ticket.resolved_at.is_not(None),
        ticket.assigned_to_id.is_not(None),
        *_within(ticket.resolved_at, query),
    )
    if only is not None:
        answered = answered.where(first.c.author_id == only)
        solved = solved.where(ticket.assigned_to_id == only)
    found: list[tuple[str, Any]] = []
    for kind, statement, newest in (
        ("answer", answered, first.c.created_at),
        ("solve", solved, ticket.resolved_at),
    ):
        lines = db.execute(statement.order_by(newest.desc()).limit(_MOST)).all()
        if len(lines) >= _MOST:  # a part's average would be read as the whole's
            raise BadRequestError("Too many lines: choose a shorter period.")
        found.extend((kind, row) for row in lines)
    names = {
        row.id: row.display_name
        for row in db.execute(
            sa.select(Party.id, Party.display_name).where(
                Party.tenant_id == tenant_id,
                Party.id.in_({row.person_id for _, row in found if row.person_id}),
            )
        )
    }
    return [
        {
            "id": f"{row.id}:{kind}",
            "person": names.get(row.person_id, ""),
            "kind": kind,
            "number": row.number,
            "at": row.at,
            "hours": Decimal(
                str(round(working_hours(db, tenant_id, row.created_at, row.at), 2))
            ),
            "count": 1,
        }
        for kind, row in found
    ]


STAFF_FIGURES: Final = Dataset(
    "ticketing.staff_answering",
    "Tickets answered and solved by person",
    (
        SourceColumn("id"),
        SourceColumn("person", label="Person", private=True),
        SourceColumn(
            "kind",
            ColumnType.CHOICE,
            "What",
            choices=(
                ("answer", T("ticketing.figures.answer", "First answer")),
                ("solve", T("ticketing.figures.solve", "Solved")),
            ),
        ),
        SourceColumn("number", label="Ticket"),
        SourceColumn("at", ColumnType.DATETIME, "When"),
        SourceColumn("hours", ColumnType.DECIMAL, "Working hours from opening"),
        SourceColumn("count", ColumnType.INTEGER, "Tickets"),
    ),
    "ticketing.read",
    ListedRows(_rows),
    dated=True,
    sees_all=OTHERS_FIGURES,
    key="id",
    holds_no_money=True,
)

BY_PERSON: Final = ReportDefinition(
    "ticketing.by_person",
    "First answers and solved tickets by person",
    # each line carries its count: the average is the hours over it
    ReportShape(
        "ticketing.staff_answering",
        group_by=("person", "kind"),
        totals=(Total("count"), Total("hours")),
    ),
)
