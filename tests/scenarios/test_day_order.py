"""A planner gives a technician two visits today; the company keeps a
technician's day, so the technician puts the second one first, reads the day in
that order, and says when they arrived and left.

No position is read: the presses are the technician's own. Written new, not
run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.day import my_day
from dotmac_work_orders.models import WorkOrder, WorkOrderEvent
from dotmac_work_orders.settings import TECHNICIAN_DAY
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, pressable
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import party_of

PLANNER = ("planner", "planner")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J52")
def test_a_technician_orders_the_day(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    technician = cast.contractor("technician")
    names = ("first", "second")
    for minutes, name in enumerate(names):
        start = datetime.now(UTC) + timedelta(minutes=minutes)
        with cast.acting(*PLANNER) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "visit",
                given={
                    "public_id": f"V-{held.run[:6]}-{name}",
                    "title": f"Repair, {name}",
                    "customer_id": party_of(ctx, held.ids["customer"]),
                    "warehouse_id": "",
                },
            )
        with cast.acting(*PLANNER) as ctx:
            carry_out(
                ctx,
                WorkOrder,
                "plan",
                UUID(held.ids[name]),
                key=f"{key}:{name}:plan",
                values={
                    "installer": str(technician),
                    "scheduled_start": start.isoformat(),
                    "scheduled_end": (start + timedelta(hours=1)).isoformat(),
                },
            )

    def day() -> list[str]:
        with cast.outside("installer", technician) as ctx:
            tables = my_day(ctx, None).tables
            return [row[3] for row in tables[0].rows] if tables else []

    second = UUID(held.ids["second"])
    ids = [f"V-{held.run[:6]}-{name}" for name in names]
    assert day() == [], "a day is kept although the company keeps none"
    with cast.outside("installer", technician) as ctx:
        assert "do_earlier" not in pressable(ctx, "visit", second)
    cast.switch_on(TECHNICIAN_DAY)

    assert day() == ids, day()
    with cast.outside("installer", technician) as ctx:
        carry_out(ctx, WorkOrder, "do_earlier", second, key=f"{key}:earlier")
    assert day() == ids[::-1], day()

    for step in ("accept", "arrived", "start", "left"):
        with cast.outside("installer", technician) as ctx:
            carry_out(ctx, WorkOrder, step, second, key=f"{key}:{step}")
    with cast.acting(*PLANNER) as ctx:
        said = set(
            ctx.db.scalars(
                select(WorkOrderEvent.event).where(
                    WorkOrderEvent.tenant_id == ctx.tenant_id,
                    WorkOrderEvent.work_order_id == second,
                )
            )
        )
        assert {"arrived", "left"} <= said, said
