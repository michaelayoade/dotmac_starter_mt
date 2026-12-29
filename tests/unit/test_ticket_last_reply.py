"""A rule can count the days a ticket has had no answer."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from dotmac_kernel.command_guard import by_rule
from dotmac_kernel.datasets import Use
from dotmac_ticketing import service
from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.screens.tickets import TICKETS


class _Db:
    def __init__(self) -> None:
        self.ran: list[Any] = []

    def execute(self, statement: Any) -> None:
        self.ran.append(statement)


def _note(actor: TicketActor, internal: bool = False) -> list[str]:
    db = _Db()
    service._note_answer(
        db,  # type: ignore[arg-type]
        uuid4(),
        uuid4(),
        actor,
        internal,
        datetime.now(UTC),
    )
    return [str(s) for s in db.ran]


def test_the_date_is_offered_to_a_rule() -> None:
    assert TICKETS.data.allows("unanswered_since", Use.LIST)


def test_an_internal_note_does_neither() -> None:
    assert _note(TicketActor.staff(uuid4()), internal=True) == []


def test_a_staff_answer_stops_the_clock_but_not_one_a_rule_gives() -> None:
    assert "coalesce" not in _note(TicketActor.staff(uuid4()))[0]
    with by_rule():
        assert _note(TicketActor.staff(uuid4())) == []


@pytest.mark.parametrize("kind", ["customer", "employee"])
def test_a_second_message_keeps_the_first_ones_time(kind: str) -> None:
    actor = TicketActor(kind=kind, party_id=uuid4())  # type: ignore[arg-type]
    assert "coalesce" in _note(actor)[0]
