"""Money and rights of dotmac-assets. Made-up figures."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import dotmac_assets
from dotmac_assets.actions import disposal_entry
from dotmac_assets.manifest import module
from dotmac_assets.models import AssetBook
from dotmac_assets.reminders import mark_for, reminder_days
from dotmac_assets.settings import (
    SECOND_PERSON_DISPOSAL,
    SECOND_PERSON_WRITE_OFF,
)
from dotmac_assets.writeoff import Method, charge, months_between


def _book(cost: str, written_off: str) -> SimpleNamespace:
    return SimpleNamespace(
        cost=Decimal(cost),
        written_off=Decimal(written_off),
        currency_code="NGN",
        asset_account_id=uuid4(),
        written_off_account_id=uuid4(),
        gain_loss_account_id=uuid4(),
        impairment_account_id=None,
        impaired=Decimal(0),
        reserve_used=Decimal(0),
        book_kind_id=None,
    )


def _disposal(proceeds: str, costs: str = "0") -> SimpleNamespace:
    return SimpleNamespace(
        proceeds=Decimal(proceeds),
        selling_costs=Decimal(costs),
        money_account_id=uuid4(),
        disposed_on=date(2026, 9, 30),
        caught_up=None,
    )


def _entry(book, row):
    locked = SimpleNamespace(
        all=lambda model: [book] if model is AssetBook else [],
        one=lambda model: SimpleNamespace(category_id=None),
    )
    return disposal_entry(locked, None, row)


def _sides(entry) -> dict:
    return {line.account_id: line.debit - line.credit for line in entry.lines}


def test_disposal_proceeds_go_to_money_and_only_the_difference_to_gain() -> None:
    book, row = _book("1000000", "600000"), _disposal("500000")
    assert _sides(_entry(book, row)) == {
        book.written_off_account_id: Decimal("600000"),
        row.money_account_id: Decimal("500000"),
        book.gain_loss_account_id: Decimal("-100000"),
        book.asset_account_id: Decimal("-1000000"),
    }


def test_what_was_impaired_leaves_its_own_account() -> None:
    book = _book("1000", "400")
    book.impairment_account_id, book.impaired = uuid4(), Decimal("150")
    sides = _sides(_entry(book, _disposal("600")))
    assert sides[book.impairment_account_id] == Decimal("150")
    assert sides[book.written_off_account_id] == Decimal("250")


def test_disposal_with_costs_and_no_proceeds_pays_and_loses() -> None:
    book, row = _book("1000", "600"), _disposal("0", "50")
    assert _sides(_entry(book, row)) == {
        book.written_off_account_id: Decimal("600"),
        row.money_account_id: Decimal("-50"),
        book.gain_loss_account_id: Decimal("450"),
        book.asset_account_id: Decimal("-1000"),
    }


def test_equal_parts_never_pass_the_rest_value_and_the_last_takes_the_rest() -> None:
    value, taken, total = Decimal("100.00"), 0, Decimal(0)
    while taken < 3:
        amount, months = charge(
            value=value,
            residual=Decimal("10.00"),
            months=3,
            taken=taken,
            periods=1,
            method=Method.STRAIGHT_LINE,
        )
        value, taken, total = value - amount, taken + months, total + amount
    assert value == Decimal("10.00")
    assert total == Decimal("90.00")


def test_a_falling_share_stops_at_the_rest_value() -> None:
    amount, _ = charge(
        value=Decimal("510.00"),
        residual=Decimal("500.00"),
        months=10,
        taken=0,
        periods=1,
        method=Method.DOUBLE_DECLINING,
    )
    assert amount == Decimal("10.00")


def test_months_are_counted_across_years() -> None:
    assert months_between(date(2026, 11, 1), date(2027, 2, 1)) == 3


def test_no_road_disposes_of_an_asset_past_approval_and_booking() -> None:
    for gone in ("complete_disposal", "approve_disposal", "transition_asset_state"):
        assert not hasattr(dotmac_assets, gone)
    assert "assets.asset_disposal.book" in module.commands


def test_approving_and_taking_back_are_given_to_nobody() -> None:
    roles = {spec.code: spec.default_roles for spec in module.permissions}
    for code in (
        "assets.disposal.approve",
        "assets.disposal.reverse",
        "assets.write_off.reverse",
    ):
        assert roles[code] == (code,)


def test_no_second_person_is_compulsory() -> None:
    assert SECOND_PERSON_DISPOSAL.default is False
    assert SECOND_PERSON_WRITE_OFF.default is False


def test_each_paper_reminder_is_due_once_per_step() -> None:
    days = reminder_days("30, 14,7")
    assert days == (7, 14, 30)
    assert [mark_for(left, days) for left in (31, 30, 14, 8, 0, -1)] == [
        None,
        "30",
        "14",
        "14",
        "7",
        "ended",
    ]
