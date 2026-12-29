"""First answers in conversations, by person. Everyone sees their own lines;
other people's only with ``inbox.staff_figures``, which no role holds unasked."""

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
from sqlalchemy.orm import Session

from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import Conversation, Message, answers_them

OTHERS_FIGURES: Final = "inbox.staff_figures"
#: From this many lines on a report refuses: it is never worked out from a part.
_MOST: Final = 20000


def _rows(
    db: Session, scope: TenantScope, query: DatasetQuery
) -> list[Mapping[str, Any]]:
    tenant_id = scope.tenant_id
    asked = sa.func.min(
        sa.case((Message.direction == Direction.INBOUND.value, Message.occurred_at))
    )
    opened = (
        sa.select(Message.conversation_id, asked.label("asked"))
        .where(Message.tenant_id == tenant_id)
        .group_by(Message.conversation_id)
        .having(asked.is_not(None))
        .subquery()
    )
    # the first reply a person wrote after the customer's first message
    replies = (
        sa.select(
            Message.conversation_id,
            Message.author_id,
            Message.occurred_at,
            sa.func.row_number()
            .over(
                partition_by=Message.conversation_id,
                order_by=(Message.occurred_at, Message.id),
            )
            .label("place"),
        )
        .join(opened, opened.c.conversation_id == Message.conversation_id)
        .where(
            Message.tenant_id == tenant_id,
            Message.direction == Direction.OUTBOUND.value,
            Message.author_id.is_not(None),
            answers_them(),
            Message.occurred_at >= opened.c.asked,
        )
        .subquery()
    )
    statement = (
        sa.select(
            Conversation.id,
            Conversation.channel,
            opened.c.asked,
            replies.c.author_id,
            replies.c.occurred_at,
        )
        .join(opened, opened.c.conversation_id == Conversation.id)
        .join(
            replies,
            (replies.c.conversation_id == Conversation.id) & (replies.c.place == 1),
        )
        .where(Conversation.tenant_id == tenant_id)
    )
    if query.period_start is not None:
        start = datetime.combine(query.period_start, time.min, query.zone)
        statement = statement.where(replies.c.occurred_at >= start)
    if query.period_end is not None:
        after = query.period_end + timedelta(days=1)
        end = datetime.combine(after, time.min, query.zone)
        statement = statement.where(replies.c.occurred_at < end)
    if not query.viewer.holds(OTHERS_FIGURES):
        statement = statement.where(replies.c.author_id == query.viewer.person_id)
    found = db.execute(
        statement.order_by(replies.c.occurred_at.desc()).limit(_MOST)
    ).all()
    if len(found) >= _MOST:  # an average of a part would be read as the whole
        raise BadRequestError("Too many lines: choose a shorter period.")
    names = {
        row.id: row.display_name
        for row in db.execute(
            sa.select(Party.id, Party.display_name).where(
                Party.tenant_id == tenant_id,
                Party.id.in_({row.author_id for row in found}),
            )
        )
    }
    return [
        {
            "id": str(row.id),
            "person": names.get(row.author_id, ""),
            "channel": row.channel,
            "at": row.occurred_at,
            "minutes": Decimal(
                str(round((row.occurred_at - row.asked).total_seconds() / 60, 1))
            ),
            "count": 1,
        }
        for row in found
    ]


STAFF_FIGURES: Final = Dataset(
    "inbox.staff_answering",
    "First answers by person",
    (
        SourceColumn("id"),
        SourceColumn("person", label="Person", private=True),
        SourceColumn("channel", label="Channel"),
        SourceColumn("at", ColumnType.DATETIME, "When"),
        SourceColumn("minutes", ColumnType.DECIMAL, "Minutes to first answer"),
        SourceColumn("count", ColumnType.INTEGER, "Conversations"),
    ),
    "inbox.read",
    ListedRows(_rows),
    dated=True,
    sees_all=OTHERS_FIGURES,
    key="id",
    holds_no_money=True,
)

BY_PERSON: Final = ReportDefinition(
    "inbox.by_person",
    "Time to first answer by person",
    # each line carries its count: the average is the minutes over it
    ReportShape(
        "inbox.staff_answering",
        group_by=("person",),
        totals=(Total("count"), Total("minutes")),
    ),
)
