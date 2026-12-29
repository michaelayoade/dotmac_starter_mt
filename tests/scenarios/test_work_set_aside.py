"""A person sets an item of their work list aside until a later day, sees it in
what was set aside, and brings it back. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.waiting import MINE
from dotmac_staff_workspace.work_list import ACTIONS, ASIDE, _all

from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SALES


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J75")
def test_an_item_is_set_aside_and_brought_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    rights = SALES | {"sales.lead.take"}
    with cast.staff("sales", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:lead",
            "lead",
            "lead",
            given={"title": f"Made-up enquiry {held.run[:6]}", "owner_id": ""},
        )
        act(ctx, held, f"{key}:take", "lead", "lead", "take")
    lead = held.ids["lead"]
    later, back = (
        next(a for a in ACTIONS if a.code == c)
        for c in (
            "later",
            "bring_back",
        )
    )

    def ids(ctx, view: str) -> list[str]:  # type: ignore[no-untyped-def]
        return [row["id"] for row in _all(ctx, view) if lead in row["id"]]

    with cast.staff("sales", rights) as ctx:
        (item,) = ids(ctx, MINE)
        until = (ctx.now + timedelta(days=3)).date().isoformat()
        later.command(ctx, item, {"until": until}, None)
    with cast.staff("sales", rights) as ctx:
        assert not ids(ctx, MINE), "set aside and still in the list"
        assert ids(ctx, ASIDE) == [item]
        back.command(ctx, item, {}, None)
    with cast.staff("sales", rights) as ctx:
        assert ids(ctx, MINE) == [item]
