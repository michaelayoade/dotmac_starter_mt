"""A shift is planned, published to the person and then cancelled.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.hired_staff import HR_OFFICER, employed, own_address
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, pressable

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E63")
def test_a_shift_is_published_and_cancelled(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    employed(cast, held, key, "employee")
    with cast.acting(*HR_OFFICER) as ctx:
        starts = ctx.now + timedelta(days=1)
        make(
            ctx,
            held,
            f"{key}:shift",
            "shift",
            "rota_shift",
            given={
                "employee_id": held.ids["employee"],
                "starts_at": starts.strftime("%Y-%m-%dT%H:%M"),
                "ends_at": (starts + timedelta(hours=8)).strftime("%Y-%m-%dT%H:%M"),
            },
        )
    with cast.acting(*HR_OFFICER) as ctx:
        act(ctx, held, f"{key}:publish", "shift", "rota_shift", "publish")
    with cast.acting(*HR_OFFICER) as ctx:
        assert "publish" not in pressable(ctx, "rota_shift", held.ids["shift"])
        act(
            ctx,
            held,
            f"{key}:cancel",
            "shift",
            "rota_shift",
            "cancel",
            values={"why": "Not needed"},
        )
    with cast.acting(*HR_OFFICER) as ctx:
        assert "cancel" not in pressable(ctx, "rota_shift", held.ids["shift"])
