"""Conversations measured: one line per measured moment, and what is made of
them.

Every figure comes with its number of cases; none is combined into a score. A
colleague's figure takes ``inbox.staff_figures`` (the rule of measures).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Final

import sqlalchemy as sa
from dotmac_kernel.dataset_query import equals, field, query_dataset
from dotmac_kernel.datasets import ColumnType
from dotmac_kernel.measures import Measure

from dotmac_inbox import facts
from dotmac_inbox.models import ConversationFact
from dotmac_inbox.screens.staff_figures import OTHERS_FIGURES
from dotmac_inbox.screens.standing import RATINGS_FEWEST

FACTS: Final = query_dataset(
    code="inbox.facts",
    label="Conversations: measured moments",
    permission="inbox.read",
    model=ConversationFact,
    organisation=ConversationFact.tenant_id,
    key="id",
    sees_all=OTHERS_FIGURES,
    own=lambda viewer: ConversationFact.person_id == viewer.person_id,
    period=ConversationFact.at,
    fields=(
        field("id", ConversationFact.id, "Id"),
        field("at", ConversationFact.at, "When", ColumnType.DATETIME),
        field("record_kind", sa.literal("inbox.conversation"), "Kind of record"),
        field("record", ConversationFact.conversation_id, "Conversation"),
        field("person_id", ConversationFact.person_id, "Person id"),
        field("team_id", ConversationFact.team_id, "Team id"),
        field("fact", ConversationFact.fact, "What"),
        field(
            "hours",
            ConversationFact.hours,
            "Working hours with us",
            ColumnType.DECIMAL,
        ),
        field(
            "waiting_hours",
            ConversationFact.waiting_hours,
            "Working hours with the customer",
            ColumnType.DECIMAL,
        ),
        field("score", ConversationFact.score, "Rating", ColumnType.INTEGER),
    ),
    filters=(equals("person_id"), equals("team_id"), equals("fact")),
)


def _measure(
    code: str,
    label: str,
    meaning: str,
    fact: str,
    *,
    value: str = "",
    operation: str = "",
    unit: str = "",
    better: bool | None = False,
) -> Measure:
    return Measure(
        f"inbox.{code}",
        label,
        meaning,
        "inbox.facts",
        operation or ("median" if value else "count"),
        unit or ("hours" if value else "count"),
        better,
        value=value,
        where={"fact": fact},
    )


MEASURES: Final = (
    _measure(
        "first_answer_time",
        "Time to first answer (conversations)",
        "Working hours from what the customer wrote to a person's first answer "
        "that was really sent, in each round; the middle value. A failed send "
        "does not count; what was counted earlier stays.",
        facts.FIRST_ANSWER,
        value="hours",
    ),
    _measure(
        "solving_time",
        "Time to solve (conversations)",
        "Working hours a finished round was waiting for us, waiting for the "
        "customer left out; the middle value.",
        facts.SOLVED,
        value="hours",
    ),
    _measure(
        "customer_time",
        "Waiting for the customer (conversations)",
        "Working hours a finished round was waiting for the customer; the middle "
        "value.",
        facts.SOLVED,
        value="waiting_hours",
        better=None,
    ),
    _measure(
        "solved",
        "Conversations solved",
        "How often a conversation was ended.",
        facts.SOLVED,
        better=True,
    ),
    _measure(
        "reopened",
        "Conversations opened again",
        "How often an ended conversation was opened again.",
        facts.REOPENED,
    ),
    _measure(
        "handed_on",
        "Conversations handed on",
        "How often a conversation left a person for somebody else or nobody, "
        "counted for who had it.",
        facts.HANDED_ON,
        better=None,
    ),
    replace(
        _measure(
            "rating",
            "What customers say (conversations)",
            "The average of the stars customers gave, counted for who had answered.",
            facts.RATED,
            value="score",
            operation="average",
            unit="rating",
            better=True,
        ),
        fewest=RATINGS_FEWEST,
    ),
)

__all__ = ["FACTS", "MEASURES"]
