"""A budget line is taken out; after an approval only the next one changes
what counts, and the old version stays."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_accounting import budgets
from dotmac_accounting.models import (
    Budget,
    BudgetApproval,
    BudgetFigure,
    FiscalYear,
)
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy import select

from tests.unit.test_accounting_budgets import _budget
from tests.unit.test_accounting_service import TENANT, db  # noqa: F401


@pytest.fixture(autouse=True)
def _company_day(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(budgets, "company_day", lambda db, tenant, now: now.date())


def _ctx(db):
    return SimpleNamespace(
        db=db,
        tenant_id=TENANT,
        actor_id="user:a",
        now=datetime(2026, 8, 2, tzinfo=UTC),
    )


def _counts(db, year, on=None):
    model, where = budgets.counting(db, TENANT, year.id, on or year.end_date)
    return [row.amount for row in db.scalars(select(model).where(*where))]


def test_a_draft_line_is_taken_out_and_put_back(db) -> None:
    _budget(db)
    year, line = db.scalar(select(FiscalYear)), db.scalar(select(Budget))
    budgets.remove_budget(_ctx(db), line.id, {})
    assert _counts(db, year) == []
    budgets.put_budget_back(_ctx(db), line.id, {})
    assert _counts(db, year) == [Decimal(100)]


def test_an_approved_budget_changes_only_by_the_next_version(db) -> None:
    _budget(db)
    year, line = db.scalar(select(FiscalYear)), db.scalar(select(Budget))
    budgets.approve_budget(_ctx(db), year.id, {})
    with pytest.raises(ConflictError):  # nothing changed
        budgets.approve_budget(_ctx(db), year.id, {})

    budgets.remove_budget(_ctx(db), line.id, {})
    assert _counts(db, year) == [Decimal(100)]

    budgets.approve_budget(_ctx(db), year.id, {})
    assert _counts(db, year) == []
    versions = db.scalars(
        select(BudgetApproval.version).order_by(BudgetApproval.version)
    ).all()
    assert list(versions) == [1, 2]
    # the first version is still there to read
    assert [x.amount for x in db.scalars(select(BudgetFigure))] == [Decimal(100)]


def test_a_later_version_leaves_the_earlier_months_alone(db) -> None:
    _budget(db)
    year, line = db.scalar(select(FiscalYear)), db.scalar(select(Budget))
    budgets.approve_budget(_ctx(db), year.id, {})
    line.amount = Decimal(300)
    budgets.approve_budget(_ctx(db), year.id, {})  # counts from 2 August

    assert _counts(db, year, date(2026, 7, 31)) == [Decimal(100)]
    assert _counts(db, year, date(2026, 8, 31)) == [Decimal(300)]
    said = budgets.version_said(db, TENANT, year.id, date(2026, 8, 31))
    assert said == "2, from 2026-08-02"


def test_a_day_set_back_changes_earlier_months_and_is_said(db) -> None:
    _budget(db)
    year = db.scalar(select(FiscalYear))
    budgets.approve_budget(_ctx(db), year.id, {})
    db.scalar(select(Budget)).amount = Decimal(300)
    budgets.approve_budget(_ctx(db), year.id, {"counts_from": "2026-03-01"})

    assert _counts(db, year, date(2026, 2, 28)) == [Decimal(100)]
    assert _counts(db, year, date(2026, 3, 31)) == [Decimal(300)]
    said = budgets.version_said(db, TENANT, year.id, date(2026, 3, 31))
    assert said == "2, from 2026-03-01, set back"


def test_the_first_version_counts_from_the_years_first_day(db) -> None:
    _budget(db)
    year = db.scalar(select(FiscalYear))
    with pytest.raises(ConflictError):
        budgets.approve_budget(_ctx(db), year.id, {"counts_from": "2026-03-01"})


def test_b4_a_version_meant_for_later_is_not_replaced_unsaid(db) -> None:
    _budget(db)
    year, line = db.scalar(select(FiscalYear)), db.scalar(select(Budget))
    budgets.approve_budget(_ctx(db), year.id, {})
    line.amount = Decimal(300)
    budgets.approve_budget(_ctx(db), year.id, {"counts_from": "2026-12-01"})
    line.amount = Decimal(400)

    with pytest.raises(ConflictError, match="Version 2 counts from 2026-12-01"):
        budgets.approve_budget(_ctx(db), year.id, {})

    budgets.approve_budget(_ctx(db), year.id, {"counts_from": "2026-08-02"})
    assert _counts(db, year, date(2026, 12, 31)) == [Decimal(400)]
