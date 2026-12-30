"""What a report holds stands under "My team" on the manager's own page
(D-1455). Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.models import Lead
from dotmac_staff_workspace.work_list import LIST

from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held, make
from tests.scenarios.live_page import as_page
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_my_team_holds_a_reports_lead(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    member = reporting_line(cast, held, key, ("member", "sales"), ("boss", "admin"))[
        "member"
    ]
    with cast.acting("member", "sales") as ctx:
        make(
            ctx,
            held,
            f"{key}:lead",
            "lead",
            "lead",
            given={"title": f"Made-up enquiry {held.run[:6]}", "owner_id": ""},
        )
        ctx.db.get(Lead, UUID(held.ids["lead"])).owner_id = member
        ctx.db.flush()
    with cast.acting("boss", "admin") as ctx:
        row = f"sales.leads:{held.ids['lead']}"
        assert row in LIST.reader.records(as_page(ctx, LIST), [row])
