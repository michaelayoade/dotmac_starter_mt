"""When a sale may be booked, and on which account. Stand-ins for billing and
the ledger. Written, not run."""

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions, sale
from dotmac_kernel.money_checks import NotHere
from dotmac_kernel.testing.stand_ins import stand_in

D = Decimal


@pytest.mark.parametrize(
    ("kind", "taken"),
    [("ASSET", True), ("LIABILITY", True), (None, True), ("REVENUE", False)],
)
def test_an_income_account_is_no_sale_account(monkeypatch, kind, taken):
    account = uuid4()
    monkeypatch.setattr(sale, "resolve", lambda *a, **k: str(account))
    monkeypatch.setattr(
        sale, "account_class", stand_in(sale.account_class, lambda *a: kind)
    )
    assert sale.sale_account(None, uuid4()) == (account if taken else None)


def _billing(figures=None, numbered=None):
    return SimpleNamespace(
        figures=lambda *a: figures,
        numbered=lambda *a: numbered,
        open_draft=lambda *a: False,
    )


@pytest.mark.parametrize(
    ("figures", "said"),
    [
        (None, "Issue the sale's invoice first."),
        (("void", "500"), "The sale's invoice was taken back."),
        (("credited", "500"), "The sale's invoice was taken back."),
        (
            ("issued", "400"),
            "The invoice says another amount than the money coming in.",
        ),
    ],
)
def test_a_drafted_sale_books_only_as_issued(monkeypatch, figures, said):
    found = None
    if figures:
        found = sale.SaleFigures("INV-1", D(figures[1]), "XTS", figures[0])
    monkeypatch.setattr(sale, "partner", lambda: _billing(found))
    monkeypatch.setattr(actions, "_session", lambda row: None)
    row = SimpleNamespace(
        invoice_ref=None,
        invoice_draft_id=uuid4(),
        proceeds=D("500"),
        selling_costs=D(0),
        tenant_id=uuid4(),
    )
    assert actions._sale_lacks(row) == said


def test_a_typed_number_billing_does_not_know_is_refused(monkeypatch):
    monkeypatch.setattr(sale, "partner", lambda: _billing())
    monkeypatch.setattr(actions, "_session", lambda row: None)
    row = SimpleNamespace(
        invoice_ref="INV-9", invoice_draft_id=None, selling_costs=D(0), tenant_id=None
    )
    assert actions._sale_lacks(row) == "There is no invoice with that number."


def test_without_billing_nothing_is_offered_asked_or_counted(monkeypatch):
    monkeypatch.setattr(sale, "partner", lambda: None)
    assert not sale._offered({"method": "sale", "status": "approved"})
    assert sale.rights() == ()
    assert sale._Accounts()(None) == ()
    with pytest.raises(NotHere):
        sale.waiting_rows(None, uuid4())


@pytest.mark.parametrize(
    ("number", "books", "money", "said"),
    [
        (None, True, "sale", "Say the invoice or receipt of the sale."),
        ("R-1", False, None, None),
        ("R-1", True, "sale", None),
        (
            "R-1",
            True,
            "other",
            "The money of a sale goes to the account its invoice books to.",
        ),
    ],
)
def test_without_billing_a_sale_is_recorded_by_hand(
    monkeypatch, number, books, money, said
):
    account = uuid4()
    monkeypatch.setattr(sale, "partner", lambda: None)
    monkeypatch.setattr(sale, "sale_account", lambda *a: account)
    monkeypatch.setattr(actions, "has_books", lambda: books)
    monkeypatch.setattr(actions, "_session", lambda row: None)
    row = SimpleNamespace(
        invoice_ref=number,
        invoice_draft_id=None,
        selling_costs=D(0),
        money_account_id=account if money == "sale" else uuid4(),
        tenant_id=uuid4(),
    )
    assert actions._sale_lacks(row) == said


def _found(standing="issued", net="500"):
    return sale.SaleFigures("INV-1", D(net), "XTS", standing)


@pytest.mark.parametrize(
    ("figures", "used", "said"),
    [
        (("void", "500"), False, "The sale's invoice was taken back."),
        (
            ("issued", "0"),
            False,
            "The invoice says another amount than the money coming in.",
        ),
        (("issued", "500"), True, "That invoice is already on another disposal."),
    ],
)
def test_a_typed_invoice_is_read_as_a_drafted_one(monkeypatch, figures, used, said):
    monkeypatch.setattr(sale, "partner", lambda: _billing(numbered=_found(*figures)))
    monkeypatch.setattr(actions, "_session", lambda row: None)
    monkeypatch.setattr(actions, "_used_by_another", lambda *a: used)
    row = SimpleNamespace(
        invoice_ref="INV-1", invoice_draft_id=None, proceeds=D("500"), tenant_id=None
    )
    assert actions._sale_lacks(row) == said


@pytest.mark.parametrize(
    ("figures", "said"),
    [
        (_found(), "Take the invoice back first."),
        (_found("void"), None),
        (_found("credited", "0"), None),
        (None, None),
    ],
)
def test_no_cancel_while_the_invoice_stands(monkeypatch, figures, said):
    monkeypatch.setattr(sale, "partner", lambda: _billing(figures))
    monkeypatch.setattr(actions, "_session", lambda row: None)
    row = SimpleNamespace(disposed_on=None, invoice_draft_id=uuid4(), tenant_id=None)
    assert actions._may_cancel(None, row) == said


def test_no_cancel_while_a_draft_is_open(monkeypatch):
    open_one = SimpleNamespace(figures=lambda *a: None, open_draft=lambda *a: True)
    monkeypatch.setattr(sale, "partner", lambda: open_one)
    monkeypatch.setattr(actions, "_session", lambda row: None)
    row = SimpleNamespace(disposed_on=None, invoice_draft_id=uuid4(), tenant_id=None)
    assert actions._may_cancel(None, row).startswith("Withdraw")
