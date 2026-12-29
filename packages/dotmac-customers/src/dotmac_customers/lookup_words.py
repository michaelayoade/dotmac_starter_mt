"""What is sent when an address is looked up: the address, never who lives
there."""

from __future__ import annotations

import re
from typing import Any, Final

from dotmac_kernel.places import Place

from dotmac_customers.models import CustomerAddress

#: A phone number or e-mail typed into an address line is not sent.
NOT_ADDRESS: Final = re.compile(r"\S+@\S+|\+?\d(?:[ ().-]?\d){6,}")


def address_words(db: Any, row: CustomerAddress) -> str:
    names: list[str] = []
    place = db.get(Place, row.area_id)
    while place is not None and len(names) < 5:
        names.append(place.name)
        place = db.get(Place, place.parent) if place.parent else None
    road = " ".join(part for part in (row.house_number, row.street) if part)
    road = " ".join(NOT_ADDRESS.sub("", road).split())
    return ", ".join(part for part in (road, *names, row.postcode) if part)
