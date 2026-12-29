"""A place outside the coverage asks to be built out: the request is written
down and approved, and the planner carries it to a project.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_approvals import DecisionAction, KernelPeople, processes
from dotmac_fiber_plant import approval_link, settings
from dotmac_fiber_plant.contracts import StructureKind
from dotmac_fiber_plant.models import Cable, Change, Design, Structure
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects.models import Project
from dotmac_qualification.models import BuildingRequest
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, seen
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _new_point(
    cast: Cast, held: Held, key: str, name: str, code: str, title: str
) -> None:
    """The network manager writes the point down on the Fibre points page."""
    with cast.acting("area manager", "network_manager") as ctx:
        make(
            ctx,
            held,
            f"{key}:{name}",
            name,
            "fibre_point",
            given={
                "code": code,
                "name": title,
                "kind": next(iter(StructureKind)).value,
                "location_ref": f"place:{code}",
            },
        )


def _built_to_the_request(cast: Cast, held: Held, key: str) -> None:
    """Gap 65. Code: fiber_plant/installs.py (the design, "For" chosen from what
    qualification/build_for.py offers) and definitions.py (the plant change
    built to an issued design)."""
    rights = frozenset(
        {
            "qualification.building_request.read",
            "fiber_plant.fibre_design.read",
            "fiber_plant.fibre_design.change",
            "fiber_plant.plant_change.read",
            "fiber_plant.plant_change.change",
        }
    )
    _new_point(cast, held, key, "point", f"point-{held.run[:6]}", "Made-up point")
    asked = f"building_request:{held.ids['request']}"
    with cast.staff("engineer", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:design",
            "design",
            "fibre_design",
            given={
                "code": f"D-{held.run[:6]}",
                "title": "Made-up street",
                "made_for": asked,
                "route_path": "0.001,0.001;0.002,0.002",
            },
        )
    for step in ("submit", "issue"):
        with cast.staff("engineer", rights) as ctx:
            act(ctx, held, f"{key}:{step}", "design", "fibre_design", step)
    with cast.staff("engineer", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:change",
            "change",
            "plant_change",
            given={
                "asset_kind": "fibre_point",
                "asset_fibre_point": held.ids["point"],
                "operation": "change",
                "design": held.ids["design"],
                "summary": "Built for the request",
                "new_name": "Made-up point, built",
            },
        )
    with cast.staff("engineer", rights) as ctx:
        design = ctx.db.get(Design, UUID(held.ids["design"]))
        change = ctx.db.get(Change, UUID(held.ids["change"]))
        assert design.request_ref == asked, "the design forgot its request"
        assert change.design_id == design.id, "the change is tied to no design"
        # approval is a setting that starts off: the change is applied at once
        assert change.state == "accepted", "the change was not applied"
        built = ctx.db.get(Structure, UUID(held.ids["point"]))
        assert built.name == "Made-up point, built", "the plant is not as built"
    _route_redrawn(cast, held, key, rights)
    _approved_change(cast, held, key, rights)
    _accepted_as_built(cast, held, key, rights)


def _accepted_as_built(
    cast: Cast, held: Held, key: str, rights: frozenset[str]
) -> None:
    """The network manager takes the built cable into the plant from the issued
    design, then withdraws the design: it is built to no more."""
    manager = ("area manager", "network_manager")
    _new_point(cast, held, key, "far", f"far-{held.run[:6]}", "Made-up far point")
    cable = {
        "cable_code": f"C-{held.run[:6]}",
        "cable_name": "Made-up feeder",
        "start": held.ids["point"],
        "end": held.ids["far"],
        "strands": "12",
        "why": "Built as drawn",
    }
    design_id = UUID(held.ids["design2"])
    with cast.acting(*manager) as ctx:
        carry_out(
            ctx,
            Design,
            "accept_as_built",
            design_id,
            key=f"{key}:as-built",
            values=cable,
        )
    with cast.acting(*manager) as ctx:
        made = ctx.db.scalars(
            select(Cable).where(
                Cable.tenant_id == ctx.tenant_id, Cable.code == cable["cable_code"]
            )
        ).one()
        design = ctx.db.get(Design, design_id)
        assert made.strand_count == 12, made.strand_count
        assert design.request_ref == f"building_request:{held.ids['request']}"
        change = ctx.db.scalars(
            select(Change).where(
                Change.tenant_id == ctx.tenant_id, Change.asset_id == made.id
            )
        ).one()
        assert change.design_id == design.id, "the as-built forgot its design"
        shown = seen(ctx, "fibre_design", design.id)
        assert shown is not None and shown["for_ref"], "no request on the design"
        assert seen(ctx, "cable", made.id), "the manager does not see the cable"
    with cast.acting(*manager) as ctx:
        carry_out(ctx, Design, "withdraw", design_id, key=f"{key}:withdraw")
    with cast.acting(*manager) as ctx:
        assert ctx.db.get(Design, design_id).state == "withdrawn"
    with (
        pytest.raises(ActionRefused, match=r"refused\.design_state"),
        cast.acting(*manager) as ctx,
    ):
        carry_out(ctx, Design, "withdraw", design_id, key=f"{key}:withdraw-again")
    with (
        pytest.raises(ActionRefused, match=r"refused\.as_built"),
        cast.acting(*manager) as ctx,
    ):
        carry_out(
            ctx,
            Design,
            "accept_as_built",
            design_id,
            key=f"{key}:as-built-again",
            values={**cable, "cable_code": f"C2-{held.run[:6]}"},
        )


def _route_redrawn(cast: Cast, held: Held, key: str, rights: frozenset[str]) -> None:
    """A new version of the design with another route replaces the issued one."""
    with cast.staff("engineer", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:design2",
            "design2",
            "fibre_design",
            given={
                "code": f"D-{held.run[:6]}",
                "title": "Made-up street",
                "made_for": f"building_request:{held.ids['request']}",
                "route_path": "0.001,0.001;0.003,0.003",
            },
        )
    for step in ("submit", "issue"):
        with cast.staff("engineer", rights) as ctx:
            act(ctx, held, f"{key}:2{step}", "design2", "fibre_design", step)
    with cast.staff("engineer", rights) as ctx:
        old = ctx.db.get(Design, UUID(held.ids["design"]))
        new = ctx.db.get(Design, UUID(held.ids["design2"]))
        assert (old.state, new.state) == ("replaced", "issued")
        assert (old.version, new.version) == (1, 2)
        assert old.route_path != new.route_path, "the earlier route was overwritten"


def _approved_change(cast: Cast, held: Held, key: str, rights: frozenset[str]) -> None:
    """With approval on, the plant changes only when the change is approved."""

    def approval(value: str) -> None:
        with cast.staff("setup", SETUP) as ctx:
            upsert_by_key(
                ctx.db,
                settings.FIBER_DOMAIN,
                settings.CHANGE_APPROVAL.key,
                value,
                tenant_id=ctx.tenant_id,
            )

    def built() -> str:
        with cast.staff("engineer", rights) as ctx:
            return ctx.db.get(Structure, UUID(held.ids["point"])).name

    approver = cast.hired("plant approver", "admin")
    approval("true")
    try:
        with cast.staff("engineer", rights) as ctx:
            make(
                ctx,
                held,
                f"{key}:change2",
                "change2",
                "plant_change",
                given={
                    "asset_kind": "fibre_point",
                    "asset_fibre_point": held.ids["point"],
                    "operation": "change",
                    "design": held.ids["design2"],
                    "summary": "Built to the new route",
                    "new_name": "Made-up point, approved",
                },
            )
        assert built() == "Made-up point, built", "changed before approval"
        with cast.acting("plant approver", "admin") as ctx:
            change = ctx.db.get(Change, UUID(held.ids["change2"]))
            run = processes.get_run(
                ctx.db, tenant_id=ctx.tenant_id, run_id=change.approval_run_id
            )
            approval_link.vote(
                ctx.db,
                tenant_id=ctx.tenant_id,
                change_id=change.id,
                shown=run.shown,
                vote=DecisionAction.APPROVE,
                actor=approver,
                people=KernelPeople(ctx.db, ctx.tenant_id),
            )
        assert built() == "Made-up point, approved", "approved and not applied"
    finally:
        approval("false")


@pytest.mark.journey("J46")
def test_a_build_out_is_asked_and_approved(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    rights = frozenset(
        {
            "qualification.coverage_check.read",
            "qualification.coverage_check.change",
            "qualification.building_request.read",
            "qualification.building_request.change",
            "qualification.building_request.approve",
        }
    )
    with cast.staff("engineer", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:check",
            "check",
            "coverage_check",
            given={"latitude": "1.0", "longitude": "1.0"},
        )
    with cast.staff("engineer", rights) as ctx:
        act(
            ctx,
            held,
            f"{key}:ask",
            "check",
            "coverage_check",
            "ask_to_build",
            values={"notes": "Made-up street, twelve homes"},
        )
        held.ids["request"] = ctx.db.scalar(
            select(BuildingRequest.id).where(
                BuildingRequest.check_id == UUID(str(held.ids["check"]))
            )
        )
    with cast.staff("engineer", rights) as ctx:
        act(ctx, held, f"{key}:approve", "request", "building_request", "approve")
    _built_to_the_request(cast, held, key)
    wish = UUID(str(held.ids["request"]))
    with cast.acting("planner", "planner") as ctx:
        act(
            ctx,
            held,
            f"{key}:carry",
            "request",
            "building_request",
            "carry_to_project",
        )
    with cast.acting("planner", "planner") as ctx:
        made = ctx.db.scalars(
            select(Project.code).where(
                Project.tenant_id == ctx.tenant_id,
                Project.code == f"BR-{wish.hex[:12].upper()}",
            )
        ).all()
        assert len(made) == 1, "the wish has no project"
