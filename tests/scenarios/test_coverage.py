"""Is this place served: an area is drawn, a point inside and a point outside
are checked.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.journey import Held, Missing, gap, kind, make
from tests.scenarios.people import Cast

RIGHTS = frozenset(
    {
        "qualification.coverage_area.read",
        "qualification.coverage_area.change",
        "qualification.coverage_check.read",
        "qualification.coverage_check.change",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J50")
def test_a_place_is_checked_for_coverage(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("planner", RIGHTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:area",
            "area",
            "coverage_area",
            given={
                "name": f"Made-up ring {held.run[:6]}",
                "place_id": "",
                "border_points": "0, 0\n0, 1\n1, 1\n1, 0",
                "serviceable": "true",
                "is_active": "true",
            },
        )
    for name, at in (("inside", "0.5"), ("outside", "10")):
        with cast.staff("desk", RIGHTS) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "coverage_check",
                given={"latitude": at, "longitude": at, "technology": ""},
            )
    model = kind("coverage_check").model
    with cast.staff("desk", RIGHTS) as ctx:
        inside = ctx.db.get(model, UUID(held.ids["inside"]))
        outside = ctx.db.get(model, UUID(held.ids["outside"]))
        assert str(inside.area_id) == held.ids["area"], "the area is not found"
        assert outside.area_id is None, "a place far off is in the area"
        assert inside.answer != outside.answer
    raise Missing(
        "a coverage check, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "qualification",
                    "the check from a website visitor or a customer's address " "page",
                ),
            )
        )
    )
