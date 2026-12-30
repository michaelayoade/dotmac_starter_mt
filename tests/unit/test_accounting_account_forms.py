"""Accounts, categories and years made on the ledger's pages."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from types import SimpleNamespace

import pytest
from dotmac_accounting import forms, models
from dotmac_accounting.models import Account, FiscalPeriod
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy import select

from tests.unit.test_accounting_draft_void import NOW, TENANT, _draft, _setup
from tests.unit.test_accounting_maintenance import _post
from tests.unit.test_accounting_maintenance import db as _db


@pytest.fixture
def db() -> Iterator:
    yield from _db.__wrapped__()


def _ctx(db):
    return SimpleNamespace(db=db, tenant_id=TENANT, now=NOW)


def test_code_and_kind_change_until_something_is_booked(db) -> None:
    scope, cash, capital = _setup(db)
    forms.change_account(_ctx(db), cash.id, {"code": "1001"})
    assert db.get(Account, cash.id).code == "1001"
    _post(db, scope, _draft(db, scope, cash, capital, "JNL-1"))
    for values in ({"code": "1002"}, {"kind": "CONTROL"}, {"currency_code": "EUR"}):
        with pytest.raises(ConflictError, match="has bookings"):
            forms.change_account(_ctx(db), cash.id, values)
    forms.change_account(_ctx(db), cash.id, {"name": "Cash in hand"})
    assert db.get(Account, cash.id).name == "Cash in hand"


def test_a_year_is_made_with_its_months(db) -> None:
    _setup(db)
    year = forms.create_year(
        _ctx(db),
        None,
        {
            "code": "fy27",
            "name": "FY 2027",
            "start_date": date(2027, 1, 15),
            "end_date": date(2027, 12, 31),
        },
    )
    months = db.scalars(
        select(FiscalPeriod)
        .where(FiscalPeriod.fiscal_year_id == year)
        .order_by(FiscalPeriod.period_number)
    ).all()
    assert [m.period_number for m in months] == list(range(1, 13))
    assert months[0].start_date == date(2027, 1, 15)
    assert {m.status for m in months} == {models.PeriodStatus.FUTURE}
