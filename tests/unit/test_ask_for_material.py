"""Who may ask the store for material, and what the store sees of the visit.
Written with the code (D-1761); not run."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from dotmac_inventory.models import MaterialRequest
from dotmac_inventory.requests import _not_theirs
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import field_of
from dotmac_staff_workspace.packs import standard_pack

_ASKS = {
    "inventory.material_request.change",
    "inventory.material_request.submit",
    "inventory.material_request_line.change",
}
_STORES_ONLY = (
    "inventory.material_request.approve",
    "inventory.material_request.cancel",
    "inventory.material_request.ask_to_buy",
    "inventory.stock_movement.book",
)


@pytest.mark.parametrize("slug", ["planner", "field_technician"])
def test_who_needs_material_asks_and_decides_nothing(slug: str) -> None:
    role = next(r for r in standard_pack().roles if r.slug == slug)

    assert _ASKS <= set(role.rights)
    assert not set(_STORES_ONLY) & set(role.rights)
    assert role.areas["inventory"] == ("see",)


def test_only_who_asked_takes_a_request_back() -> None:
    locked = SimpleNamespace(actor_id="asker")

    assert _not_theirs(locked, SimpleNamespace(asked_by_ref="asker")) is None
    for somebody in ("colleague", None):  # None: a request a job made
        row = SimpleNamespace(asked_by_ref=somebody)
        assert _not_theirs(locked, row) == "Only who asked takes this back."


def test_taking_back_ends_a_request_not_yet_approved() -> None:
    steps = MaterialRequest.__kind__.lifecycle.actions
    step = next(a for a in steps if a.code == "take_back")

    assert step.from_states == ("draft", "submitted")
    assert step.to == "cancelled"
    assert step.right == "inventory.material_request.change"


def test_the_store_reads_the_visits_number_on_the_request() -> None:
    said = field_of(MaterialRequest.__table__.c.visit_name)

    assert said is not None and said.uses is not None
    assert said.uses & Use.LIST and said.uses & Use.PAGE
    stores = next(r for r in standard_pack().roles if r.slug == "stores")
    assert "work_orders" not in stores.areas
    assert "work_orders.visit.read" not in stores.rights
