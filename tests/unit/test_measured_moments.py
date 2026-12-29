"""Hours are split by whose turn it was, and a moment says who did it (written,
not run)."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import uuid4

from dotmac_inbox import facts as inbox_facts
from dotmac_ticketing import facts as ticket_facts
from dotmac_ticketing.contracts import TicketActor
from dotmac_ticketing.lifecycle import Status


def _at(hour: int) -> datetime:
    return datetime(2026, 1, 5, hour, tzinfo=UTC)


def test_the_turns_of_a_conversation() -> None:
    said = [
        ("inbound", _at(9)),
        ("inbound", _at(10)),
        ("internal", _at(10)),
        ("outbound", _at(11)),
        ("inbound", _at(14)),
    ]
    assert inbox_facts._turns(said, _at(16)) == [
        (True, _at(9), _at(11)),
        (False, _at(11), _at(14)),
        (True, _at(14), _at(16)),
    ]


def test_a_handover_counts_for_who_had_it() -> None:
    added: list = []
    had = uuid4()
    ticket = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), assigned_to_id=had, assigned_team_id=None
    )
    db = SimpleNamespace(add=added.append)
    ticket_facts.handed_on(db, ticket, had, _at(9))
    assert added == []
    ticket_facts.handed_on(db, ticket, uuid4(), _at(9))
    assert (added[0].fact, added[0].person_id) == ("handed_on", had)


def test_what_a_customer_does_is_nobodys_work() -> None:
    added: list = []
    ticket = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), status="resolved", assigned_team_id=None
    )
    customer = TicketActor("customer", uuid4())
    ticket_facts.moved(
        SimpleNamespace(add=added.append, scalar=lambda q: None),
        ticket,
        Status.OPEN, customer, _at(9)
    )
    assert (added[0].fact, added[0].person_id) == ("reopened", None)


def test_opened_again_soon_means_it_was_not_solved(monkeypatch) -> None:
    had = uuid4()
    held = SimpleNamespace(at=_at(9), person_id=had, team_id=None)
    ticket = SimpleNamespace(
        id=uuid4(), tenant_id=uuid4(), status="resolved", assigned_team_id=None
    )
    monkeypatch.setattr(ticket_facts, "resolve", lambda *a, **k: 7)
    for reopened, expected in (
        (_at(10), ["reopened", "unsolved"]),
        (_at(9).replace(day=20), ["reopened"]),
    ):
        added: list = []
        ticket_facts.moved(
            SimpleNamespace(add=added.append, scalar=lambda q: held),
            ticket,
            Status.OPEN,
            TicketActor("customer", uuid4()),
            reopened,
        )
        assert [one.fact for one in added] == expected
    assert added[0].person_id is None
