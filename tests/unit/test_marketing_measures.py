"""Measures of marketing: per campaign, nobody's, never a score."""

from dotmac_campaigns import measured as campaigns
from dotmac_kernel.measures import check_measure
from dotmac_sales import measured as sales


def test_each_measure_fits_its_data_and_is_split_by_campaign() -> None:
    (enquiries,) = (
        one for one in sales.MEASURES if one.code == "sales.campaign_enquiries"
    )
    mine = [(one, campaigns.DATASET) for one in campaigns.MEASURES]
    for measure, dataset in [*mine, (enquiries, sales.ENQUIRIES)]:
        assert check_measure(measure, dataset) == ""
        assert measure.split_by == ("campaign",)
        assert (measure.person, measure.team) == ("", "")
