"""A book written off by the year. Written, not run. Made-up percentages."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_assets import actions, yearly
from dotmac_assets.writeoff import YearlyOf, YearRule, take_years, year_end, year_parts
from dotmac_kernel.exceptions import BadRequestError

COST, STAYS = Decimal("1200000"), Decimal("10")


def _rule(**more) -> YearRule:
    return YearRule(
        first_percent=Decimal(25),
        yearly_percent=Decimal(20),
        yearly_of=YearlyOf.COST_LESS_FIRST,
        **more,
    )


def _years(rule: YearRule, count: int, start: date = date(2030, 1, 1)) -> list:
    written, taken, out = Decimal(0), 0, []
    through = date(2029, 12, 1)
    for year in range(2030, 2030 + count):
        amount, years = take_years(
            rule,
            cost=COST,
            written_off=written,
            stays=STAYS,
            taken=taken,
            start_on=start,
            written_through=through,
            through=date(year, 12, 1),
        )
        written, taken, through = written + amount, taken + years, date(year, 12, 1)
        out.append(amount)
    return out


def test_the_hand_example_leaves_the_sum_that_stays() -> None:
    amounts = _years(_rule(), 6)

    assert amounts == [480000, 180000, 180000, 180000, 179990, 0]
    assert COST - sum(amounts) == STAYS


def test_a_share_of_what_is_left_falls() -> None:
    rule = YearRule(
        first_percent=Decimal(25),
        yearly_percent=Decimal(20),
        yearly_of=YearlyOf.LEFT,
    )
    assert _years(rule, 2) == [480000, 144000]


def test_the_first_year_by_months_counts_the_month_of_starting() -> None:
    [amount] = _years(_rule(first_year_by_months=True), 1, date(2030, 4, 17))
    assert amount == 300000 + 135000


def test_a_year_is_filed_under_its_last_month() -> None:
    assert year_end(date(2030, 6, 1), 1) == date(2030, 12, 1)
    assert year_end(date(2030, 6, 1), 7) == date(2030, 6, 1)
    assert year_end(date(2030, 7, 1), 7) == date(2031, 6, 1)


@pytest.mark.parametrize(("counts", "taken"), [(False, 2), (True, 3)])
def test_the_year_of_disposal_counts_where_the_terms_say(counts, taken) -> None:
    rule = _rule(disposal_year_counts=counts)
    book = SimpleNamespace(
        status="active",
        yearly=rule.held() | {"stays": "10"},
        cost=COST,
        written_off=Decimal(0),
        residual_value=STAYS,
        months_taken=0,
        start_on=date(2030, 1, 1),
        written_through=date(2029, 12, 1),
        currency_code="NGN",
    )

    amount, years = actions._missing_write_off(book, date(2032, 6, 30), "days")

    assert years == taken
    assert amount == 480000 + 180000 * (taken - 1)


@pytest.mark.parametrize(
    "values",
    [
        {"months": 12, "residual_percent": Decimal(0)},
        {"months": None, "stays_amount": Decimal(10)},
    ],
)
def test_a_yearly_term_takes_shares_only(monkeypatch, values) -> None:
    kind = SimpleNamespace(period="year")
    monkeypatch.setattr(
        yearly,
        "_now",
        lambda ctx, model, key: kind if model is yearly.BookKind else None,
    )
    with pytest.raises(BadRequestError):
        yearly.check_term(SimpleNamespace(), uuid4(), values)


def test_a_monthly_term_says_months_and_rest(monkeypatch) -> None:
    kind = SimpleNamespace(period="month")
    monkeypatch.setattr(
        yearly,
        "_now",
        lambda ctx, model, key: kind if model is yearly.BookKind else None,
    )
    with pytest.raises(BadRequestError, match="months"):
        yearly.check_term(SimpleNamespace(), uuid4(), {"months": None})


def test_figures_nobody_confirmed_are_not_confirmed() -> None:
    kind = SimpleNamespace(confirmed_at=None)
    assert yearly.confirmed(None, kind) is False


@pytest.mark.parametrize(("saved", "stands"), [(9, True), (11, False)])
def test_a_term_saved_after_the_confirmation_takes_it_away(saved, stands) -> None:
    kind = SimpleNamespace(
        confirmed_at=datetime(2030, 1, 1, 10), tenant_id=None, id=None
    )
    db = SimpleNamespace(scalars=lambda query: [datetime(2030, 1, 1, saved)])
    assert yearly.confirmed(db, kind) is stands


def test_a_yearly_term_without_any_share_is_refused(monkeypatch) -> None:
    kind = SimpleNamespace(period="year")
    monkeypatch.setattr(
        yearly,
        "_now",
        lambda ctx, model, key: kind if model is yearly.BookKind else None,
    )
    with pytest.raises(BadRequestError, match="share"):
        yearly.check_term(SimpleNamespace(), uuid4(), {"months": None})


def test_years_caught_up_at_once_are_each_their_own() -> None:
    parts = year_parts(
        _rule(),
        cost=COST,
        written_off=Decimal(0),
        stays=STAYS,
        taken=0,
        start_on=date(2030, 1, 1),
        written_through=date(2029, 12, 1),
        through=date(2032, 12, 1),
    )
    assert [amount for _, amount in parts] == [480000, 180000, 180000]
    assert [year.year for year, _ in parts] == [2030, 2031, 2032]
