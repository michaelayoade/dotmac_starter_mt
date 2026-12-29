"""Shifts are made from a pattern, one is published and swapped to a colleague,
and somebody else decides the swap. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people.records import RotaShift, RotaSwap
from sqlalchemy import select

from tests.scenarios.hired_staff import HR_OFFICER, employed, own_address
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E63")
def test_a_pattern_is_planned_and_a_shift_swapped(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    for name in ("first", "other"):
        employed(cast, held, key, name)
    every_day = dict.fromkeys(
        ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"),
        "true",
    )
    with cast.acting(*HR_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:pattern",
            "pattern",
            "rota_pattern",
            given={"name": f"Days {held.run[:8]}", "starts": "08:00", "ends": "16:00"}
            | every_day,
        )
    values = {
        "pattern": held.ids["pattern"],
        "first": (today + timedelta(days=1)).isoformat(),
        "last": (today + timedelta(days=3)).isoformat(),
    }
    for again in ("plan", "plan-again"):
        with cast.acting(*HR_OFFICER) as ctx:
            carry_out(
                ctx,
                kind("employee").model,
                "plan_shifts",
                UUID(held.ids["first"]),
                key=f"{key}:{again}",
                values=values,
            )
    with cast.acting(*HR_OFFICER) as ctx:
        shifts = ctx.db.scalars(select(RotaShift).order_by(RotaShift.starts_at)).all()
        assert [s.status for s in shifts] == ["draft"] * 3, "planning twice adds"
        held.ids["shift"] = str(shifts[0].id)
    with cast.acting(*HR_OFFICER) as ctx:
        act(ctx, held, f"{key}:publish", "shift", "rota_shift", "publish")
    with cast.acting(*HR_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:swap",
            "swap",
            "rota_swap",
            given={"shift_id": held.ids["shift"], "to_employee_id": held.ids["other"]},
        )
    with cast.acting(*HR_OFFICER) as ctx:
        act(ctx, held, f"{key}:approve", "swap", "rota_swap", "approve")
    with cast.acting(*HR_OFFICER) as ctx:
        assert ctx.db.get(RotaSwap, UUID(held.ids["swap"])).status == "approved"
        shift = ctx.db.get(RotaShift, UUID(held.ids["shift"]))
        assert str(shift.employee_id) == held.ids["other"], "the shift did not move"
        assert shift.status == "published"
