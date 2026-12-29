"""An account's status is written by a declared step on every road (written
new from the rules, not run)."""

from __future__ import annotations

from dotmac_customers import service
from dotmac_customers.models import CUSTOMER_STEPS, CustomerAccount
from dotmac_kernel.doctype import kind_of


def _actions() -> dict[str, object]:
    kind = kind_of(CustomerAccount.__table__)
    assert kind is not None
    return {one.code: one for one in kind.lifecycle.actions}


def test_every_move_a_button_allows_has_a_step_for_the_job_only() -> None:
    declared = _actions()
    for button in CUSTOMER_STEPS:
        for before in button.from_states:
            table = service._REOPENS if before == "closed" else service._MOVES
            move = declared[table[button.to]]
            assert before in move.from_states and move.to == button.to
            assert move.job_only and move.follows


def test_a_returning_customer_goes_from_closed_to_new() -> None:
    move = _actions()[service._REOPENS["new"]]
    assert move.from_states == ("closed",) and move.to == "new"


def test_no_move_leaves_closed_but_the_two_reopenings() -> None:
    declared = _actions()
    assert all(
        "closed" not in declared[code].from_states for code in service._MOVES.values()
    )
    assert all(
        declared[code].from_states == ("closed",) for code in service._REOPENS.values()
    )


def test_an_account_may_be_born_active_and_no_later() -> None:
    kind = kind_of(CustomerAccount.__table__)
    assert kind is not None and kind.lifecycle.may_start == ("active",)


def test_closing_an_unused_account_follows_its_own_cause() -> None:
    assert _actions()["close_unused"].follows == ("never_used",)
