"""A journal made by hand: it balances, and leaves the modules' accounts alone."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import module_accounts, service
from dotmac_accounting.contracts import InvalidJournal, JournalStatus
from dotmac_accounting.hand_journals import create_hand_journal, create_hand_line
from dotmac_accounting.models import JournalEntry, JournalLine
from dotmac_accounting.posting_settings import HAND_ON_MODULE_ACCOUNTS
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.stand_ins import stand_in
from sqlalchemy import select

from tests.unit.test_accounting_draft_void import NOW, TENANT, _setup
from tests.unit.test_accounting_maintenance import db as _db


@pytest.fixture
def db() -> Iterator:
    yield from _db.__wrapped__()


def _ctx(db):
    return SimpleNamespace(db=db, tenant_id=TENANT, now=NOW, actor_id=str(uuid4()))


def _head(db, monkeypatch, reference=None):
    scope, cash, capital = _setup(db)
    monkeypatch.setattr(
        "dotmac_accounting.hand_journals._functional_currency", lambda *_: "NGN"
    )
    # the numbering module stands in: the series answers
    monkeypatch.setattr(
        "dotmac_accounting.hand_journals.give_one", lambda *_: "JV-000001"
    )
    made = create_hand_journal(
        _ctx(db),
        uuid4(),
        {
            "old_number": "H-1",
            "description": "Capital paid in",
            "reference": reference,
            "posting_date": date(2026, 8, 19),
        },
    )
    return scope, cash, capital, db.get(JournalEntry, made)


def _line(db, journal, account, debit=0, credit=0):
    create_hand_line(
        _ctx(db),
        uuid4(),
        {
            "journal_id": journal.id,
            "account_id": account.id,
            "debit": Decimal(debit),
            "credit": Decimal(credit),
        },
    )


def test_a_draft_takes_lines_and_is_sent_in_only_when_it_balances(
    db, monkeypatch
) -> None:
    scope, cash, capital, journal = _head(db, monkeypatch)
    _line(db, journal, cash, debit=100)
    with pytest.raises(InvalidJournal, match="balance"):
        service.send_in_journal(db, scope=scope, journal_id=journal.id, at=NOW)
    _line(db, journal, capital, credit=100)
    assert journal.total_debit == journal.total_credit == Decimal(100)
    service.send_in_journal(db, scope=scope, journal_id=journal.id, at=NOW)
    assert journal.status == JournalStatus.SUBMITTED
    with pytest.raises(ConflictError, match="Only a draft"):
        _line(db, journal, cash, debit=1)


@pytest.mark.parametrize(("code", "given"), [("NGN", "10.005"), ("JPY", "10.5")])
def test_an_amount_is_never_rounded_on_the_way_in(db, monkeypatch, code, given) -> None:
    _scope, cash, _capital, journal = _head(db, monkeypatch)
    journal.currency_code = code
    with pytest.raises(ConflictError, match=f"not an exact {code} amount"):
        _line(db, journal, cash, debit=given)
    assert journal.total_debit == Decimal(0)


def test_each_amount_is_exact_in_its_own_currency(db, monkeypatch) -> None:
    """Three times USD 0.01 at 1500.555 is three times 15.01; 0.03 is 45.02. What
    rounding leaves is on the largest line of the smaller side."""
    _scope, cash, capital, journal = _head(db, monkeypatch)
    journal.currency_code, journal.exchange_rate = "USD", Decimal("1500.555")
    for account, sides in (
        (cash, {"debit": "0.01"}),
        (cash, {"debit": "0.01"}),
        (cash, {"debit": "0.01"}),
        (capital, {"credit": "0.03"}),
    ):
        _line(db, journal, account, **sides)
    lines = sorted(
        db.scalars(select(JournalLine).where(JournalLine.journal_id == journal.id)),
        key=lambda line: line.line_number,
    )

    home = [line.debit_functional + line.credit_functional for line in lines]
    assert home == [Decimal(n) for n in ("15.01", "15.01", "15.01", "45.03")]
    assert journal.total_debit_functional == journal.total_credit_functional
    assert journal.total_debit_functional == Decimal("45.03")


def test_a_line_that_is_nought_at_home_is_refused(db, monkeypatch) -> None:
    _scope, cash, _capital, journal = _head(db, monkeypatch)
    journal.currency_code, journal.exchange_rate = "JPY", Decimal("0.004")
    with pytest.raises(ConflictError, match="nought in NGN"):
        _line(db, journal, cash, debit="1")


def test_the_number_is_the_series_and_the_typed_one_is_the_old(db, monkeypatch):
    *_, journal = _head(db, monkeypatch)
    assert (journal.number, journal.old_number) == ("JV-000001", "H-1")


def test_an_account_a_module_keeps_takes_no_hand_entry(db, monkeypatch) -> None:
    _scope, cash, _capital, journal = _head(db, monkeypatch)
    monkeypatch.setattr(
        module_accounts,
        "module_accounts",
        stand_in(module_accounts.module_accounts, lambda *_: frozenset({cash.id})),
    )
    with pytest.raises(ConflictError, match="takes no entry by hand"):
        _line(db, journal, cash, debit=100)


def test_the_setting_allows_it_with_a_reason(db, monkeypatch) -> None:
    _scope, cash, _capital, journal = _head(db, monkeypatch)
    monkeypatch.setattr(
        module_accounts,
        "module_accounts",
        stand_in(module_accounts.module_accounts, lambda *_: frozenset({cash.id})),
    )
    monkeypatch.setattr(
        module_accounts,
        "resolve_strict",
        lambda _db, spec, **_: spec is HAND_ON_MODULE_ACCOUNTS,
    )
    with pytest.raises(ConflictError, match="why this account"):
        _line(db, journal, cash, debit=100)
    journal.reference = "Correction after a bank error"
    _line(db, journal, cash, debit=100)
    assert journal.total_debit == Decimal(100)
