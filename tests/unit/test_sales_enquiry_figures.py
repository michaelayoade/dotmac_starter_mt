"""Enquiries are counted by campaign and by form (D-593)."""

from dotmac_sales.measured import ENQUIRIES, MEASURES


def test_the_figure_splits_by_campaign_and_by_form() -> None:
    measure = next(m for m in MEASURES if m.code == "sales.campaign_enquiries")
    assert measure.split_by == ("campaign", "form")
    assert {"campaign", "form"} <= {column.name for column in ENQUIRIES.columns}


def test_capitals_make_no_other_campaign_and_no_code_says_so() -> None:
    from dotmac_sales.measured import _CAMPAIGN

    said = str(_CAMPAIGN.compile(compile_kwargs={"literal_binds": True}))
    assert "lower(" in said
    assert "'no code'" in said
