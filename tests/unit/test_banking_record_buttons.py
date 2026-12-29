"""Each button of a banking page goes by the module's own command."""

from __future__ import annotations

from dotmac_banking import commands
from dotmac_banking.models import BankStatement, MatchDecision, Reconciliation
from dotmac_kernel import record_actions


def test_every_button_is_carried() -> None:
    for model, code in (
        (Reconciliation, "approve"),
        (Reconciliation, "refuse"),
        (Reconciliation, "correct"),
        (Reconciliation, "delete"),
        (BankStatement, "prepare"),
        (BankStatement, "book_by_rules"),
        (MatchDecision, "reverse"),
    ):
        assert (model, code) in record_actions._OWN


def test_only_an_unapproved_reconciliation_is_deleted() -> None:
    assert commands.DELETE_RECONCILIATION.move is not None
    assert commands.DELETE_RECONCILIATION.move.from_states == ("prepared", "rejected")
