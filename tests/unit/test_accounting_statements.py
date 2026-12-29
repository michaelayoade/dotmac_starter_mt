"""Statements by layout, compared, and the cash flow."""

# ruff: noqa: F811 - the imported fixture is the argument
from __future__ import annotations

from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from dotmac_accounting import proofs, statements

from tests.unit.test_accounting_service import (  # noqa: F401
    TENANT,
    _chart_and_period,
    db,
)


def _line(
    label,
    start="",
    end="",
    reverse=False,
    *,
    position=0,
    ratio_of=None,
    ratio_over=None,
):
    return SimpleNamespace(
        label=label,
        from_code=start,
        to_code=end,
        reverse_sign=reverse,
        position=position,
        ratio_of=ratio_of,
        ratio_over=ratio_over,
    )


def test_a_total_adds_the_lines_above_since_the_last_total() -> None:
    lines = [
        _line("Sales", "4000", "4999", reverse=True),
        _line("Costs", "5000", "5999", reverse=True),
        _line("Result"),
        _line("Interest", "6000"),
    ]
    found = statements.laid_out(
        lines,
        [{"4100": Decimal(-100), "5100": Decimal(40), "6000": Decimal(5)}],
    )
    assert [(label, amounts[0]) for label, amounts in found] == [
        ("Sales", 100),
        ("Costs", -40),
        ("Result", 60),
        ("Interest", 5),
    ]


def test_whole_months_are_compared_with_whole_months() -> None:
    march = (date(2026, 3, 1), date(2026, 3, 31))
    assert statements.previous(*march) == (date(2026, 2, 1), date(2026, 2, 28))
    assert statements.year_before(*march) == (date(2025, 3, 1), date(2025, 3, 31))
    assert statements.previous(date(2026, 3, 10), date(2026, 3, 16)) == (
        date(2026, 3, 3),
        date(2026, 3, 9),
    )


def test_an_open_month_is_not_done_and_no_month_cannot_be_told(db) -> None:
    _chart_and_period(db)
    august = (date(2026, 8, 1), date(2026, 8, 31))
    assert proofs.month_closed(db, TENANT, TENANT, *august) == "not_done"
    march = (date(2026, 3, 1), date(2026, 3, 31))
    assert proofs.month_closed(db, TENANT, TENANT, *march) == "cant_tell"


def test_a_period_is_cut_into_its_months() -> None:
    assert statements.months(date(2026, 1, 15), date(2026, 3, 10)) == [
        (date(2026, 1, 15), date(2026, 1, 31)),
        (date(2026, 2, 1), date(2026, 2, 28)),
        (date(2026, 3, 1), date(2026, 3, 10)),
    ]


def test_a_percentage_line_is_out_of_the_totals() -> None:
    lines = [
        _line("Sales", "4000", "4999", reverse=True, position=1),
        _line("Costs", "5000", "5999", reverse=True, position=2),
        _line("Result", position=3),
        _line("Margin %", ratio_of=3, ratio_over=1, position=4),
        _line("No base %", ratio_of=3, ratio_over=9, position=5),
        _line("Interest", "6000", position=6),
        _line("After", position=7),
    ]
    found = statements.laid_out(
        lines,
        [{"4100": Decimal(-300), "5100": Decimal(100), "6000": Decimal(5)}],
    )
    assert [amounts[0] for _, amounts in found] == [
        300,
        -100,
        200,
        Decimal("66.67"),
        None,
        5,
        5,
    ]
