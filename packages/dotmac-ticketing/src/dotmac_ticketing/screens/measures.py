"""Tickets measured: one line per measured moment, and what is made of them.

Every figure comes with its number of cases; none is combined into a score. A
colleague's figure takes ``ticketing.staff_figures`` (the rule of measures).
"""

from __future__ import annotations

from typing import Any, Final

import sqlalchemy as sa
import sqlalchemy.orm
from dotmac_kernel.dataset_query import equals, field, query_dataset
from dotmac_kernel.datasets import ColumnType
from dotmac_kernel.measures import Measure

from dotmac_ticketing import facts
from dotmac_ticketing.models import TicketFact
from dotmac_ticketing.screens.staff_figures import OTHERS_FIGURES

FACTS: Final = query_dataset(
    code="ticketing.facts",
    label="Tickets: measured moments",
    permission="ticketing.read",
    model=TicketFact,
    organisation=TicketFact.tenant_id,
    key="id",
    sees_all=OTHERS_FIGURES,
    own=lambda viewer: TicketFact.person_id == viewer.person_id,
    period=TicketFact.at,
    fields=(
        field("id", TicketFact.id, "Id"),
        field("at", TicketFact.at, "When", ColumnType.DATETIME),
        field("record_kind", sa.literal("ticketing.ticket"), "Kind of record"),
        field("record", TicketFact.ticket_id, "Ticket"),
        field("person_id", TicketFact.person_id, "Person id"),
        field("team_id", TicketFact.team_id, "Team id"),
        field("fact", TicketFact.fact, "What"),
        field("hours", TicketFact.hours, "Working hours with us", ColumnType.DECIMAL),
        field(
            "waiting_hours",
            TicketFact.waiting_hours,
            "Working hours with the customer",
            ColumnType.DECIMAL,
        ),
    ),
    filters=(equals("person_id"), equals("team_id"), equals("fact")),
)


_LATER = sa.orm.aliased(TicketFact)


def _stood(viewer: Any) -> Any:
    """A solving counted for who had the ticket, unless a later line says it
    was opened again too soon."""
    return sa.and_(
        TicketFact.fact == facts.SOLVED_HELD,
        # the column is named: a bare EXISTS reads "*", which no reader can see
        ~sa.select(_LATER.id)
        .where(
            _LATER.tenant_id == TicketFact.tenant_id,
            _LATER.ticket_id == TicketFact.ticket_id,
            _LATER.fact == facts.UNSOLVED,
            _LATER.at == TicketFact.at,
        )
        .exists(),
    )


SOLVINGS: Final = query_dataset(
    code="ticketing.solvings",
    label="Tickets: solved and still so",
    permission="ticketing.read",
    model=TicketFact,
    organisation=TicketFact.tenant_id,
    key="id",
    sees_all=OTHERS_FIGURES,
    own=lambda viewer: TicketFact.person_id == viewer.person_id,
    barred=_stood,
    period=TicketFact.at,
    fields=(
        field("id", TicketFact.id, "Id"),
        field("at", TicketFact.at, "When", ColumnType.DATETIME),
        field("record_kind", sa.literal("ticketing.ticket"), "Kind of record"),
        field("record", TicketFact.ticket_id, "Ticket"),
        field("person_id", TicketFact.person_id, "Person id"),
        field("team_id", TicketFact.team_id, "Team id"),
        field("fact", TicketFact.fact, "What"),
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
    better: bool | None = False,
    data: str = "ticketing.facts",
) -> Measure:
    return Measure(
        f"ticketing.{code}",
        label,
        meaning,
        data,
        "median" if value else "count",
        "hours" if value else "count",
        better,
        value=value,
        where={"fact": fact},
    )


MEASURES: Final = (
    _measure(
        "first_answer_time",
        "Time to first answer (tickets)",
        "Working hours from the opening to the first reply a member of staff "
        "wrote where the requester reads it; the middle value.",
        facts.FIRST_ANSWER,
        value="hours",
    ),
    _measure(
        "solving_time",
        "Time to solve (tickets)",
        "Working hours a ticket was with us from its opening or last reopening "
        "until solved, waiting for the customer left out; the middle value.",
        facts.SOLVED,
        value="hours",
    ),
    _measure(
        "customer_time",
        "Waiting for the customer (tickets)",
        "Working hours a solved ticket stood waiting for the customer in that "
        "round; the middle value.",
        facts.SOLVED,
        value="waiting_hours",
        better=None,
    ),
    _measure(
        "solved",
        "Tickets solved",
        "How often a running ticket was resolved or closed.",
        facts.SOLVED,
        better=True,
    ),
    _measure(
        "ended_by_itself",
        "Tickets ended by themselves",
        "How often a timer or a rule resolved or closed a ticket, with nobody "
        "pressing.",
        facts.BY_ITSELF,
        better=None,
    ),
    _measure(
        "solved_for_good",
        "Tickets solved that stayed solved",
        "A ticket that was resolved or closed and not opened again within the "
        "days set in the settings, counted for who had it when it was solved.",
        facts.SOLVED_HELD,
        better=True,
        data="ticketing.solvings",
    ),
    _measure(
        "reopened",
        "Tickets opened again",
        "How often a resolved or closed ticket was opened again.",
        facts.REOPENED,
    ),
    _measure(
        "handed_on",
        "Tickets handed on",
        "How often a ticket left a person for somebody else or nobody, counted "
        "for who had it.",
        facts.HANDED_ON,
        better=None,
    ),
)

__all__ = ["FACTS", "MEASURES", "SOLVINGS"]
