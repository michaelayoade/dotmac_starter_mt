"""Figures of linked adverts: nothing twice, currencies apart."""

from datetime import UTC, datetime
from decimal import Decimal

from dotmac_media_observations.adverts import total

_DAY = datetime(2027, 1, 1, tzinfo=UTC)
CAMPAIGN = ("net", "acc", "c")
SET = ("net", "acc", "s")
AD = ("net", "acc", "a")
PARENTS = {SET: CAMPAIGN, AD: SET}


def _said(seen: int, spend: str, currency: str) -> dict:
    return {
        ("seen", _DAY, ""): Decimal(seen),
        ("spend", _DAY, currency): Decimal(spend),
    }


def test_an_advert_under_a_linked_campaign_is_not_counted_again() -> None:
    facts = {CAMPAIGN: _said(10, "5", "NGN"), AD: _said(10, "5", "NGN")}
    assert total([CAMPAIGN, AD], facts, PARENTS) == {
        "seen": 10,
        "spend": {"NGN": Decimal("5")},
    }


def test_without_figures_of_its_own_an_entity_takes_what_is_under_it() -> None:
    assert total([CAMPAIGN], {AD: _said(3, "1", "NGN")}, PARENTS)["seen"] == 3


def test_currencies_stay_apart_and_nothing_reported_says_nothing() -> None:
    other = ("net", "acc2", "c")
    facts = {CAMPAIGN: _said(1, "5", "NGN"), other: _said(1, "7", "USD")}
    assert total([CAMPAIGN, other], facts, PARENTS)["spend"] == {
        "NGN": Decimal("5"),
        "USD": Decimal("7"),
    }
    assert total([CAMPAIGN], {}, PARENTS) == {}
