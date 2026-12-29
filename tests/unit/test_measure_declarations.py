"""Every measure of visits and services fits its own data, as the app's start
asks."""

import pytest
from dotmac_kernel.measures import check_measure
from dotmac_services import figures as services
from dotmac_work_orders import figures as visits
from dotmac_work_orders.manifest import module


@pytest.mark.parametrize(
    ("measure", "data"),
    [(m, visits.FINISHED) for m in visits.MEASURES]
    + [(m, services.ACTIVATIONS) for m in services.MEASURES],
    ids=lambda value: getattr(value, "code", ""),
)
def test_a_measure_fits_its_data(measure, data) -> None:
    assert check_measure(measure, data) == ""


def test_nobody_sees_others_figures_without_the_right() -> None:
    assert visits.FINISHED.sees_all == visits.SEE_ALL
    assert visits.SEE_ALL in {permission.code for permission in module.permissions}
