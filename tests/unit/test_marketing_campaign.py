"""The campaign's link code, adverts matched by it, and its figures."""

from decimal import Decimal

import pytest
from dotmac_campaigns.marketing import clean_code, names_code
from dotmac_campaigns.marketing_models import MarketingCampaign, MarketingStatus
from dotmac_campaigns.marketing_results import NOT_KNOWN, cost_each, money
from dotmac_campaigns.models import Campaign


@pytest.mark.parametrize("given", ["xmas-26", " Xmas-26 ", "a1"])
def test_a_code_is_small_letters_figures_and_hyphens(given: str) -> None:
    assert clean_code(given) == given.strip().lower()


@pytest.mark.parametrize("given", ["", "a", "-a", "a b", "a_b", "me@x.example"])
def test_a_code_that_could_hold_more_is_refused(given: str) -> None:
    assert clean_code(given) is None


def test_an_advert_names_a_code_only_as_a_whole_word() -> None:
    assert names_code("Lagos [XMAS] video", "xmas")
    assert names_code("xmas_video", "xmas")
    assert not names_code("xmas-eve", "xmas")
    assert not names_code("xmas2", "xmas")


def test_currencies_are_never_added() -> None:
    both = {"USD": Decimal("5"), "NGN": Decimal("1000")}
    assert money(both) == "NGN 1,000.00; USD 5.00"
    assert cost_each(both, 5) == NOT_KNOWN


def test_cost_needs_spend_and_somebody_to_share_it_over() -> None:
    assert cost_each({"NGN": Decimal("1000")}, 4) == "NGN 250.00"
    assert cost_each({"NGN": Decimal("1000")}, 0) == NOT_KNOWN
    assert cost_each({"NGN": Decimal("1000")}, None) == NOT_KNOWN
    assert cost_each({}, 4) == NOT_KNOWN


def test_a_finished_campaign_is_fixed_and_the_mailing_keeps_its_stored_name() -> None:
    life = MarketingCampaign.__kind__.lifecycle
    assert life.is_open("goal", MarketingStatus.ACTIVE.value)
    assert not life.is_open("goal", MarketingStatus.COMPLETED.value)
    assert Campaign.__kind__.code == "campaign"
    assert Campaign.__kind__.read == "campaigns.campaign.read"
    assert "marketing_campaign_id" in Campaign.__table__.columns
