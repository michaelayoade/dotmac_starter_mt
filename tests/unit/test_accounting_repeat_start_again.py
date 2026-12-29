"""A stopped repeating entry started again makes no day twice. Made-up data."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_accounting import repeats
from dotmac_accounting.contracts import (
    CreateFiscalPeriod,
    CreateJournal,
    JournalKind,
    JournalLineInput,
    PeriodStatus,
    SourceIdentity,
)
from dotmac_accounting.models import JournalRepeat
from dotmac_accounting.service import (
    create_fiscal_period,
    create_journal,
    open_period,
)
from dotmac_kernel.exceptions import ConflictError
from sqlalchemy import select

from tests.unit.test_accounting_service import (
    NOW,
    TENANT,
    _chart_and_period,
    db,  # noqa: F401
)


def _month(db, scope, year_id, number, name, last):  # noqa: F811
    month = create_fiscal_period(
        db,
        scope=scope,
        command=CreateFiscalPeriod(
            year_id, number, name, date(2026, number, 1), date(2026, number, last)
        ),
    )
    open_period(
        db,
        scope=scope,
        period_id=month.id,
        actor_ref="user:controller",
        occurred_at=NOW,
    )
    return month


def _rent(db):  # noqa: F811
    """A July entry, with July and August open."""
    scope, cash, capital, august = _chart_and_period(db)
    _month(db, scope, august.fiscal_year_id, 7, "July", 31)
    journal = create_journal(
        db,
        scope=scope,
        command=CreateJournal(
            number="JNL-AGAIN",
            kind=JournalKind.STANDARD,
            entry_date=date(2026, 7, 19),
            posting_date=date(2026, 7, 19),
            currency_code="NGN",
            exchange_rate=Decimal("1"),
            description="Made-up rent",
            source=SourceIdentity("accounting", "journal", "again", "1", "a" * 64),
            lines=(
                JournalLineInput(cash.id, debit=Decimal("5")),
                JournalLineInput(capital.id, credit=Decimal("5")),
            ),
        ),
        idempotency_key="again",
        idempotency_expires_at=None,
        recorded_at=NOW,
    )
    return scope, august, journal


def test_start_again_does_not_make_a_day_twice(db, monkeypatch) -> None:  # noqa: F811
    # the company's day is read from settings these tables do not have
    monkeypatch.setattr(repeats, "company_day", lambda db, tenant, at: at.date())
    _scope, _august, journal = _rent(db)
    now = datetime(2026, 8, 19, tzinfo=UTC)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id="user:a", now=now)
    repeats.repeat(ctx, str(journal.id), {"every": "month"})
    held = db.scalars(select(JournalRepeat)).one()
    with pytest.raises(ConflictError):
        repeats.resume(ctx, str(held.id), {})
    assert repeats.make_due(db, TENANT, now=now) == 1

    repeats.stop(ctx, str(held.id), {})
    repeats.resume(ctx, str(held.id), {})
    assert (held.stopped, held.next_on) == (False, date(2026, 9, 19))


def test_a_closed_month_waits_by_name_and_holds_nothing_back(
    db,  # noqa: F811
    monkeypatch,
) -> None:
    monkeypatch.setattr(repeats, "company_day", lambda db, tenant, at: at.date())
    told: list = []
    monkeypatch.setattr(
        repeats.notices,
        "tell_waiting",
        lambda db, held, day, why, now: told.append(day),
    )
    scope, august, journal = _rent(db)
    _month(db, scope, august.fiscal_year_id, 9, "September", 30)
    now = datetime(2026, 9, 20, tzinfo=UTC)
    ctx = SimpleNamespace(db=db, tenant_id=TENANT, actor_id="user:a", now=now)
    repeats.repeat(ctx, str(journal.id), {"every": "month"})
    held = db.scalars(select(JournalRepeat)).one()
    august.status = PeriodStatus.SOFT_CLOSED
    db.flush()

    # August waits, September is made
    assert repeats.make_due(db, TENANT, now=now) == 1
    assert told == [date(2026, 8, 19)]
    assert held.next_on == date(2026, 8, 19)
    listed = repeats.missed_section(ctx, str(held.id), limit=10, offset=0)
    assert [x.id for x in listed] == ["2026-08-19"]

    # opened again: August is made, once, and September not a second time
    august.status = PeriodStatus.OPEN
    db.flush()
    assert repeats.make_due(db, TENANT, now=now) == 1
    assert repeats.make_due(db, TENANT, now=now) == 0
    assert (held.next_on, held.made) == (date(2026, 10, 19), 2)
