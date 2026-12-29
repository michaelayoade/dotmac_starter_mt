"""The customer's own quote in the portal, as declared. New tests, unrun; the
pages against a database are not covered here."""

from __future__ import annotations

from dotmac_kernel.doctype import CUSTOMER
from dotmac_sales.manifest import module
from dotmac_sales.models import Quote, QuoteLine


def _said(model: type) -> object:
    return next(s for s in model.__kind__.shown if s.audience == CUSTOMER)  # type: ignore[attr-defined]


def test_a_customer_never_sees_a_draft_and_answers_only_their_own() -> None:
    said = _said(Quote)
    assert said.account == "customer_id"  # type: ignore[attr-defined]
    ((column, values),) = said.only  # type: ignore[attr-defined]
    assert column == "status" and "draft" not in values
    assert said.actions == ("agree", "reject")  # type: ignore[attr-defined]
    assert said.sealed == ("agree",) and said.seen == "viewed_at"  # type: ignore[attr-defined]
    assert _said(QuoteLine).account == ""  # type: ignore[attr-defined]


def test_no_staff_member_accepts_in_the_customers_name() -> None:
    (right,) = (p for p in module.permissions if p.code == "sales.quote.agree")
    assert right.default_roles == (right.code,)
