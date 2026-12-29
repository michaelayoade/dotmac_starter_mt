"""The tax records are defined on their tables."""

from __future__ import annotations

from dotmac_kernel.doctype import check_kinds, field_of
from dotmac_kernel.doctype_resource import all_resources, rights_by_design
from dotmac_tax import models
from dotmac_tax.manifest import module


def test_tax_pages_come_from_the_definitions() -> None:
    check_kinds()
    assert {page.code for page in module.datasets} >= {"tax.withheld_from_us"}
    for model in (models.TaxCode, models.TaxRule, models.TaxReturn):
        assert model.__kind__.read.startswith("tax.")
    assert field_of(models.TaxReturn.__table__.c.report_id) is None


def test_every_tax_right_is_admin_only_by_default() -> None:
    # taking records out and loading them: held by no role until one is given it
    by_nobody = rights_by_design(all_resources())
    for item in module.permissions:
        expected = (item.code,) if item.code in by_nobody else ("admin",)
        assert tuple(item.default_roles) == expected, item.code
