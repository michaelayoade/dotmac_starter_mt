"""Before a handover: "last day charged elsewhere" includes that day, and
everything under way is named with what ends it.

Not run: testing is off."""

from __future__ import annotations

import uuid
from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_subscriptions import handover, handover_checks
from dotmac_subscriptions.handover_checks import first_day_here, under_way

TENANT = uuid.uuid4()


def test_the_day_said_is_the_last_one_elsewhere() -> None:
    assert first_day_here(date(2027, 1, 14)) == date(2027, 1, 15)


def _row(**said):
    return SimpleNamespace(**{"ask_again": False, "credit_left": False} | said)


def _look(
    monkeypatch, *, rows=(), changes=(), ahead=None, state="paid", to=False, **said
):
    monkeypatch.setattr(
        handover_checks,
        "line_state",
        stand_in(
            handover_checks.line_state,
            lambda *a: None if state is None else SimpleNamespace(state=state),
        ),
    )
    found = [list(rows), list(changes)]
    db = SimpleNamespace(
        scalars=lambda *a: SimpleNamespace(all=lambda rest=found.pop(0): rest),
        scalar=lambda *a: ahead,
    )
    contract = SimpleNamespace(
        **{
            "id": uuid.uuid4(),
            "setup_price": None,
            "held_for_payment": False,
            "end_owed": False,
        }
        | said
    )
    return under_way(db, TENANT, contract, to_elsewhere=to)


def test_nothing_under_way(monkeypatch) -> None:
    assert _look(monkeypatch, rows=[_row()]) == []


@pytest.mark.parametrize(
    "given",
    [
        {"rows": [_row(ask_again=True)]},
        {"rows": [_row(credit_left=True)]},
        {"rows": [_row()], "state": "waiting"},
        {"rows": [_row()], "state": "taken_back"},
        {"rows": [_row()], "state": None},
        {"changes": [SimpleNamespace(state="waiting", booked=False)]},
        {"changes": [SimpleNamespace(state="applied", booked=False)]},
        {"ahead": uuid.uuid4()},
        {"held_for_payment": True},
        {"end_owed": True, "to": True},
    ],
)
def test_each_is_named(monkeypatch, given) -> None:
    (said,) = _look(monkeypatch, **given)

    assert said.endswith(".")


def test_a_charge_a_person_stopped_is_settled(monkeypatch) -> None:
    """D-1230."""
    monkeypatch.setattr(handover_checks, "_row_key", lambda row: None)
    monkeypatch.setattr(
        handover_checks,
        "charge_stopped",
        stand_in(handover_checks.charge_stopped, lambda *a: True),
    )

    assert _look(monkeypatch, rows=[_row()], state="needs_a_look") == []


def test_a_last_part_owed_does_not_stop_one_coming_here(monkeypatch) -> None:
    assert _look(monkeypatch, end_owed=True) == []


def test_every_giver_of_use_is_asked_and_the_latest_day_stays(monkeypatch) -> None:
    """D-1269: who keeps use and who keeps fees each say what holds it."""
    use = SimpleNamespace(
        open=lambda *a: ["Extra use waits."],
        charged_up_to=lambda *a: date(2026, 11, 30),
    )
    fees = SimpleNamespace(open=lambda *a: ["A fee waits."])
    monkeypatch.setattr(
        handover_checks,
        "active_contributions",
        lambda point: (SimpleNamespace(target=use), SimpleNamespace(target=fees)),
    )

    assert _look(monkeypatch, to=True) == ["Extra use waits.", "A fee waits."]
    assert _look(monkeypatch) == []  # coming here nothing of this holds it
    assert handover_checks.use_charged_up_to(None, TENANT, uuid.uuid4(), None) == date(
        2026, 11, 30
    )


@pytest.mark.parametrize(
    ("usage_day", "first", "whole", "unread"),
    [
        (None, date(2027, 1, 15), False, True),  # this month comes here, not read
        (None, date(2027, 1, 15), True, False),
        (None, date(2027, 2, 1), False, False),  # it stays with the other system
        (date(2027, 1, 31), date(2027, 1, 1), False, False),  # said charged there
        (date(2026, 12, 31), date(2027, 1, 15), False, True),
    ],
)
def test_a_month_not_read_whole_is_taken_over_only_with_a_yes(
    monkeypatch, usage_day, first, whole, unread
) -> None:
    """D-1320."""
    monkeypatch.setattr(handover, "company_day", lambda *a: date(2027, 1, 20))
    monkeypatch.setattr(
        handover,
        "use_read_here",
        stand_in(handover.use_read_here, lambda *a: [(whole, "Use of")]),
    )
    ctx = SimpleNamespace(db=None, tenant_id=TENANT, now=None)
    found = handover.Plan(days={uuid.uuid4(): (first, 0)})
    said = handover.Said("last_day", "moved", usage_day=usage_day)
    assert handover._use_unread(ctx, SimpleNamespace(id=TENANT), said, found) is unread


def test_the_yes_is_part_of_what_was_said_only_when_given() -> None:
    said = handover.said_from({"answer": "nothing", "use_gap": "nobody"})
    assert said.use_gap == "nobody"
    plain = handover.said_from({"answer": "nothing"})
    assert plain.use_gap == ""
    assert handover.digest(TENANT, plain) != handover.digest(TENANT, said)
