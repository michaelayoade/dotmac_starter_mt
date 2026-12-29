"""Waiting and double bookings, approval, month close, year end, cash, reports."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from dotmac_accounting import models, reports
from dotmac_accounting import service as accounting
from dotmac_accounting.contracts import (
    CloseCheck,
    CreateFiscalPeriod,
    InvalidPeriod,
    InvalidTransition,
    JournalKind,
    JournalStatus,
    PeriodCloseEvidence,
)
from dotmac_kernel.settings_models import DomainSetting, DomainSettingHistory
from sqlalchemy import select, update

from tests.unit.test_accounting_service import (  # noqa: F401
    NOW,
    _chart_and_period,
    _journal_command,
    db,
)

DAY = date(2026, 8, 19)
MONTH = {"since": date(2026, 8, 1), "until": date(2026, 8, 31)}


def _settings(db) -> None:
    for model in (DomainSetting, DomainSettingHistory):
        model.__table__.create(db.connection())


def _draft(db, scope, cash, capital):
    return accounting.create_journal(
        db,
        scope=scope,
        command=_journal_command(cash.id, capital.id),
        idempotency_key="create",
        idempotency_expires_at=None,
        recorded_at=NOW,
    )


def _post(db, scope, journal):
    accounting.post_journal(
        db,
        scope=scope,
        journal_id=journal.id,
        approval_reference="approval",
        posted_by="user:p",
        idempotency_key="post",
        idempotency_expires_at=None,
        posted_at=NOW,
    )


def test_approved_is_not_booked_and_keeps_the_month_open(db) -> None:
    _settings(db)
    scope, cash, capital, period = _chart_and_period(db)
    journal = _draft(db, scope, cash, capital)
    accounting.send_in_journal(db, scope=scope, journal_id=journal.id, at=NOW)
    accounting.approve_journal(
        db, scope=scope, journal_id=journal.id, approved_by="user:a", at=NOW
    )
    (waiting,) = reports.unbooked(db, scope, until=DAY)
    assert (waiting.state, waiting.amount) == ("APPROVED", Decimal("1000"))
    assert reports.account_totals(db, scope, until=DAY) == ()
    with pytest.raises(InvalidPeriod, match="not booked"):
        accounting.soft_close_period(
            db,
            scope=scope,
            period_id=period.id,
            evidence=PeriodCloseEvidence(
                (CloseCheck("unposted", True, "evidence", "d" * 64),)
            ),
            actor_ref="user:c",
            approval_reference="approval:close",
            occurred_at=NOW,
        )
    _post(db, scope, journal)
    assert journal.status == JournalStatus.POSTED
    assert reports.unbooked(db, scope, until=DAY) == ()


def test_a_month_closed_with_open_items_records_who_and_what(db) -> None:
    _settings(db)
    scope, cash, capital, period = _chart_and_period(db)
    journal = _draft(db, scope, cash, capital)
    db.add(
        DomainSetting(
            tenant_id=scope.tenant_id,
            scope_kind="tenant",
            domain="accounting.posting",
            key="close_with_open_items",
            value_type="boolean",
            value_text="true",
        )
    )
    db.flush()
    accounting.soft_close_period(
        db,
        scope=scope,
        period_id=period.id,
        evidence=PeriodCloseEvidence(
            (CloseCheck("unposted", True, "evidence", "d" * 64),)
        ),
        actor_ref="user:c",
        approval_reference="approval:close",
        occurred_at=NOW,
    )
    event = db.scalar(
        select(models.PeriodEvent).where(models.PeriodEvent.event_kind == "soft_close")
    )
    assert event.actor_ref == "user:c"
    assert [item["what"] for item in event.evidence["left_open"]] == [journal.number]


def test_a_sent_in_journal_is_not_posted_before_approval(db) -> None:
    _settings(db)
    scope, cash, capital, _ = _chart_and_period(db)
    journal = _draft(db, scope, cash, capital)
    accounting.send_in_journal(db, scope=scope, journal_id=journal.id, at=NOW)
    with pytest.raises(InvalidTransition):
        _post(db, scope, journal)


def test_f105_cash_is_the_accounts_marked_cash(db) -> None:
    _settings(db)
    scope, cash, capital, _ = _chart_and_period(db)
    _post(db, scope, _draft(db, scope, cash, capital))
    assert reports.cash_report(db, scope, **MONTH) == ()
    accounting.mark_cash_account(db, scope=scope, account_id=cash.id, is_cash=True)
    (found,) = reports.cash_report(db, scope, **MONTH)
    assert (found.code, found.opening, found.closing) == ("1000", 0, 1000)


def test_f106_a_closing_entry_leaves_the_year_in_the_income_statement(db) -> None:
    _settings(db)
    scope, cash, capital, _ = _chart_and_period(db)
    journal = _draft(db, scope, cash, capital)
    journal.kind = JournalKind.CLOSING
    db.flush()
    _post(db, scope, journal)
    # read the closing entry's lines as if they stood on an income account
    db.execute(
        update(models.AccountCategory)
        .where(models.AccountCategory.code == "EQUITY")
        .values(account_class="REVENUE")
        .execution_options(synchronize_session="fetch")
    )
    assert reports.income_statement(db, scope, **MONTH).revenue == 0
    sheet = reports.balance_sheet(db, scope, as_of=DAY)
    assert sheet.result_not_closed == 1000
    assert sheet.difference == 0


def test_f36_a_posted_line_that_differs_is_shown(db) -> None:
    _settings(db)
    scope, cash, capital, _ = _chart_and_period(db)
    journal = _draft(db, scope, cash, capital)
    _post(db, scope, journal)
    assert reports.ledger_differences(db, scope) == ()
    # sqlite has none of the database guards: stand in for a damaged copy
    db.execute(
        update(models.PostedLedgerLine)
        .where(models.PostedLedgerLine.account_id == cash.id)
        .values(account_id=capital.id)
    )
    assert reports.ledger_differences(db, scope) == (
        reports.Difference(journal.number, "posted line differs"),
    )


def test_a_month_opens_by_itself_and_a_closed_one_stays_closed(db) -> None:
    _settings(db)
    scope, _, _, period = _chart_and_period(db)
    september = accounting.create_fiscal_period(
        db,
        scope=scope,
        command=CreateFiscalPeriod(
            period.fiscal_year_id, 9, "Sep 2026", date(2026, 9, 1), date(2026, 9, 30)
        ),
    )
    assert accounting.due_months(db, scope, on=DAY) == []
    assert accounting.due_months(db, scope, on=date(2026, 9, 1)) == [september.id]
    accounting.open_period(
        db,
        scope=scope,
        period_id=september.id,
        actor_ref="system:months",
        occurred_at=NOW,
    )
    assert accounting.due_months(db, scope, on=date(2026, 9, 1)) == []


def test_one_person_closes_a_month_without_an_approval_reference(db) -> None:
    _settings(db)
    scope, _, _, period = _chart_and_period(db)
    checks = PeriodCloseEvidence((CloseCheck("unposted", True, "evidence", "d" * 64),))
    accounting.soft_close_period(
        db,
        scope=scope,
        period_id=period.id,
        evidence=checks,
        actor_ref="user:c",
        occurred_at=NOW,
    )
    event = db.scalar(
        select(models.PeriodEvent).where(models.PeriodEvent.event_kind == "soft_close")
    )
    assert (event.actor_ref, event.approval_reference) == ("user:c", None)


def test_a_company_may_ask_for_an_approval_reference(db) -> None:
    _settings(db)
    scope, _, _, period = _chart_and_period(db)
    db.add(
        DomainSetting(
            tenant_id=scope.tenant_id,
            scope_kind="tenant",
            domain="accounting.posting",
            key="month_close_needs_approval",
            value_type="boolean",
            value_text="true",
        )
    )
    db.flush()
    with pytest.raises(InvalidPeriod, match="approval reference"):
        accounting.soft_close_period(
            db,
            scope=scope,
            period_id=period.id,
            evidence=PeriodCloseEvidence(
                (CloseCheck("unposted", True, "evidence", "d" * 64),)
            ),
            actor_ref="user:c",
            occurred_at=NOW,
        )
