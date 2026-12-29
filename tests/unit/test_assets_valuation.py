"""Impairment and revaluation: the split between result and reserve."""

from __future__ import annotations

from decimal import Decimal

import pytest
from dotmac_assets.manifest import module
from dotmac_assets.valuation import impair, revalue

D = Decimal


def _impair(value, recoverable, *, ceiling=1000, reserve=0, impaired=0, used=0):
    return impair(
        value=D(value),
        ceiling=D(ceiling),
        recoverable=D(recoverable),
        reserve=D(reserve),
        prior_loss=D(0),
        impaired=D(impaired),
        reserve_used=D(used),
    )


def test_a_loss_takes_the_reserve_before_the_result() -> None:
    found = _impair(800, 500, reserve=100)
    assert (found.value, found.to_reserve, found.to_result) == (500, -100, -200)
    assert (found.reserve, found.impaired, found.reserve_used) == (0, 200, 100)


def test_a_recovery_gives_back_no_more_than_was_taken_nor_past_the_ceiling() -> None:
    found = _impair(500, 2000, ceiling=700, impaired=200, used=100)
    assert (found.value, found.to_result, found.to_reserve) == (700, 200, 0)
    found = _impair(500, 2000, ceiling=2000, impaired=200, used=100)
    assert (found.value, found.to_result, found.to_reserve) == (800, 200, 100)
    assert (found.impaired, found.reserve_used) == (0, 0)


@pytest.mark.parametrize(
    ("fair", "reserve", "prior", "result", "to_reserve"),
    [(900, 0, 40, 40, 60), (700, 30, 0, -70, -30)],
)
def test_revaluation(fair, reserve, prior, result, to_reserve) -> None:
    found = revalue(value=D(800), fair=D(fair), reserve=D(reserve), prior_loss=D(prior))
    assert (found.to_result, found.to_reserve) == (result, to_reserve)
    # the two sides are the whole change
    assert found.to_result + found.to_reserve == fair - 800


def test_reversing_an_assessment_is_given_to_nobody() -> None:
    right = next(p for p in module.permissions if p.code == "assets.valuation.reverse")
    assert right.default_roles == ("assets.valuation.reverse",)


def test_a_currency_without_decimals_is_rounded_to_whole_units() -> None:
    found = revalue(
        value=D(800), fair=D("900.60"), reserve=D(0), prior_loss=D(0), minor=0
    )

    assert found.value == 901
