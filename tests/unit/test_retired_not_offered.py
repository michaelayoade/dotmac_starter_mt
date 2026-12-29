"""A record with a retiring day is left out of what may be newly chosen. Not run."""

from dotmac_fiber_plant.models import Structure
from dotmac_kernel.doctype import field_of
from dotmac_network_inventory.models import Port
from dotmac_pon_access.models import PonPort


def test_the_retiring_day_says_it_ends_the_record() -> None:
    import dotmac_fiber_plant.definitions  # noqa: F401
    import dotmac_network_inventory.definitions  # noqa: F401
    import dotmac_pon_access.definitions  # noqa: F401

    for model in (Structure, Port, PonPort):
        said = field_of(model.__table__.c.retired_on)
        assert said is not None and said.ends
