"""Credit and goodwill are declared on the invoice, under billing's own rights."""

from __future__ import annotations

from decimal import Decimal

from dotmac_billing import account_pages, invoice_page  # noqa: F401


def test_the_invoice_offers_credit_and_goodwill_to_staff_only() -> None:
    offered = {a.code for a in invoice_page.INVOICE.kind.declared.spec.actions}
    assert {"credit", "goodwill"} <= offered
    assert all(
        not said.actions for said in invoice_page.models.BillingDocument.__kind__.shown
    )


def test_a_reason_names_the_ticket_it_came_from() -> None:
    assert invoice_page._reason({"why": "Outage", "ticket": " T-1 "}) == (
        "Outage (ticket T-1)"
    )
    assert invoice_page._reason({"why": "Outage", "ticket": ""}) == "Outage"


def test_both_show_their_answer_before_the_press() -> None:
    offered = {a.code: a for a in invoice_page.INVOICE.kind.declared.spec.actions}
    assert offered["credit"].works_out is invoice_page._credit_works
    assert offered["goodwill"].works_out is invoice_page._goodwill_works


def test_the_answer_says_what_is_credited_and_what_stays() -> None:
    invoice = type("Invoice", (), {"minor_units": 2, "currency": "EUR"})()
    worked = invoice_page.CreditWorked(*(Decimal(n) for n in (10, 1, 11, 0, 11)))
    answer = invoice_page._answer(invoice, worked)
    assert ("Credit", "11.00") in answer.rows
    assert answer.totals == (("Credit EUR", Decimal(11)),)
