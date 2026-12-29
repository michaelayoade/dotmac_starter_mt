"""A refused claim can be corrected and handed in again, as a declared action."""

from __future__ import annotations

from dotmac_expenses import manifest  # noqa: F401
from dotmac_expenses.models import ExpenseClaim


def test_a_rejected_claim_has_the_action() -> None:
    steps = {a.code: a for a in ExpenseClaim.__kind__.lifecycle.actions}
    assert steps["reopen"].from_states == ("rejected",)
    assert not steps["reopen"].by_rule
