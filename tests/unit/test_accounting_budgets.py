"""A request over budget warns, or is refused where the company says so."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from dotmac_accounting import budgets
from dotmac_accounting.models import Budget, FiscalYear
from dotmac_kernel.budgets import Asked, OverBudget, check_budget
from sqlalchemy import select

from tests.unit.test_accounting_service import (  # noqa: F401
    TENANT,
    _chart_and_period,
    db,
)


def _budget(db):
    _, cash, _, _ = _chart_and_period(db)
    year = db.scalar(select(FiscalYear))
    db.add(
        Budget(
            tenant_id=TENANT,
            fiscal_year_id=year.id,
            account_id=cash.id,
            amount=Decimal(100),
        )
    )
    db.flush()
    return cash


def _asked(account_id, amount):
    return [Asked(date(2026, 8, 2), Decimal(amount), account_id)]


@pytest.mark.parametrize("mode", ["warn", "refuse"])
def test_over_budget_warns_or_is_refused(db, monkeypatch, mode) -> None:
    account = _budget(db)
    monkeypatch.setattr(budgets, "resolve_strict", lambda *a, **k: mode)
    assert check_budget(db, TENANT, _asked(account.id, 100)) == ""
    # two lines of one request are added up
    over = _asked(account.id, 60) * 2
    if mode == "refuse":
        with pytest.raises(OverBudget):
            check_budget(db, TENANT, over)
    else:
        assert "20.00" in check_budget(db, TENANT, over)


def test_what_no_budget_covers_passes(db) -> None:
    _, _, capital, _ = _chart_and_period(db)
    assert check_budget(db, TENANT, _asked(capital.id, 10**9)) == ""
