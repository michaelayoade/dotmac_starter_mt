"""Money asks its own right; a link carries only codes."""

from dotmac_campaigns.marketing_links import address
from dotmac_campaigns.marketing_models import MONEY, MarketingCampaign
from dotmac_forms.link_codes import carried
from dotmac_kernel.doctype import restricted_columns


def test_the_budget_asks_the_money_right() -> None:
    assert restricted_columns(MarketingCampaign.__table__) == {"budget_amount": MONEY}


def test_a_link_adds_the_code_and_the_advert_to_the_pages_address() -> None:
    assert (
        address("https://example.test/", "/public-form/1", "spring", "a 1")
        == "https://example.test/public-form/1?c=spring&a=a+1"
    )
    assert address("", "/public-form/1", "spring") == "/public-form/1?c=spring"


def test_a_sent_forms_own_question_c_is_not_taken_for_a_campaign() -> None:
    assert carried({"c": "spring"}, "", hosts=(), short_names=False) == {}
    assert carried({"c": "spring"}, "", hosts=()) == {"campaign_code": "spring"}
