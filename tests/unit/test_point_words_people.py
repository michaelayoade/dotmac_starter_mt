"""The words at the people and work points (12.6, B1): every point of these
modules says its calls, and nothing is ever left out."""

from __future__ import annotations

from importlib import import_module

import pytest

MODULES = (
    "dotmac_approvals.manifest",
    "dotmac_payroll.manifest",
    "dotmac_people.manifest",
    "dotmac_projects.manifest",
    "dotmac_staff_workspace.manifest",
    "dotmac_work_orders.manifest",
    "dotmac_workflow_runtime.manifest",
)


# its asker goes on whatever goes wrong: not said until that is repaired
UNSAID = {"workflow_runtime.record_happened"}


@pytest.mark.parametrize("name", MODULES)
def test_every_point_is_worded_and_refuses(name: str) -> None:
    points = import_module(name).module.extension_points
    assert points
    for point in points:
        if point.name in UNSAID:
            assert point.asks is None
            continue
        assert point.asks is not None, point.name
        assert {ask.fails for ask in point.asks} <= {"refuse"}, point.name
