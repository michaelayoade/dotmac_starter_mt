"""What stays changeable once a record has moved on, and what never does."""

from __future__ import annotations

from dotmac_assets.models import Asset, AssetDisposal, Vehicle
from dotmac_kernel.doctype import Use, field_of


def test_a_registration_changes_by_its_own_action_only() -> None:
    said = field_of(Vehicle.__table__.c.plate)
    assert said is not None and not said.uses & Use.CHANGE
    action = next(
        a
        for a in Vehicle.__kind__.lifecycle.actions
        if a.code == "change_registration"
    )
    assert action.sets == ("plate",) and action.reason


def test_after_the_first_status_only_the_name_stays_open() -> None:
    life = Asset.__kind__.lifecycle
    assert life.is_open("name", "disposed")
    assert not life.is_open("code", "in_service")
    disposal = AssetDisposal.__kind__.lifecycle
    assert not disposal.is_open("disposal_reason", "approved")


def test_a_driver_can_change_while_the_vehicle_is_in_the_garage() -> None:
    life = Vehicle.__kind__.lifecycle
    assert life.is_open("driver_id", "maintenance")
    assert not life.is_open("plate", "maintenance")
