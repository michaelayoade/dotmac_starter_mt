"""When a repeating entry comes again, and who may set it."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import repeats, service
from dotmac_accounting.contracts import PeriodStatus
from dotmac_accounting.manifest import module
from dotmac_accounting.models import JournalEntry, JournalLine, JournalRepeat
from dotmac_accounting.posting_jobs import POSTING_JOBS
from dotmac_accounting.repeats import occurrence
from dotmac_kernel.rates import DayRate
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select
from sqlalchemy.orm import Session

from tests.unit.test_accounting_draft_void import TENANT
from tests.unit.test_accounting_hand_journals import _head, _line
from tests.unit.test_accounting_maintenance import db as _db


@pytest.fixture
def db() -> Iterator[Session]:
    yield from _db.__wrapped__()


def test_the_day_of_the_month_is_kept_where_the_month_has_it() -> None:
    first = date(2026, 1, 31)
    assert occurrence(first, "month", 1) == date(2026, 2, 28)
    assert occurrence(first, "month", 2) == date(2026, 3, 31)


def test_quarters_and_years() -> None:
    assert occurrence(date(2026, 11, 15), "quarter", 1) == date(2027, 2, 15)
    assert occurrence(date(2024, 2, 29), "year", 1) == date(2025, 2, 28)


def test_a_line_that_would_be_nought_waits_and_says_so(monkeypatch) -> None:
    source = SimpleNamespace(id=uuid4(), currency_code="NGN")
    least = [Decimal("5")]
    db = SimpleNamespace(get=lambda *_: source, scalar=lambda _: least[0])
    held = SimpleNamespace(tenant_id=uuid4(), journal_id=source.id)
    day = date(2026, 12, 1)
    for owner, name, answer in (
        (repeats, "_takes_entries", None),
        (repeats, "before_the_books", ""),
        (service, "_period_for_date", SimpleNamespace(status=PeriodStatus.OPEN)),
        (repeats, "_functional_currency", "USD"),
        (repeats, "day_rate", DayRate(Decimal("0.0006"), day, "")),
    ):
        said = stand_in(getattr(owner, name), lambda *a, _said=answer, **k: _said)
        monkeypatch.setattr(owner, name, said)

    assert "a line is nought" in repeats.why_waits(db, held, day)  # 0.003 dollars
    least[0] = Decimal("50")
    assert repeats.why_waits(db, held, day) == ""
    # D-2535: a day the opening balances hold is never made
    began = stand_in(repeats.before_the_books, lambda *a: "The books begin later.")
    monkeypatch.setattr(repeats, "before_the_books", began)
    assert repeats.why_waits(db, held, day).startswith("The books begin later. Stop")


def test_a_repeated_draft_is_in_kobo_at_the_rate_of_its_own_day(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """USD 0.33 made at 1400 is 462.00; repeated on the 25th at 1500.555 it is 495.18
    on each side, not 495.18315, and the one it repeats stays (D-2493)."""
    _scope, cash, capital, source = _head(db, monkeypatch)
    source.currency_code, source.exchange_rate = "USD", Decimal("1400")
    _line(db, source, cash, debit="0.33")
    _line(db, source, capital, credit="0.33")
    day = date(2026, 8, 25)
    db.add(
        JournalRepeat(
            id=uuid4(),
            tenant_id=TENANT,
            journal_id=source.id,
            title="Bank charge",
            every="month",
            first_on=day,
            next_on=day,
            made=0,
            stopped=False,
            created_at=datetime(2026, 8, 19, tzinfo=UTC),
        )
    )
    db.flush()
    for name, answer in (
        ("_takes_entries", None),
        ("_functional_currency", "NGN"),
        ("company_day", day),
        ("day_rate", DayRate(Decimal("1500.555"), day, "")),
    ):
        said = stand_in(getattr(repeats, name), lambda *a, _said=answer, **k: _said)
        monkeypatch.setattr(repeats, name, said)

    assert repeats.make_due(db, TENANT, now=datetime(2026, 8, 25, 6, tzinfo=UTC)) == 1

    made = db.scalars(select(JournalEntry).where(JournalEntry.id != source.id)).one()
    assert (made.posting_date, made.exchange_rate) == (day, Decimal("1500.555"))
    assert (made.total_debit, made.total_credit) == (Decimal("0.33"), Decimal("0.33"))
    lines = db.scalars(
        select(JournalLine)
        .where(JournalLine.journal_id == made.id)
        .order_by(JournalLine.line_number)
    ).all()
    kobo, nought = Decimal("495.18"), Decimal(0)
    assert [(one.debit_functional, one.credit_functional) for one in lines] == [
        (kobo, nought),
        (nought, kobo),
    ]
    assert made.total_debit_functional == made.total_credit_functional == kobo
    assert source.total_debit_functional == Decimal("462.00")


def test_repeating_has_a_right_of_its_own_and_a_job() -> None:
    codes = {p.code for p in module.permissions}
    assert "accounting.journal_repeat.change" in codes
    assert "accounting.repeat_journals" in {job.code for job in POSTING_JOBS}
