"""An asset is given to a person, who says they have it; they leave, what they
still hold is on the list of things to hand over, and it is taken back.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_assets.models import AssetHandout
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people.handover import HANDOVER_LIST
from sqlalchemy import select

from tests.scenarios.hired_staff import (
    HR_MANAGER,
    employed,
    own_address,
)
from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast, pressable, sees
from tests.scenarios.test_asset import STORES

__all__ = ["own_address"]

# no role both ends an employment and holds assets: only a super administrator
# sees each thing still held by name
SUPER = ("first administrator", "admin")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E42")
def test_an_asset_goes_out_and_comes_back(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    holder = employed(cast, held, key, "employee")
    with cast.acting(*STORES) as ctx:
        day = ctx.now.date().isoformat()
    with cast.acting(*STORES) as ctx:
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Made-up laptop", "serial_number": held.run[:10]},
        )
    with cast.acting(*STORES) as ctx:
        out = {"holder": str(holder), "place": "", "on": day}
        act(ctx, held, f"{key}:out", "asset", "asset", "hand_out", values=out)
    with cast.acting(*STORES) as ctx:
        handout = ctx.db.scalars(
            select(AssetHandout.id).where(
                AssetHandout.tenant_id == ctx.tenant_id,
                AssetHandout.asset_id == UUID(held.ids["asset"]),
            )
        ).one()

    # nobody says "I have it" for the holder, not even who handed it out
    with (
        pytest.raises(
            ConflictError, match=r"Only the person it was given to answers\."
        ),
        cast.acting(*STORES) as ctx,
    ):
        carry_out(ctx, AssetHandout, "received", handout, key=f"{key}:not-mine")
    stranger = cast.person("second stranger")
    with (
        pytest.raises(NotFoundError, match="The record is not there"),
        cast.outside("own", stranger) as ctx,
    ):
        carry_out(ctx, AssetHandout, "received", handout, key=f"{key}:stranger")

    with cast.outside("own", holder) as ctx:
        sees(ctx, "asset_handout", handout)
        carry_out(ctx, AssetHandout, "received", handout, key=f"{key}:received")
    with cast.acting(*STORES) as ctx:
        row = ctx.db.get(AssetHandout, handout, populate_existing=True)
        assert str(row.status) == "received", "the holder's yes is not kept"

    # they leave: what they still hold is listed until it is taken back
    with cast.acting(*HR_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:notice",
            "notice",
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
    owed = f"{held.ids['employee']}:assets:{held.ids['asset']}"
    with cast.acting(*SUPER) as ctx:
        listed = HANDOVER_LIST.reader.records(ctx, [owed])
        assert owed in listed, "a leaver's asset is not listed to hand over"
    with cast.acting(*STORES) as ctx:
        act(ctx, held, f"{key}:back", "asset", "asset", "take_back")
    with cast.acting(*STORES) as ctx:
        left = pressable(ctx, "asset", held.ids["asset"])
        assert "take_back" not in left, "it can be taken back twice"
        assert "hand_out" in left, "it can't go out again"
    with cast.acting(*SUPER) as ctx:
        assert owed not in HANDOVER_LIST.reader.records(ctx, [owed])
