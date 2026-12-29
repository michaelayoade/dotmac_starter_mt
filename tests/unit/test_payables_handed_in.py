"""Sent back, the rights asked at handing in, and what is left of the rate."""

from __future__ import annotations

import uuid
from decimal import Decimal
from types import SimpleNamespace

import pytest
from dotmac_approvals import DecisionAction, RunState
from dotmac_kernel.errors import ForbiddenError
from dotmac_kernel.testing.stand_ins import stand_in
from dotmac_payables import actions, approving, match
from dotmac_payables.capitalise import check_way
from dotmac_payables.contracts import InvalidTransition

from app.example import prices


def test_a_bill_without_an_order_asks_who_hands_it_in() -> None:
    line = SimpleNamespace(order_line=None)

    with pytest.raises(ForbiddenError):
        actions._need_without_order(SimpleNamespace(can=lambda right: False), [line])
    actions._need_without_order(SimpleNamespace(can=lambda right: True), [line])


@pytest.mark.parametrize(
    ("state", "said"),
    [
        (RunState.REJECTED, "rejected"),
        (RunState.SENT_BACK, "sent_back"),
        (RunState.OPEN, None),
    ],
)
def test_how_a_no_ended_the_run(monkeypatch, state, said) -> None:
    monkeypatch.setattr(
        approving,
        "_voted",
        stand_in(approving._voted, lambda *given: (SimpleNamespace(state=state), True)),
    )

    found = approving.refused(
        None, uuid.uuid4(), "run", "d", DecisionAction.REJECT, "x"
    )

    assert found == said


def test_nothing_of_the_rate_stays_on_received_not_billed(monkeypatch) -> None:
    """Three at 0.335, taken in at 3.00 and billed at 3.10."""
    line = SimpleNamespace(id=uuid.uuid4(), quantity_received=Decimal(3))
    monkeypatch.setattr(prices, "_accounts", lambda db, tenant: object())
    monkeypatch.setattr(
        prices,
        "_stock_order_line",
        lambda db, tenant, found: (line, None, uuid.uuid4()),
    )
    monkeypatch.setattr(prices, "_came_in", lambda db, tenant, found: [])
    piece = (Decimal(1), Decimal("1.005"), None, uuid.uuid4(), Decimal("3.00"))
    monkeypatch.setattr(prices, "_span", lambda *given: [piece, piece, piece])
    billed = [
        SimpleNamespace(
            order_line_id=line.id,
            price=Decimal("0.335"),
            quantity=Decimal(3),
            before=Decimal(0),
            rate=Decimal("3.10"),
        )
    ]

    found, _, rate_part = prices._differences(
        SimpleNamespace(db=None, tenant_id=uuid.uuid4()), billed
    )

    took_off = Decimal("3.13")  # 1.01 at 3.10
    came_in = Decimal("3.02")  # three pieces at 1.005
    assert found == []
    assert rate_part == took_off - came_in


def test_an_asset_that_is_gone_is_said_as_such() -> None:
    with pytest.raises(InvalidTransition, match="is no longer held: enter"):
        check_way("", "expense", "is no longer held", "enter a credit note")


@pytest.mark.parametrize(
    ("handed", "now", "billed", "goes_back"),
    [
        ("10", "10", "12", False),  # billed above, and the approver sees it
        ("10", "9", "10", True),
        ("10", "12", "12", False),  # the order caught up with the bill
    ],
)
def test_a_bill_goes_back_when_the_order_moved_away(
    monkeypatch, handed: str, now: str, billed: str, goes_back: bool
) -> None:
    line = uuid.uuid4()
    monkeypatch.setattr(
        match,
        "order_prices",
        stand_in(match.order_prices, lambda *given: {str(line): now}),
    )
    monkeypatch.setattr(match, "resolve", lambda *given, **more: 0)

    found = match.moved_from_order(
        None, uuid.uuid4(), {str(line): handed}, [(line, Decimal(billed))]
    )

    assert bool(found) is goes_back
