"""Every entry of expenses is written while a command of expenses runs: the
ledger moves a journal's status, and nothing else may."""

from __future__ import annotations

import inspect

from dotmac_expenses import bank_pay, money, steps


def test_a_press_that_moves_no_status_has_its_own_command() -> None:
    assert "expenses.step_booked" in steps.STEPS
    step = steps.kept(object(), "expenses.payments.record")
    assert step.to is None


def test_the_bank_line_carries_its_entry_with_its_command() -> None:
    for paid in (bank_pay._claim_paid, bank_pay._advance_paid):
        source = inspect.getsource(paid)
        assert "then=True" in source and "booking)]" in source


def test_no_entry_is_written_beside_the_press() -> None:
    for press in (
        money.pay_claim_by_hand,
        money.undo_claim_payment,
        money.use_advance,
        money.repay_advance,
        money.undo_advance_use,
        money.undo_advance_payment,
        money.cancel_approved_claim,
        money.book_claim,
    ):
        source = inspect.getsource(press)
        assert "then" in source, press.__name__
