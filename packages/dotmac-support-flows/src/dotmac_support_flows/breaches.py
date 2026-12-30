"""Every deadline a ticket missed, round by round: the history, not only what
is late now."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, time, timedelta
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
from dotmac_kernel.report_declarations import ReportDefinition, ReportShape
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_response_obligations import ObligationKind, breach_select
from dotmac_ticketing import ticket_select
from sqlalchemy.orm import Session

from dotmac_support_flows.contracts import FlowConfig

#: From this many lines on the report refuses: it is never of a part.
_MOST: Final = 20000


def _late(due: datetime | None, done: datetime) -> Decimal | None:
    if due is None:
        return None
    return Decimal(str(round((done - due).total_seconds() / 3600, 2)))


def _rows(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> list[Mapping[str, Any]]:
    clocks = breach_select(FlowConfig().subject_type).subquery("breaches")
    tickets = ticket_select().subquery("tickets")
    statement = (
        sa.select(clocks, tickets.c.number)
        .join(
            tickets,
            (tickets.c.tenant_id == clocks.c.tenant_id)
            & (sa.cast(tickets.c.ticket_id, sa.String) == clocks.c.subject_reference),
        )
        .where(clocks.c.tenant_id == scope.tenant_id)
    )
    if query.period_start is not None:
        start = datetime.combine(query.period_start, time.min, query.zone)
        statement = statement.where(clocks.c.breached_at >= start)
    if query.period_end is not None:
        after = query.period_end + timedelta(days=1)
        end = datetime.combine(after, time.min, query.zone)
        statement = statement.where(clocks.c.breached_at < end)
    found = db.execute(
        statement.order_by(clocks.c.breached_at.desc()).limit(_MOST)
    ).all()
    if len(found) >= _MOST:  # a part would be read as the whole
        raise BadRequestError("Too many lines: choose a shorter period.")
    now = datetime.now(UTC)
    return [
        {
            "id": str(row.clock_id),
            "number": row.number,
            "deadline": row.kind.value,
            "round": row.round,
            "priority": row.priority or "",
            "due_at": row.due_at,
            "breached_at": row.breached_at,
            "settled_at": row.settled_at,
            "hours_late": _late(row.due_at, row.settled_at or now),
        }
        for row in found
    ]


BREACHES: Final = Dataset(
    "support_flows.breaches",
    "Missed ticket deadlines",
    (
        SourceColumn("id"),
        SourceColumn("number", label="Ticket"),
        SourceColumn(
            "deadline",
            ColumnType.CHOICE,
            "Deadline",
            choices=tuple(
                (
                    kind.value,
                    T(
                        f"support_flows.deadline.{kind.name.lower()}",
                        kind.name.replace("_", " ").capitalize(),
                    ),
                )
                for kind in ObligationKind
            ),
        ),
        SourceColumn("round", ColumnType.INTEGER, "Round"),
        SourceColumn("priority", label="Priority"),
        SourceColumn("due_at", ColumnType.DATETIME, "Was due"),
        SourceColumn("breached_at", ColumnType.DATETIME, "Missed"),
        SourceColumn("settled_at", ColumnType.DATETIME, "Done"),
        SourceColumn("hours_late", ColumnType.DECIMAL, "Hours past due"),
    ),
    "ticketing.read",
    ListedRows(_rows),
    dated=True,
    sees_all="ticketing.read",
    key="id",
    holds_no_money=True,
)

HISTORY: Final = ReportDefinition(
    "support_flows.breach_history",
    "Missed ticket deadlines",
    ReportShape(
        "support_flows.breaches",
        columns=(
            "number",
            "deadline",
            "round",
            "priority",
            "due_at",
            "breached_at",
            "settled_at",
            "hours_late",
        ),
    ),
)
