"""A technician's day: the desk plans two visits for today, the technician sees
both and takes each from accepting to complete, none is left open, and the
planner approves what each one earns.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.models import WorkOrder

from tests.scenarios.journey import Held, Missing, carry_out, gap, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import party_of


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J2", "J52")
def test_a_technicians_day(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    technician = cast.contractor("technician")
    visits = ("morning", "afternoon")
    for hours, name in enumerate(visits):
        start = datetime.now(UTC) + timedelta(hours=3 * hours)
        # typing the amount asks its right (D-1654): the planner, who approves it
        # below, makes the visit
        with cast.acting("planner", "planner") as ctx:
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
                    "earning_currency": "NGN",
                    "earning_amount": "3000.00",
                },
            )
        with cast.acting("planner", "planner") as ctx:
            carry_out(
                ctx,
                WorkOrder,
                "plan",
                UUID(held.ids[name]),
                key=f"{key}:{name}:plan",
                values={
                    "installer": str(technician),
                    "scheduled_start": start.isoformat(),
                    "scheduled_end": (start + timedelta(hours=2)).isoformat(),
                },
            )
    with cast.outside("installer", technician) as ctx:
        for name in visits:
            sees(ctx, "visit", held.ids[name])
    for name in visits:
        for step, values in (
            ("accept", {}),
            ("en_route", {}),
            ("arrived", {}),
            ("start", {}),
            ("sign_off", {"signer": "Made-up Customer", "agrees": "true"}),
            ("complete", {}),
        ):
            with cast.outside("installer", technician) as ctx:
                carry_out(
                    ctx,
                    WorkOrder,
                    step,
                    UUID(held.ids[name]),
                    key=f"{key}:{name}:{step}",
                    values=values,
                )
    with cast.acting("planner", "planner") as ctx:
        for name in visits:
            row = ctx.db.get(WorkOrder, UUID(held.ids[name]))
            assert row.completed_at, f"the {name} visit is left open"
            assert row.arrived_at, f"arrival of the {name} visit is not kept"
    for name in visits:
        with cast.acting("planner", "planner") as ctx:
            carry_out(
                ctx,
                WorkOrder,
                "approve_earning",
                UUID(held.ids[name]),
                key=f"{key}:{name}:earning",
            )
    with cast.acting("planner", "planner") as ctx:
        for name in visits:
            row = ctx.db.get(WorkOrder, UUID(held.ids[name]), populate_existing=True)
            assert row.earning_approved_at, f"the {name} amount is not approved"
    raise Missing(
        "a technician's day, not fully played:\n"
        + gap("work-orders", "the phone app, and work without a connection: later")
    )
