"""Later prices are added back when an assessment is undone, in their order."""

from __future__ import annotations

from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets.value_history import cost_since, follow_told


def _db(*changes: tuple[str, str]) -> SimpleNamespace:
    rows = [
        SimpleNamespace(difference=Decimal(d), residual_percent=Decimal(p))
        for d, p in changes
    ]
    return SimpleNamespace(scalars=lambda query: rows)


def test_no_later_price_leaves_what_was_kept() -> None:
    kept = (Decimal("100"), Decimal("7"))

    assert cost_since(_db(), uuid4(), uuid4(), 1, *kept, Decimal("0.01")) == kept


def test_each_later_price_moves_cost_and_rest_value() -> None:
    cost, residual = cost_since(
        _db(("20", "10"), ("-10", "10")),
        uuid4(),
        uuid4(),
        1,
        Decimal("100"),
        Decimal("10"),
        Decimal("0.01"),
    )

    assert (cost, residual) == (Decimal("110"), Decimal("11.00"))


@pytest.mark.parametrize(
    ("cost", "before", "paid", "counts"),
    [
        ("100000", "1200000", "1050000", "100000"),  # a cheaper bill
        ("100000", "1200000", "1300000", "100000"),  # a dearer one
        ("100000", "1200000", "80000", "80000"),  # less was paid than said
        ("80000", "80000", "1000000", "100000"),  # and more again
        ("60000", "1200000", "1300000", "60000"),  # assessed since
        ("60000", "1200000", "1050000", "60000"),  # and a cheaper bill
        ("150000", "120000", "125000", "150000"),  # assessed above what was paid
    ],
)
def test_a_said_amount_stays_up_to_what_was_paid(cost, before, paid, counts) -> None:
    assert follow_told(
        Decimal("100000"), Decimal(cost), Decimal(before), Decimal(paid)
    ) == Decimal(counts)


@pytest.mark.parametrize(
    ("changes", "back"),
    [((), "300000"), ((("10000", "0"),), "300000")],
)
def test_taking_back_a_second_revaluation_of_a_told_book(changes, back) -> None:
    rows = [
        SimpleNamespace(
            difference=Decimal(d), residual_percent=Decimal(p), to_cost=True
        )
        for d, p in changes
    ]
    db = SimpleNamespace(scalars=lambda query: rows)
    paid = Decimal("150000") + sum((row.difference for row in rows), Decimal(0))

    cost, _ = cost_since(
        db,
        uuid4(),
        uuid4(),
        1,
        Decimal("300000"),
        Decimal(0),
        Decimal("0.01"),
        told=Decimal("100000"),
        paid=paid,
    )

    assert cost == Decimal(back)
