"""A bank account takes only a ledger account that counts as cash."""

from __future__ import annotations

import uuid

import pytest
from dotmac_banking import cash_accounts


class _Books:
    def cash_accounts(self, db, *, tenant_id, refs):
        return {ref for ref in refs if ref == "cash"}


@pytest.fixture
def books(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cash_accounts, "has_books", lambda: True)
    monkeypatch.setattr(cash_accounts, "bound_ledger", _Books)


def test_only_a_cash_account_is_taken(books: None) -> None:
    tenant = uuid.uuid4()
    assert not cash_accounts.is_refused(None, tenant, "cash")
    assert cash_accounts.is_refused(None, tenant, "sales")


def test_without_accounting_nothing_is_asked(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cash_accounts, "has_books", lambda: False)
    assert not cash_accounts.is_refused(None, uuid.uuid4(), "sales")
