"""Which "received, not yet billed" account a delivery takes, and what moves
between two such accounts when one bill covers two deliveries."""

from __future__ import annotations

import uuid
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_kernel.exceptions import ConflictError

from app.example import buying, intake_accounts, prices

TENANT, LINE = uuid.UUID(int=1), uuid.UUID(int=2)
TODAY, A, B, COST = (uuid.UUID(int=n) for n in (10, 11, 12, 13))


def _order_line(goods: bool):
    return SimpleNamespace(asset_category_id=None, goods=goods)


def _received(monkeypatch, *, goods=True, ahead=(), billed="0", before="0", of="100"):
    monkeypatch.setattr(intake_accounts, "today", lambda *a: TODAY)
    monkeypatch.setattr(intake_accounts, "billed_ahead", lambda *a: set(ahead))
    monkeypatch.setattr(intake_accounts, "billed", lambda *a: Decimal(billed))
    monkeypatch.setattr(buying, "stock_item", lambda line: line.goods or None)
    monkeypatch.setattr(
        buying, "same_type", lambda db, t, accounts, like: set(accounts) - {COST}
    )
    db = SimpleNamespace(get=lambda *a: _order_line(goods))
    return buying._received_account(db, TENANT, LINE, Decimal(before), Decimal(of))


def test_a_cost_billed_first_says_nothing_of_what_is_received(monkeypatch) -> None:
    found = _received(monkeypatch, goods=False, ahead=(COST, B), billed="100")
    assert found == TODAY


def test_goods_billed_before_they_come_take_the_bills_account(monkeypatch) -> None:
    assert _received(monkeypatch, ahead=(A,), billed="60") == A


def test_goods_billed_whole_as_a_cost_clear_the_cost(monkeypatch) -> None:
    assert _received(monkeypatch, ahead=(COST,), billed="100") == COST


def test_goods_billed_in_part_as_a_cost_are_two_deliveries(monkeypatch) -> None:
    with pytest.raises(ConflictError, match="booked part of these goods as a cost"):
        _received(monkeypatch, ahead=(COST,), billed="60")
    # the rest, accepted after what was billed, is on today's account
    assert _received(monkeypatch, billed="60", before="60", of="40") == TODAY


def test_goods_billed_on_two_accounts_are_two_deliveries(monkeypatch) -> None:
    with pytest.raises(ConflictError, match="booked these goods on two accounts"):
        _received(monkeypatch, ahead=(A, B), billed="100")


def _moved(monkeypatch, sign: int) -> dict[uuid.UUID, Decimal]:
    """One line of 100.00 on A, for 60 pieces delivered on A and 40 on B."""
    booked: list = []
    monkeypatch.setattr(intake_accounts, "today", lambda *a: B)
    monkeypatch.setattr(
        intake_accounts,
        "parts",
        lambda *a: [(Decimal(60), A), (Decimal(40), B)],
    )
    monkeypatch.setattr(prices, "stock_item", lambda line: True)
    monkeypatch.setattr(prices, "_book", lambda *a: booked.extend(a[-1]))
    ctx = SimpleNamespace(
        tenant_id=TENANT, db=SimpleNamespace(get=lambda *a: _order_line(True))
    )
    line = (str(A), LINE, Decimal(0), Decimal(100), Decimal("100.00"))
    prices._move_shares(
        ctx, prices._BILL_PART, uuid.uuid4(), date(2026, 1, 1), [line], sign
    )
    return {x.account_id: (x.debit or 0) - (x.credit or 0) for x in booked}


def test_one_bill_over_two_deliveries_leaves_both_accounts_at_zero(monkeypatch) -> None:
    moved = _moved(monkeypatch, 1)
    # received: -60 on A, -40 on B; the bill line debits A with 100
    assert Decimal(-60) + 100 + moved[A] == 0
    assert Decimal(-40) + moved[B] == 0


def test_a_price_credit_on_it_moves_the_share_back(monkeypatch) -> None:
    assert _moved(monkeypatch, -1) == {A: Decimal("40.00"), B: Decimal("-40.00")}


def test_undoing_the_bill_undoes_the_moved_share(monkeypatch) -> None:
    undone: list = []
    bill = uuid.uuid4()
    monkeypatch.setattr(prices, "undo_price_difference", lambda *a, **k: None)
    monkeypatch.setattr(prices, "has_books", lambda: True)
    monkeypatch.setattr(
        prices,
        "bound_ledger",
        lambda: SimpleNamespace(
            reverse=lambda db, **said: undone.append(
                (said["kind"], said["document_id"])
            )
        ),
    )
    ctx = SimpleNamespace(tenant_id=TENANT, db=None, actor_id=None)
    prices._PriceBooks(None).unsettle(ctx, bill, "wrong", date(2026, 1, 1))
    assert (prices._BILL_PART, bill) in undone
