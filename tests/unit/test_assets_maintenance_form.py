"""Maintenance is planned on its own new-record page, by the module's command."""

from __future__ import annotations

from dotmac_assets.manifest import module
from dotmac_assets.models import AssetMaintenance
from dotmac_kernel.doctype_resource import resource_of


def test_maintenance_has_a_create_road() -> None:
    assert module.code == "assets"
    item = resource_of("assets.asset_maintenance")
    assert item is not None and item.model is AssetMaintenance
    assert item.own[0]
