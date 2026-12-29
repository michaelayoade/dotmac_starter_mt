"""The ledger's posted lines as data: who reads them, and what counts as income."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

import uuid
from decimal import Decimal

from dotmac_accounting import models, service
from dotmac_accounting.contracts import AccountClass, JournalKind
from dotmac_accounting.posted_lines import LEDGER_LIST, POSTED_LINES
from dotmac_kernel.datasets import STAFF, DatasetQuery, Viewer
from sqlalchemy import update

from tests.unit.test_accounting_ledger_reports import (  # noqa: F401
    _draft,
    _post,
    _settings,
    db,
)
from tests.unit.test_accounting_service import NOW, _chart_and_period


def test_the_lines_are_read_with_the_right_to_the_reports() -> None:
    assert POSTED_LINES.permission == "accounting.report.read"
    assert POSTED_LINES.export_permission == "accounting.report.export"
    assert LEDGER_LIST.spec.read == "accounting.report.read"


def _figure(db, scope, total: str) -> Decimal:
    asked = DatasetQuery(
        Viewer(uuid.uuid4(), lambda _: True, STAFF), ("id",), {}, None, 1
    )
    reader = POSTED_LINES.reader
    ((_, value),) = reader.figure(db, scope, asked, {}, total)
    return Decimal(str(value))


def test_a_closing_entry_is_neither_income_nor_cost(db) -> None:
    _settings(db)
    scope, cash, capital, _ = _chart_and_period(db)
    journal = _draft(db, scope, cash, capital)
    service.send_in_journal(db, scope=scope, journal_id=journal.id, at=NOW)
    service.approve_journal(
        db,
        scope=scope,
        journal_id=journal.id,
        approved_by="user:a",
        at=NOW,
    )
    _post(db, scope, journal)
    db.execute(
        update(models.AccountCategory)
        .where(models.AccountCategory.id == capital.category_id)
        .values(account_class=AccountClass.REVENUE)
    )
    assert _figure(db, scope, "income") == 1000
    db.execute(
        update(models.JournalEntry)
        .where(models.JournalEntry.id == journal.id)
        .values(kind=JournalKind.CLOSING)
    )
    assert _figure(db, scope, "income") == 0
