"""Suggestions say why and book nothing; statement files must add up."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

from dotmac_banking import matching, statement_import
from dotmac_banking.manifest import module
from dotmac_imports.kinds import ImportRecord

TENANT = uuid4()


def _candidate(amount, *, fits=False, line=100):
    return matching.Candidate(
        uuid4(), date(2026, 8, 1), Decimal(amount), fits, amount == line, 0
    )


def test_one_click_takes_only_a_single_clear_answer() -> None:
    line = SimpleNamespace(amount=Decimal(100))
    exact = _candidate(100, fits=True)
    assert matching.clear_suggestion(line, [exact, _candidate(100)]) == [exact]
    parts = [_candidate(60, fits=True), _candidate(40, fits=True)]
    assert matching.clear_suggestion(line, parts) == parts
    assert matching.clear_suggestion(line, [_candidate(100), _candidate(100)]) == []
    twice = [_candidate(100, fits=True), _candidate(100, fits=True)]
    assert matching.clear_suggestion(line, twice) == []


def test_matching_by_itself_is_off() -> None:
    assert matching.EXACT_MATCHING.default is False
    (job,) = (j for j in module.jobs if j.code == "banking.exact_matching")
    assert job.permissions == ("banking.statement.match",)


def _record(*rows):
    dated = tuple({"date": "2026-08-01", **row} for row in rows)
    return ImportRecord(dated, tuple(range(2, 2 + len(rows))))


def _context(opening="10", closing="100", code="NGN"):
    """An account of ours in ``code``."""
    account = SimpleNamespace(tenant_id=TENANT, currency_code=code, holds="our_money")
    return SimpleNamespace(
        db=SimpleNamespace(
            get=lambda _model, _id: account,
            scalar=lambda _q: None,
            scalars=lambda _q: SimpleNamespace(all=list),
        ),
        tenant_id=TENANT,
        choices={
            "account": str(uuid4()),
            "opening_balance": opening,
            "closing_balance": closing,
        },
    )


def test_a_file_that_does_not_add_up_is_refused_with_the_difference() -> None:
    found = statement_import._check(
        _context(), _record({"money_in": "100"}, {"amount": "-5"})
    )
    assert [i.code for i in found] == ["balances"]
    assert "5" in found[0].message


def test_a_row_says_one_amount() -> None:
    found = statement_import._check(
        _context(), _record({"money_in": "5", "money_out": "5"})
    )
    assert [(i.code, i.row) for i in found] == [("one_amount", 2)]


def test_a_statement_is_never_rounded() -> None:
    """D-2482: each half kobo went one way or the other, and the balances still
    agreed."""
    rows = _record({"money_in": "50.005"}, {"money_in": "49.995"}, {"amount": "1"})
    found = statement_import._check(_context("0", "101"), rows)
    assert [(i.code, i.row) for i in found] == [("amount", 2), ("amount", 3)]
    # a currency of three decimals takes them
    assert statement_import._check(_context("0", "101", "KWD"), rows) == []


def test_a_typed_balance_is_never_rounded() -> None:
    found = statement_import._check(
        _context("0.005", "5.005"), _record({"money_in": "5"})
    )
    assert [i.message.partition(":")[0] for i in found] == [
        "Opening balance",
        "Closing balance",
    ]
