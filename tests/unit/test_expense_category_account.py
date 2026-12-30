"""A category's account is set on the category's own form."""

from __future__ import annotations

from dotmac_expenses.models import ExpenseCategory
from dotmac_expenses.web import router
from dotmac_kernel.doctype import Use


def test_the_form_takes_the_account() -> None:
    said = ExpenseCategory.__table__.c.expense_account_id.info
    assert Use.CHANGE in next(iter(said.values())).uses
    assert ExpenseCategory.__kind__.change == "expenses.settings.manage"


def test_no_hand_route_sets_it() -> None:
    assert not [r for r in router.routes if r.path.endswith("/pay/category")]  # type: ignore[attr-defined]
