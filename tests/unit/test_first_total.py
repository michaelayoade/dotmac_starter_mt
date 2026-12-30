"""What the money checks say before the first daily total of another application,
and Tax added later. Written new, not run."""

# ruff: noqa: F811 - the imported fixtures are the arguments
from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_accounting import first_total, roles, total_vat, totals_flow
from dotmac_accounting.posting_settings import (
    AT_ISSUE,
    ON_SETTLEMENT,
    OUTPUT_TAX_TIMING,
    timing_rows_to_value,
)
from dotmac_kernel.contributions import NothingInstalled
from dotmac_kernel.money_checks import money_checks

from tests.unit.test_accounting_total_register import _FIGURE, _Register

_NOW = datetime(2026, 3, 13, tzinfo=UTC)


def _receipt(number: int, vat: str, *, back: bool = False, currency: str = "NGN"):
    figure = [*_FIGURE[:6], back]
    return SimpleNamespace(
        total_id=f"t-{number}",
        sender="s",
        currency=currency,
        number=number,
        day=date(2026, 3, number),
        received_at=datetime(2026, 3, number, 22, tzinfo=UTC),
        tax_words={},
        figures=[[*figure, "100", vat, "0"]],
        message=None,
        held="",
        counts=None,
        vat_placed=False,
        vat_note="",
    )


@pytest.fixture
def books(monkeypatch):
    """One connection carries totals; no account is set, nothing is booked."""
    held = SimpleNamespace(
        rules={}, timing=AT_ISSUE, booked=None, receipts=[], on=True, register=None
    )

    def said(db, spec, **_):
        if spec is OUTPUT_TAX_TIMING:
            return timing_rows_to_value([(date(2000, 1, 1), held.timing)])
        return held.rules

    def partner(point):
        if held.register is None:
            raise NothingInstalled(point)
        return held.register

    monkeypatch.setattr(roles, "resolve_strict", said)
    monkeypatch.setattr(roles, "role_account", lambda owner, role: None)
    monkeypatch.setattr(total_vat, "partner", partner)
    monkeypatch.setattr(total_vat, "words", lambda *a: {})
    monkeypatch.setattr(
        total_vat, "RUNNING", [lambda *a: [("c", None)] if held.on else []]
    )
    held.db = SimpleNamespace(
        scalar=lambda query: held.booked,
        scalars=lambda query: [one for one in held.receipts if not one.vat_placed],
        flush=lambda: None,
    )
    held.says = lambda: first_total._first_total(held.db, uuid4())
    return held


def _records(books) -> list[str]:
    return [row.record for row in books.says()]


def test_each_role_without_an_account_is_listed_until_the_first_total(books) -> None:
    said = _records(books)
    assert "no account is set for billing: receivable" in said
    # one that a key chooses too
    assert "no account is set for billing: revenue" in said
    cash = next(one for one in said if "billing: cash" in one)
    assert "bank account" in cash
    books.rules = {
        "receivable": "a",
        "revenue": {"revenue_class": {"services": "b"}},
        "cash": {"destination": {}},  # named, and nothing in it
    }
    left = _records(books)
    assert not [one for one in left if one.endswith((": receivable", ": revenue"))]
    assert cash in left
    books.booked = "an entry"
    assert _records(books) == []
    books.booked, books.on = None, False  # no connection carries totals
    assert _records(books) == []


def test_vat_that_waits_for_payment_is_asked_only_where_it_does(books) -> None:
    waits = "no account is set for billing: output tax unsettled"
    due = "no account is set for billing: output tax settled"
    said = _records(books)
    assert due in said and waits not in said
    books.timing = ON_SETTLEMENT
    assert {waits, due} <= set(_records(books))


def test_a_role_another_module_answers_for_is_asked_there(books, monkeypatch) -> None:
    held: list = [None]
    monkeypatch.setattr(
        roles,
        "role_account",
        lambda owner, role: (lambda db, t: held[0]) if role == "asset_sale" else None,
    )
    sale = "no account is set for billing: asset sale"
    assert sale in _records(books)
    held[0] = uuid4()
    assert sale not in _records(books)


def test_tax_missing_is_said_while_totals_carry_vat(books) -> None:
    """After the first total too, each currency by itself, a taking back off."""
    books.booked = "an entry"
    books.receipts = [
        _receipt(1, "75"),
        _receipt(2, "15", back=True),
        _receipt(3, "7", currency="USD"),
    ]
    said = books.says()
    naira, dollars = said
    assert "2 NGN daily total(s) carry VAT and Tax is not installed" in naira.record
    assert naira.since == datetime(2026, 3, 1, 22, tzinfo=UTC)
    assert naira.amount == Decimal(60)
    assert dollars.amount == Decimal(7)
    books.register = _Register()
    assert books.says() == ()


def test_tax_added_later_loses_and_doubles_nothing(books) -> None:
    receipts = books.receipts = [_receipt(1, "75"), _receipt(2, "15", back=True)]

    def job() -> None:
        # the job of every fifteen minutes
        for row in books.db.scalars(None):
            total_vat.place(books.db, uuid4(), row, _NOW)

    job()
    job()
    assert not any(row.vat_placed for row in receipts)
    assert all("there is no tax register here" in row.vat_note for row in receipts)
    books.register = _Register()
    for _ in range(3):
        job()
    assert books.register.net() == 60
    assert sorted(books.register.held) == ["total:t-1", "total:t-2"]
    assert all(row.vat_placed and row.vat_note == "" for row in receipts)


def test_the_check_informs_and_stops_nothing() -> None:
    assert totals_flow.first_total.CHECK.informs
    assert first_total.CHECK.code in {check.code for check in money_checks()}
