"""A status of expenses moves by a command of expenses only (D-396).

Declarations and the command built for a press. Per road (press, refused,
twice) the tests against a database are for phase 13."""

from __future__ import annotations

from dotmac_expenses import steps
from dotmac_expenses.manifest import module
from dotmac_expenses.models import CashAdvance, ExpenseClaim, ExpensePolicy


def test_every_step_has_its_command_in_the_manifest() -> None:
    assert set(steps.STEPS) <= set(module.commands)
    assert set(steps.STEPS) <= set(module.audit_actions)


def test_each_action_with_one_outcome_says_it() -> None:
    ends = {
        (model, a.code): a.to
        for model in (ExpenseClaim, CashAdvance, ExpensePolicy)
        for a in model.__kind__.lifecycle.actions  # type: ignore[attr-defined]
    }
    assert ends[(ExpenseClaim, "submit")] == "submitted"
    assert ends[(ExpenseClaim, "cancel")] == "cancelled"
    assert ends[(ExpenseClaim, "reopen")] == "draft"
    assert ends[(ExpenseClaim, "withdraw_approval")] == "approval_withdrawn"
    assert ends[(CashAdvance, "pay_out")] == "paid_out"
    assert ends[(CashAdvance, "take_back_payment")] == "approved"
    assert ends[(ExpensePolicy, "publish")] == "published"


def test_each_decision_has_its_command() -> None:
    assert {
        "expenses.step_claim_approved",
        "expenses.step_claim_rejected",
        "expenses.step_claim_returned",
        "expenses.step_advance_approved",
        "expenses.step_advance_rejected",
    } <= set(module.commands)
