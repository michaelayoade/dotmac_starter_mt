"""Installation day, one road: a project step asks for the visit, the Planner
plans it, the contractor goes there, the network operator records the splice, the
fibre's two ends and the light measured against that visit (a weak reading does
not pass) and traces the premise back to the exchange, then the contractor takes
the signature and finishes, and the step is done. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_fiber_plant.models import FibreTest, Trace
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.models import WorkOrder

from tests.scenarios.contractor_sign_in import contractor_signed_in
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.portal_link import app_address
from tests.scenarios.test_network_map import OPERATOR, _cable, _end, _point
from tests.scenarios.test_visit_from_project import (
    PLANNER,
    TO_THE_END,
    TO_THE_WORK,
    _contractor_presses,
    _planned_from_project,
    _step_done_by_the_visit,
)

__all__ = ["app_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J49")
def test_the_fibre_of_an_installation_is_spliced_and_measured(
    cast: Cast, database: dict[str, str], app_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    contractor = contractor_signed_in(cast, database, held, key)
    _planned_from_project(cast, held, key, contractor)
    _contractor_presses(cast, held, key, contractor, TO_THE_WORK)
    with cast.acting(*PLANNER) as ctx:
        job = ctx.db.get(WorkOrder, UUID(held.ids["visit"])).public_id

    for name, sort in (
        ("exchange", "building_entry"),
        ("closure", "closure"),
        ("premise", "building_entry"),
    ):
        _point(cast, held, key, name, sort)
    _cable(cast, held, key, "feeder", "exchange", "closure")
    _cable(cast, held, key, "drop", "closure", "premise")
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:splice",
            "splice",
            "splice",
            given={
                "structure_id": held.ids["closure"],
                "left_strand_id": held.ids["feeder_strand"],
                "right_strand_id": held.ids["drop_strand"],
                "loss_db": "0.15",
                "evidence_ref": f"visit:{job}",
                "occurred_at": ctx.now.strftime("%Y-%m-%dT%H:%M"),
            },
        )
    _end(cast, held, key, "home", at="premise", cable="drop")

    for name, power, passed in (("good", "-18", True), ("weak", "-31", False)):
        with cast.acting(*OPERATOR) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "fibre_test",
                given={
                    "end_id": held.ids["home"],
                    "job_ref": job,
                    "wavelength_nm": "1550",
                    "power_dbm": power,
                },
            )
            row = ctx.db.get(FibreTest, UUID(held.ids[name]))
            assert row.passed is passed, f"{power} dBm: passed is {row.passed}"
            assert row.job_ref == job, "the reading is not against the visit"

    # the premise is traced back to the exchange through what was just spliced
    _end(cast, held, key, "head", at="exchange", cable="feeder")
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:trace",
            "trace",
            "strand_trace",
            given={"end_id": held.ids["home"]},
        )
    with cast.acting(*OPERATOR) as ctx:
        found = ctx.db.get(Trace, UUID(held.ids["trace"]))
        assert found.complete, found.found
        assert f"head-{held.run[:8]}" in found.found, found.found

    _contractor_presses(cast, held, key, contractor, TO_THE_END)
    _step_done_by_the_visit(cast, held)
