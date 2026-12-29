"""The declared screens of Place and Region."""

from __future__ import annotations

from dotmac_kernel.places import Place
from dotmac_kernel.places_web import places_modules
from dotmac_kernel.record_kind import _is_link


def test_each_is_a_module_that_owns_no_table_and_orders_no_migration() -> None:
    official, own = places_modules()
    assert (official.code, own.code) == ("place", "region")
    for module in (official, own):
        assert not module.tables and not module.requires


def test_administrators_hold_the_rights_to_start() -> None:
    official, own = places_modules()
    held = {p.code: p.default_roles for m in (official, own) for p in m.permissions}
    for code in ("place.read", "place.change", "region.read", "region:write"):
        assert held[code] == ("admin",)


def test_a_column_that_rides_along_in_a_key_is_no_link() -> None:
    columns = Place.__table__.c
    assert not _is_link(columns.level)
    assert _is_link(columns.parent) and _is_link(columns.replaced_by)


def test_a_place_may_name_a_region_or_none() -> None:
    column = Place.__table__.c.region_id
    assert column.nullable and _is_link(column)
