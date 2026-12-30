"""The assets are counted: a list is made, one is marked found and the count is
finished.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_assets.models import AssetCountLine
from dotmac_kernel.lists import SaidRefusal
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, pressable
from tests.scenarios.test_asset import STORES


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E43")
def test_the_assets_are_counted(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Made-up printer", "serial_number": held.run[:10]},
        )
    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:count",
            "count",
            "asset_count",
            given={"title": "Year end", "planned_on": ctx.now.date().isoformat()},
        )
    with cast.acting(*STORES) as ctx:
        act(ctx, held, f"{key}:start", "count", "asset_count", "start")
    with cast.acting(*STORES) as ctx:
        (line,) = ctx.db.scalars(
            select(AssetCountLine).where(
                AssetCountLine.asset_id == UUID(held.ids["asset"])
            )
        ).all()
        held.ids["line"] = str(line.id)
    # a line is still to do
    with (
        cast.acting(*STORES) as ctx,
        pytest.raises(SaidRefusal) as said,
    ):
        act(ctx, held, f"{key}:early", "count", "asset_count", "finish")
    assert said.value.word.default == "Some assets are still to be looked at."
    with cast.acting(*STORES) as ctx:
        act(
            ctx,
            held,
            f"{key}:mark",
            "line",
            "asset_count_line",
            "mark",
            values={"result": "found", "set_note": ""},
        )
    with cast.acting(*STORES) as ctx:
        act(ctx, held, f"{key}:finish", "count", "asset_count", "finish")
    with cast.acting(*STORES) as ctx:
        assert "finish" not in pressable(ctx, "asset_count", held.ids["count"])
