"""An asset sale on an invoice: its own role, its own account, never revenue.
Made-up figures. Written, not run (no tests until phase 13)."""

from datetime import date
from decimal import Decimal
from uuid import uuid4

from dotmac_billing.money_commands import entry_of
from dotmac_posting_contracts import billing as cat

D = Decimal
DAY = date(2026, 12, 1)


def _said(*lines):
    return {
        "currency": "XTS",
        "minor_units": 2,
        "lines": [
            {"role": role, "keys": [], "amount": amount} for role, amount in lines
        ],
    }


def test_the_role_takes_no_key_and_no_wildcard():
    role = next(r for r in cat.catalogue_data()["roles"] if r["role"] == cat.ASSET_SALE)
    assert role["mapping_keys"] == [] and not role["wildcard_allowed"]


def test_the_sale_books_to_the_named_account():
    account = uuid4()
    said = _said(("receivable", 107500), (cat.ASSET_SALE, -100000))
    receivable, sale = entry_of(said, DAY, account).lines
    assert receivable.role == "receivable" and receivable.account_id is None
    assert sale.account_id == account and sale.role == ""
    assert (sale.debit, sale.credit) == (D(0), D("1000.00"))


def test_without_an_account_it_stays_the_role():
    (sale,) = entry_of(_said((cat.ASSET_SALE, -100000)), DAY).lines
    assert sale.role == cat.ASSET_SALE and sale.account_id is None


def test_the_line_is_not_offered_where_nothing_gives_an_account(monkeypatch):
    from dotmac_billing import invoice_draft as drafts

    monkeypatch.setattr(drafts, "sells_assets", lambda: False)
    assert not drafts._offered("asset_sale") and drafts._offered("service")
    monkeypatch.setattr(drafts, "sells_assets", lambda: True)
    assert drafts._offered("asset_sale")
