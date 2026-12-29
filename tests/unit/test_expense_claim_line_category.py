"""A claim line's category is a link, so its name can be shown and chosen."""

from __future__ import annotations

from dotmac_expenses import manifest  # noqa: F401
from dotmac_expenses.models import ExpenseClaimLine
from dotmac_kernel.doctype import field_of


def test_the_category_of_a_claim_line_is_a_link() -> None:
    held = field_of(ExpenseClaimLine.__table__.c.category_id)
    assert held is not None
    assert held.link and held.link.endswith("expense_category")
