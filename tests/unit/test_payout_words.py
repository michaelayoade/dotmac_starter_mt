"""H1, H2: what a payout says while it is not in the books. Written, not run."""

from __future__ import annotations

from contextlib import nullcontext
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_money_flows import payouts


@pytest.fixture
def noted(monkeypatch) -> list[str]:
    said: list[str] = []
    monkeypatch.setattr(
        payouts,
        "note_not_booked",
        lambda db, *, scope, payout_id, why: said.append(why),
    )
    return said


def _ctx() -> SimpleNamespace:
    return SimpleNamespace(db=None, tenant_id=uuid4())


@pytest.mark.parametrize(
    ("books", "entry", "written"),
    [(True, None, []), (True, "J-1", [""]), (False, None, [""])],
)
def test_the_reason_goes_only_once_an_entry_stands(
    monkeypatch, noted, books, entry, written
) -> None:
    monkeypatch.setattr(payouts, "payout_booking_standing", lambda *a: uuid4())
    monkeypatch.setattr(payouts, "has_books", lambda: books)
    monkeypatch.setattr(
        payouts,
        "bound_ledger",
        lambda: SimpleNamespace(booked=lambda db, **said: entry),
    )
    payouts._book(_ctx(), uuid4(), None)
    assert noted == written


@pytest.mark.parametrize("books", [True, False])
def test_without_books_nothing_refused_it(monkeypatch, books) -> None:
    payout = SimpleNamespace(
        taken_off=Decimal(0),
        lines=(),
        provider_type="paystack",
        payout_reference="PO-1",
        currency="NGN",
        paid_on=None,
        net=Decimal(1),
    )
    for name, answer in (
        ("_has", True),
        ("payout_of", payout),
        ("may_be_taken_off", Decimal(0)),
        ("account_question_open", False),
        ("also_on_another_account", False),
        ("_bank_entries", None),
        ("BookPayout", None),
        ("answer_billing", SimpleNamespace(in_books=False)),
        ("has_books", books),
    ):
        monkeypatch.setattr(payouts, name, lambda *a, _said=answer, **k: _said)
    monkeypatch.setattr(payouts, "conflict_savepoint", lambda db: nullcontext())
    ctx = SimpleNamespace(db=None, tenant_id=uuid4(), actor_id="someone", now=None)
    why = payouts._why_not(ctx, uuid4(), None)
    assert bool(why) is books
