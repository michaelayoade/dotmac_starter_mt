"""Customer service writes a ticket for a customer; the planner makes a visit
from it and gives it to a technician, who does it; something is left, so the
planner makes a follow-up visit, once; that one is done as well and the ticket
is solved.

The visit carries the customer and the ticket. What is done is read back by
somebody who did not do it. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.kind_conformance import World
from dotmac_ticketing.models import TenantTicket
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import select

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, sees
from tests.scenarios.running import paying_customer
from tests.scenarios.teams import technician_in_a_team

DESK, PLANNER = ("desk", "agent"), ("planner", "planner")
TECHNICIAN = ("technician", "field_technician")
LEAD = ("care lead", "supervisor")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _planned(
    cast: Cast, key: str, visit: UUID, technician: UUID, *, hours: int
) -> None:
    """The planner gives the visit to the technician, ``hours`` from now."""
    start = datetime.now(UTC) + timedelta(hours=hours)
    with cast.acting(*PLANNER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            visit,
            key=f"{key}:plan",
            values={
                "installer": str(technician),
                "scheduled_start": start.isoformat(),
                "scheduled_end": (start + timedelta(hours=1)).isoformat(),
            },
        )


def _done(cast: Cast, key: str, visit: UUID) -> None:
    """The technician does it; the desk reads that it is done, and when."""
    begun = datetime.now(UTC)
    for step in ("start", "complete"):
        with cast.acting(*TECHNICIAN) as ctx:
            carry_out(ctx, WorkOrder, step, visit, key=f"{key}:{step}")
    with cast.acting(*DESK) as ctx:
        sees(ctx, "visit", visit)
        row = ctx.db.get(WorkOrder, visit)
        assert row.status == "completed", row.status
        assert row.completed_at is not None, "the visit has no time of completion"
        assert row.completed_at >= begun, "an older time"


@pytest.mark.journey("J2")
def test_a_ticket_is_visited_and_followed_up(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    technician = technician_in_a_team(cast, held, key, TECHNICIAN[0])
    with cast.acting(*DESK) as ctx:
        party = ctx.db.get(CustomerAccount, UUID(held.ids["customer"])).party_id
        make(
            ctx,
            held,
            f"{key}:ticket",
            "ticket",
            "ticket",
            given={
                "title": "No internet",
                "description": "The light is red",
                "customer": held.ids["customer"],
            },
        )
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "title": "Repair at the house",
                "ticket_id": held.ids["ticket"],
                "warehouse_id": "",
            },
        )
    visit, ticket = UUID(held.ids["visit"]), UUID(held.ids["ticket"])
    with cast.acting(*DESK) as ctx:
        carry_out(ctx, TenantTicket, "take", ticket, key=f"{key}:take")
    with cast.acting(*PLANNER) as ctx:
        row = ctx.db.get(WorkOrder, visit)
        assert row.customer_id == party, "the visit is not for the ticket's customer"
        assert row.ticket_title, "the visit does not say which ticket"
    _planned(cast, f"{key}:first", visit, technician, hours=2)
    with cast.outside("customer", party) as ctx:
        sees(ctx, "visit", visit)
    _done(cast, f"{key}:first", visit)
    with cast.acting(*DESK) as ctx:
        row = ctx.db.get(TenantTicket, ticket)
        assert row.status not in ("resolved", "closed"), "solved by itself"

    said = {"reason": "The cable outside is damaged."}
    left = {"left_to_do": "Replace the outside cable."}
    with cast.acting(*PLANNER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "follow_up",
            visit,
            key=f"{key}:follow",
            values=left,
            **said,
        )
    with cast.acting(*PLANNER) as ctx:
        follow = ctx.db.scalars(
            select(WorkOrder).where(WorkOrder.follows_id == visit)
        ).one()
        assert follow.status == "draft" and follow.installer_id is None
        assert str(follow.ticket_id) == held.ids["ticket"], "the ticket is lost"
        assert follow.customer_id == party
        follow_id = follow.id
    with (
        cast.acting(*PLANNER) as ctx,
        pytest.raises(ConflictError, match="already follows this one"),
    ):
        carry_out(
            ctx,
            WorkOrder,
            "follow_up",
            visit,
            key=f"{key}:twice",
            values=left,
            **said,
        )

    # what was left is done, and only then the ticket is solved
    _planned(cast, f"{key}:second", follow_id, technician, hours=4)
    _done(cast, f"{key}:second", follow_id)
    for step, values in (
        ("comment", {"body": "The cable is replaced.", "tell": ""}),
        ("resolve", {}),
    ):
        with cast.acting(*DESK) as ctx:
            carry_out(
                ctx,
                TenantTicket,
                step,
                ticket,
                key=f"{key}:ticket:{step}",
                values=values,
            )
    with cast.acting(*LEAD) as ctx:
        sees(ctx, "ticket", ticket)
        row = ctx.db.get(TenantTicket, ticket)
        assert row.status == "resolved", row.status
        assert row.resolved_at is not None, "solved and not timed"
