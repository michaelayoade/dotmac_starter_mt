"""An asset that was running before, opened by import and confirmed once.
Written, not run. Made-up figures: cost 1,200,000, written off 300,000, 12 of
48 months, rest 10%, from March: nothing posted."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions, books
from dotmac_assets.contracts import AssetState
from dotmac_assets.models import Asset, AssetBook
from dotmac_kernel.audit_record import _steps_by_action


def _category(tenant_id):
    return SimpleNamespace(
        id=uuid4(),
        tenant_id=tenant_id,
        active=True,
        method="straight_line",
        months=48,
        residual_percent=Decimal(10),
        asset_account_id=uuid4(),
        written_off_account_id=uuid4(),
        expense_account_id=uuid4(),
        gain_loss_account_id=uuid4(),
    )


def _opening(tenant_id, **more):
    return SimpleNamespace(
        **{
            "tenant_id": tenant_id,
            "asset_id": uuid4(),
            "book_kind_id": None,
            "category_id": uuid4(),
            "opened_on": date(2030, 3, 1),
            "cost": Decimal(1200000),
            "written_off": Decimal(300000),
            "months_taken": 12,
            "currency_code": "NGN",
            **more,
        }
    )


def test_confirming_makes_the_ledgers_book_and_puts_it_in_use(monkeypatch):
    tenant_id = uuid4()
    category = _category(tenant_id)
    added = []
    db = SimpleNamespace(get=lambda *a: category, add=added.append, flush=lambda: None)
    asset = SimpleNamespace(state=AssetState.REGISTERED, category_id=None)
    locked = SimpleNamespace(one=lambda model: asset, all=lambda model: [])
    monkeypatch.setattr(actions, "_session", lambda row: db)
    monkeypatch.setattr(actions, "proof_of", lambda *a: "ref")

    # the status moves by its declared step, inside a command
    with _steps_by_action([AssetBook.__table__]):
        actions._open_running(
            locked, _opening(tenant_id), SimpleNamespace(values={}), None
        )

    [book] = added
    assert (book.cost, book.written_off, book.months_taken) == (1200000, 300000, 12)
    assert book.written_through == date(2030, 2, 1)
    assert asset.state == AssetState.IN_SERVICE
    amount, months = books.periods_due(book, date(2030, 3, 1))
    assert (amount, months) == (Decimal("21666.67"), 1)


@pytest.mark.parametrize(
    ("asset", "ledger", "why"),
    [
        ({"bought_ref": "line"}, None, "purchase"),
        ({"state": AssetState.IN_SERVICE}, None, "not yet in use"),
        ({}, SimpleNamespace(status="active"), "already"),
    ],
)
def test_never_twice(monkeypatch, asset, ledger, why):
    tenant_id = uuid4()
    held = SimpleNamespace(
        **{"state": AssetState.REGISTERED, "bought_ref": None, **asset}
    )
    books_held = [] if ledger is None else [ledger]
    if ledger is not None:
        ledger.book_kind_id = None
    locked = SimpleNamespace(
        one=lambda model: held if model is Asset else None,
        all=lambda model: books_held if model is AssetBook else [],
    )
    monkeypatch.setattr(actions, "_session", lambda row: None)
    monkeypatch.setattr(actions, "_values", lambda *a: True)

    assert why in actions._may_open_running(locked, _opening(tenant_id))
