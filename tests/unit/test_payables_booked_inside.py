"""What bills, stock prices and bank lines book stays with their status."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_inventory.price import PriceLine
from dotmac_kernel.exceptions import ConflictError
from dotmac_payables import payments
from dotmac_payables.match import Drafted

from app.example import prices


def _line(difference: str) -> PriceLine:
    item = uuid.UUID(int=1)
    return PriceLine(item, Decimal(2), Decimal(difference), None, item)


def test_an_amount_that_moved_since_the_draft_is_never_booked(monkeypatch) -> None:
    booked: list[object] = []
    monkeypatch.setattr(prices, "book_price_draft", lambda *a, **k: booked.append(a))
    drafted = Drafted((), (_line("5"),), uuid.uuid4())

    with pytest.raises(ConflictError, match="Try again"):
        prices._book_drafted(None, uuid.uuid4(), drafted, [_line("6")])

    assert not booked


def test_the_same_amount_books_the_draft(monkeypatch) -> None:
    booked: list[object] = []
    monkeypatch.setattr(prices, "book_price_draft", lambda *a, **k: booked.append(a))
    drafted = Drafted((), (_line("5"),), uuid.uuid4())

    prices._book_drafted(None, uuid.uuid4(), drafted, [_line("5")])

    assert len(booked) == 1


def test_no_difference_drafts_nothing() -> None:
    assert prices._drafted(None, date(2026, 1, 1), []) == Drafted()


def test_a_bank_line_books_with_the_payments_own_command() -> None:
    sheet = SimpleNamespace(id=uuid.uuid4(), paid_by=None)
    ctx = SimpleNamespace(
        tenant_id=uuid.uuid4(),
        db=SimpleNamespace(scalar=lambda query: sheet, flush=lambda: None),
    )

    def record() -> None:
        pass

    [paid] = payments.paid_in_a_file(ctx, uuid.uuid4(), record)

    assert paid.command is payments.PAYMENT_ACTIONS["pay"]
    assert paid.then is record
    assert sheet.paid_by == "bank"
