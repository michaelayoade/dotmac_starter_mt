"""A status nobody presses moves only as declared (written new from the rules,
not run). The period paid ahead is the one that follows its money."""

from __future__ import annotations

import pytest
from dotmac_kernel.audit_record import (
    StatusByAction,
    _born,
    _moved,
    _steps_by_action,
    status_judged,
)
from dotmac_kernel.doctype import KindError, moved_by_facts
from dotmac_subscriptions.models import SubscriptionNextPeriod
from sqlalchemy import inspect

_TABLE = SubscriptionNextPeriod.__table__
_STATE = _TABLE.c.state

# what the module writes today: paid, the run's end, a payment too small or
# taken back, and a renewal taking it
_MOVES = (
    ("waiting", "held"),
    ("waiting", "used"),
    ("waiting", "given_back"),
    ("held", "used"),
    ("held", "given_back"),
)


@pytest.mark.parametrize(("was", "now"), _MOVES)
def test_a_declared_move_passes(was: str, now: str) -> None:
    assert status_judged(_TABLE)
    _moved(_TABLE, _STATE, was, now)


@pytest.mark.parametrize(
    ("was", "now"),
    [
        ("used", "held"),
        ("used", "given_back"),
        ("given_back", "held"),
        ("held", "waiting"),
    ],
)
def test_any_other_move_is_refused_also_in_an_open_command(was: str, now: str) -> None:
    with pytest.raises(StatusByAction):
        _moved(_TABLE, _STATE, was, now)
    with _steps_by_action([_TABLE], [_TABLE]):
        with pytest.raises(StatusByAction):
            _moved(_TABLE, _STATE, was, now)


@pytest.mark.parametrize("state", ["waiting", "held", "used", "given_back"])
def test_it_is_born_waiting_and_in_no_other_status(state: str) -> None:
    row = SubscriptionNextPeriod(state=state)
    with _steps_by_action([_TABLE], [_TABLE]):
        if state == "waiting":
            _born(_TABLE, row.__mapper__, inspect(row))
        else:
            with pytest.raises(StatusByAction):
                _born(_TABLE, row.__mapper__, inspect(row))


@pytest.mark.parametrize("moves", [{}, {"waiting": ()}])
def test_a_status_with_no_move_is_refused(moves: dict) -> None:
    with pytest.raises(KindError):
        moved_by_facts("state", "why", start="waiting", moves=moves, movers={})


@pytest.mark.parametrize(
    ("movers", "words"),
    [
        ({"held": ("a.b:f",)}, "no function for"),
        ({"held": ("a.b:f",), "used": ()}, "no function for"),
        (
            {"held": ("a.b:f",), "used": ("a.b:f",), "waiting": ("a.b:f",)},
            "to which no move leads",
        ),
        ({"held": ("a.b.f",), "used": ("a.b:f",)}, "package.module:function"),
    ],
)
def test_each_move_names_who_makes_it(movers: dict, words: str) -> None:
    with pytest.raises(KindError, match=words):
        moved_by_facts(
            "state",
            "why",
            start="waiting",
            moves={"waiting": ("held", "used")},
            movers=movers,
        )
