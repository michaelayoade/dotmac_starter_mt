"""Somebody is taken on with an emergency contact and moved to another job title;
they give their own notice, the desk takes it back, a notice is entered again
and the employment ends on it. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.datasets import OWN
from dotmac_kernel.doctype_resource import create_own
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.hired_staff import HR_MANAGER, employed, own_address
from tests.scenarios.journey import Held, act, asked_in_new, kind, make
from tests.scenarios.people import Cast, pressable

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E45", "E49", "J68")
def test_a_person_joins_and_leaves(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker = employed(cast, held, key, "employee", who="second worker")
    with cast.acting(*HR_MANAGER) as ctx:
        day = ctx.now.date().isoformat()
    with cast.acting(*HR_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:kin",
            "kin",
            "dependant",
            given={
                "employee_id": held.ids["employee"],
                "name": "Made-up Kin",
                "relation": "sibling",
                "emergency_contact": "true",
            },
        )

    # moved to another job title: planned, and applied by the day's job
    with cast.acting(*HR_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:title",
            "title",
            "job_title",
            given={"code": f"walk-{held.run[:8]}", "name": "Walker"},
        )
        make(
            ctx,
            held,
            f"{key}:move",
            "move",
            "staff_change",
            given={
                "employee_id": held.ids["employee"],
                "from_day": day,
                "designation_id": held.ids["title"],
                "department_id": "",
                "grade_id": "",
                "note": "",
            },
        )
    cast.run_job("people", "people_leavers")
    with cast.acting(*HR_MANAGER) as ctx:
        moved = ctx.db.get(
            kind("employee").model,
            UUID(held.ids["employee"]),
            populate_existing=True,
        )
        assert str(moved.designation_id) == held.ids["title"], "not moved"

    # their own notice, from their own pages; somebody else has none to give
    said = {"last_day": day, "why_shorter": "Agreed"}
    with (
        cast.outside(OWN, cast.person("third worker")) as ctx,
        pytest.raises(ActionNotFound),
    ):
        create_own(ctx, kind("leaving_notice"), said, f"{key}:not-theirs")
    with cast.outside(OWN, worker) as ctx:
        own = create_own(ctx, kind("leaving_notice"), said, f"{key}:own")
        held.ids["first"] = str(own)

    def saved_for_leaver(name: str) -> None:
        with cast.acting(*HR_MANAGER) as ctx:
            assert asked_in_new(ctx, "leaving_notice") == {
                "employee_id",
                "giver",
                "leaving_how",
                "notice_day",
                "final_day_said",
                "shorter_because",
            }
            row = ctx.db.get(kind("leaving_notice").model, UUID(held.ids[name]))
            assert str(row.employee_id) == held.ids["employee"]

    def notice(name: str) -> None:
        with cast.acting(*HR_MANAGER) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "leaving_notice",
                given={
                    "employee_id": held.ids["employee"],
                    "giver": "person",
                    "leaving_how": "resigned",
                    "notice_day": day,
                    "final_day_said": day,
                    "shorter_because": "Agreed",
                },
            )

    with cast.acting(*HR_MANAGER) as ctx:
        act(ctx, held, f"{key}:back", "first", "leaving_notice", "withdraw")
    notice("notice")
    saved_for_leaver("notice")
    with cast.acting(*HR_MANAGER) as ctx:
        ending = {"last_day": day, "how": "resigned", "why": ""}
        act(
            ctx,
            held,
            f"{key}:end",
            "employee",
            "employee",
            "end_employment",
            values=ending,
        )
    with (
        pytest.raises(SaidRefusal) as said,
        cast.acting(*HR_MANAGER) as ctx,
    ):
        act(
            ctx,
            held,
            f"{key}:end:twice",
            "employee",
            "employee",
            "end_employment",
            values=ending,
        )
    assert said.value.word.default == "This employment has already ended."
    with cast.acting(*HR_MANAGER) as ctx:
        left = pressable(ctx, "employee", held.ids["employee"])
        assert "rehire" in left, "cannot be taken on again"
        row = ctx.db.get(
            kind("leaving_notice").model,
            UUID(held.ids["notice"]),
            populate_existing=True,
        )
        assert row.taken_on is not None, "the notice still stands"
