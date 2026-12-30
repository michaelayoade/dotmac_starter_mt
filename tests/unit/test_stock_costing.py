"""The value of stock: figures worked out by hand."""

from __future__ import annotations

from decimal import Decimal

from dotmac_inventory.costing import Held, take_in, take_out

_D = Decimal


def _held(quantity: str, value: str) -> Held:
    unit = _D(value) / _D(quantity) if _D(quantity) else _D(0)
    return Held(_D(quantity), _D(value), unit)


def test_the_last_piece_takes_all_the_value() -> None:
    first = take_in(_held("0", "0"), _D(1), _D(1)).after
    second = take_in(first, _D(2), _D("0.5")).after
    out = take_out(second, _D(3))
    assert out.value == _D("-2.000000")
    assert (out.after.quantity, out.after.value) == (0, 0)


def test_a_part_issue_takes_its_share_of_the_value() -> None:
    out = take_out(_held("3", "2"), _D(1))
    assert out.value == _D("-0.666667")
    assert take_out(out.after, _D(2)).value == _D("-1.333333")


def test_a_fixed_cost_leaves_nothing_behind_when_the_last_goes() -> None:
    out = take_out(_held("2", "21"), _D(2), _D(10))
    assert out.value == _D("-21.000000")
    assert out.after.value == 0


def test_what_comes_in_below_zero_shows_its_difference() -> None:
    below = take_out(_held("1", "5"), _D(3)).after
    assert (below.quantity, below.value) == (_D(-2), _D("-10.000000"))
    back = take_in(below, _D(5), _D(6))
    assert (back.after.quantity, back.after.value) == (_D(3), _D("18.000000"))
    assert back.value == _D("28.000000")
    assert back.difference == _D("2.000000")
