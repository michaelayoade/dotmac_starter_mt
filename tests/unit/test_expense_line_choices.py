"""What a person may name on a line of their own claim."""

from __future__ import annotations

from dotmac_assets.manifest import module as assets
from dotmac_expenses.models import ExpenseClaimLine
from dotmac_kernel.doctype import optional_references
from dotmac_projects.manifest import module as projects
from dotmac_work_orders.manifest import module as work_orders


def test_each_reference_keeps_its_name() -> None:
    assert optional_references(ExpenseClaimLine.__table__) == {
        "visit_id": ("work_orders.visit", "visit_name"),
        "project_id": ("projects.project", "project_name"),
        "vehicle_id": ("assets.vehicle", "vehicle_name"),
    }


def test_each_module_says_which_are_theirs() -> None:
    offered = {
        part.code
        for module in (assets, projects, work_orders)
        for part in module.own_choices
    }
    assert offered == {"assets.vehicle", "projects.project", "work_orders.visit"}
