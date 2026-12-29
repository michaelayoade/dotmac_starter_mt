"""A customer's answer, a merge, and the tickets of an outage (D-697, 699, 701)."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_inbox.screens.receive import is_automatic
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_ticketing import facts
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.screens import notices

_T, _ID = UUID(int=1), UUID(int=2)


@pytest.mark.parametrize(
    ("subject", "automatic"),
    [("Automatic reply: T-1", True), ("Out of office", True), ("Still down", False)],
)
def test_an_answer_a_program_wrote_is_not_the_customers(
    subject: str, automatic: bool
) -> None:
    assert is_automatic(subject) is automatic


def test_a_merge_counts_as_solved_for_nobody(monkeypatch) -> None:
    written: list[object] = []
    monkeypatch.setattr(facts, "_write", lambda *a: written.append(a))
    ticket = SimpleNamespace(status=Status.OPEN.value)
    facts.moved(None, ticket, Status.MERGED, None, datetime.now(UTC))
    assert written == []


@pytest.mark.parametrize(
    ("status", "solved_days_ago", "moves", "follows"),
    [
        (Status.WAITING_ON_CUSTOMER, None, 1, 0),
        (Status.RESOLVED, 6, 1, 0),
        (Status.RESOLVED, 8, 0, 1),
        (Status.OPEN, None, 0, 0),
        (Status.CANCELLED, None, 0, 0),
    ],
)
def test_what_an_answer_does_to_the_ticket(
    monkeypatch, status, solved_days_ago, moves, follows
) -> None:
    solved = (
        None
        if solved_days_ago is None
        else datetime.now(UTC) - timedelta(days=solved_days_ago)
    )
    ticket = SimpleNamespace(
        id=_ID,
        number="T-1",
        status=status.value,
        version=1,
        resolved_at=solved,
        closed_at=None,
    )
    moved: list[object] = []
    followed: list[object] = []
    monkeypatch.setattr(notices, "tickets_by_id", lambda *a, **k: {_ID: ticket})
    monkeypatch.setattr(notices, "resolve_value", lambda *a, **k: 7)
    monkeypatch.setattr(notices.actions, "move_ticket", lambda *a, **k: moved.append(k))
    monkeypatch.setattr(
        notices,
        "_follow_up",
        stand_in(notices._follow_up, lambda *a: followed.append(a)),
    )
    monkeypatch.setattr(
        notices, "_tell_handler", stand_in(notices._tell_handler, lambda *a: None)
    )
    notices.customer_wrote(None, _T, _ID, key="c1")
    assert (len(moved), len(followed)) == (moves, follows)


def _ticket(**more):
    values = {
        "id": _ID,
        "number": "T-1",
        "status": Status.RESOLVED.value,
        "version": 1,
        "merged_into_id": None,
        "resolved_at": datetime.now(UTC) - timedelta(days=1),
        "closed_at": None,
    }
    return SimpleNamespace(**{**values, **more})


def _heard(monkeypatch, tickets, **said):
    """What ``customer_wrote`` moved and whom it told."""
    moved: list[object] = []
    told: list[object] = []
    monkeypatch.setattr(
        notices,
        "tickets_by_id",
        lambda *a, ids, **k: {one: tickets[one] for one in ids},
    )
    monkeypatch.setattr(notices, "resolve_value", lambda *a, **k: 7)
    monkeypatch.setattr(notices.actions, "move_ticket", lambda *a, **k: moved.append(k))
    monkeypatch.setattr(
        notices,
        "_tell_handler",
        stand_in(notices._tell_handler, lambda *a: told.append(a[2:4])),
    )
    # the last change of status is the solving
    db = SimpleNamespace(scalar=lambda _q: None)
    notices.customer_wrote(db, _T, _ID, key="c1", **said)
    return moved, told


@pytest.mark.parametrize(("hours_ago", "moves"), [(48, 0), (1, 1)])
def test_an_answer_written_before_it_was_solved_does_not_open_it(
    monkeypatch, hours_ago, moves
) -> None:
    written = datetime.now(UTC) - timedelta(hours=hours_ago)
    moved, told = _heard(monkeypatch, {_ID: _ticket()}, written=written)
    assert (len(moved), len(told)) == (moves, 1)


def test_an_answer_on_a_merged_ticket_goes_to_the_one_kept(monkeypatch) -> None:
    kept = _ticket(id=UUID(int=3), number="T-2", status=Status.OPEN.value)
    gone = _ticket(status=Status.MERGED.value, merged_into_id=kept.id)
    moved, told = _heard(monkeypatch, {_ID: gone, kept.id: kept})
    assert moved == []
    ((ticket, number),) = told
    assert ticket is kept
    assert number.startswith("T-2") and "T-1" in number


@pytest.mark.parametrize("status", [Status.NEW, Status.OPEN, Status.CANCELLED])
def test_an_answer_on_one_in_work_is_heard_and_changes_nothing(
    monkeypatch, status
) -> None:
    moved, told = _heard(monkeypatch, {_ID: _ticket(status=status.value)})
    assert (len(moved), len(told)) == (0, 1)


def test_who_asked_gets_the_mail_where_nobody_opened_it(monkeypatch) -> None:
    asked = UUID(int=7)
    ticket = SimpleNamespace(
        customer_id=UUID(int=8), opened_by_id=None, requested_by_id=asked
    )
    monkeypatch.setattr(notices, "someone_signs_in", lambda *a, **k: True)
    assert notices.recipient_of(None, _T, ticket) == asked
