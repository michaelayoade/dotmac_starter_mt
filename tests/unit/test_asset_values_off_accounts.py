"""V1, V2, V3: with values off a purchase and its differences belong on the
category's expense account. Written, not run.

By hand, made-up: order 1,000.00, bill 1,100.00. Delivery debits expense
1,000.00 against "received, not billed"; the bill clears 1,100.00 of it; the
100.00 difference moves to expense. A return takes 1,100.00 off expense."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions, books, settings

from app.example import buying

EXPENSE, ASSET, PARKED = uuid4(), uuid4(), uuid4()


def _category(tenant_id):
    return SimpleNamespace(
        tenant_id=tenant_id, asset_account_id=ASSET, expense_account_id=EXPENSE
    )


@pytest.mark.parametrize(
    ("values", "expensed", "account"),
    [(True, False, ASSET), (False, False, EXPENSE), (True, True, EXPENSE)],
)
def test_where_a_bought_asset_is_booked(monkeypatch, values, expensed, account):
    tenant_id = uuid4()
    db = SimpleNamespace(get=lambda model, key: _category(tenant_id))
    monkeypatch.setattr(buying, "values_on", lambda *a: values)
    assert buying._category_account(db, tenant_id, uuid4(), expensed) == account


def test_a_dearer_bill_moves_the_difference_to_expense(monkeypatch):
    tenant_id = uuid4()
    asset = SimpleNamespace(
        id=uuid4(), tenant_id=tenant_id, code="made", category_id=uuid4()
    )
    booked = []
    monkeypatch.setattr(books, "_category", lambda *a: _category(tenant_id))
    monkeypatch.setattr(books, "has_books", lambda: True)
    monkeypatch.setattr(books, "_without_books", lambda: False)
    monkeypatch.setattr(books, "company_currency", lambda *a: "XTS")
    monkeypatch.setattr(books, "_event", lambda *a, **k: None)
    monkeypatch.setattr(
        books,
        "bound_ledger",
        lambda: SimpleNamespace(book=lambda db, **k: booked.append(k["entry"])),
    )

    books._expense_the_difference(
        SimpleNamespace(flush=lambda: None),
        asset,
        Decimal("100.00"),
        uuid4(),
        date(2030, 1, 1),
        None,
        PARKED,
    )

    [entry] = booked
    assert [(x.account_id, x.debit, x.credit) for x in entry.lines] == [
        (EXPENSE, Decimal("100.00"), Decimal(0)),
        (PARKED, Decimal(0), Decimal("100.00")),
    ]


def test_values_stay_on_while_a_disposal_waits():
    db = SimpleNamespace(scalar=lambda query: uuid4())
    with pytest.raises(ValueError, match="approved disposals"):
        settings._nothing_on_the_books(db, uuid4(), False)


def test_no_disposal_with_a_book_is_reversed_while_values_are_off(monkeypatch):
    monkeypatch.setattr(actions, "_session", lambda row: None)
    monkeypatch.setattr(actions, "_values", lambda *a: False)
    locked = SimpleNamespace(all=lambda model: [SimpleNamespace()])
    row = SimpleNamespace(tenant_id=uuid4())
    assert actions._may_reverse(locked, row) == "Switch values on first."
