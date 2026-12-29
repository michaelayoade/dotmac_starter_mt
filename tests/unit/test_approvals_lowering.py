"""An approver may allow less than was asked: only down, each with its reason,
never to nothing, and only what they were looking at."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_approvals.contracts import ContentChanged
from dotmac_approvals.registry import (
    LowerableLine,
    Lowered,
    LoweringRefused,
    _changes,
)


def _line(key: str, allowed: str) -> LowerableLine:
    return LowerableLine(key, key, "NGN", Decimal("100"), Decimal(allowed))


LINES = {"a": _line("a", "100"), "b": _line("b", "40")}


def _given(key: str, amount: str, why: str = "why", seen: str = "") -> Lowered:
    return Lowered(key, Decimal(amount), why, Decimal(seen or str(LINES[key].allowed)))


def test_only_the_lines_that_go_down_are_passed_on() -> None:
    found = _changes(LINES, (_given("a", "60"), _given("b", "40", why="")))
    assert [(one.line_id, one.amount) for one in found] == [("a", Decimal("60"))]


@pytest.mark.parametrize(
    "given",
    [
        (("a", "101"),),
        (("a", "-1"),),
        (("a", "1.001"),),
        (("a", "50", ""),),
        (("a", "0"), ("b", "0")),
        (("a", "50"), ("a", "40")),
    ],
)
def test_what_is_refused(given) -> None:
    with pytest.raises(LoweringRefused):
        _changes(LINES, tuple(_given(*one) for one in given))


def test_an_amount_that_moved_since_it_was_seen_is_refused() -> None:
    with pytest.raises(ContentChanged):
        _changes(LINES, (_given("a", "50", seen="90"),))
