"""A stock place names at most one holder."""

from __future__ import annotations

import uuid

import pytest
from dotmac_inventory import holding
from dotmac_inventory.models import Warehouse
from dotmac_kernel.doctype import optional_references


def test_the_three_holders_of_a_place_are_optional_references() -> None:
    found = optional_references(Warehouse.__table__)

    assert {found[f"holder_{x}"][0] for x in holding.HOLDERS} == {
        "people.employee",
        "procurement.vendor_person",
        "assets.vehicle",
    }


def test_no_other_holder_is_asked_for() -> None:
    with pytest.raises(ValueError, match="no holder"):
        holding.place_of(None, uuid.uuid4(), "customer", uuid.uuid4())
