"""The cash book is the ledger of the accounts that count as cash."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from dotmac_accounting.ready_reports import READY
from dotmac_accounting.report_pages import _cash_book
from dotmac_accounting.service import mark_cash_account
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer

from tests.unit.test_accounting_draft_void import _draft, _setup
from tests.unit.test_accounting_maintenance import _post
from tests.unit.test_accounting_maintenance import db as _db

_ASK = DatasetQuery(Viewer(uuid.UUID(int=0), lambda _: True, STAFF), (), {}, None, 50)


@pytest.fixture
def db() -> Iterator:
    yield from _db.__wrapped__()


def test_only_cash_accounts_are_in_the_cash_book(db) -> None:
    scope, cash, capital = _setup(db)
    _post(db, scope, _draft(db, scope, cash, capital, "JNL-1"))
    assert list(_cash_book(db, scope, _ASK)) == []
    mark_cash_account(db, scope=scope, account_id=cash.id, is_cash=True)
    rows = list(_cash_book(db, scope, _ASK))
    assert {row["code"] for row in rows} == {cash.code}


def test_the_ready_statements_include_the_cash_book() -> None:
    assert "accounting.cash_book" in {item.entry.code for item in READY}
