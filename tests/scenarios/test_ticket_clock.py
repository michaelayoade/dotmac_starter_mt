"""A ticket's deadlines: hours are set on the category, the clock runs on each
ticket raised in it, is met by the one solved and marked late on the one left.

The passing of days is stood in: the run is the deadline job's own
(`due.run_due`), told a later moment. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_response_obligations import ClockStatus, clock_select
from dotmac_support_flows.due import run_due
from dotmac_support_flows.setup_state import INSTALLED
from dotmac_support_flows.ticket_flow import FlowConfig
from dotmac_ticketing.models import TenantTicket, TicketCategory

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _clock(ctx, ticket: str):  # type: ignore[no-untyped-def]
    """The newest solution clock of one ticket."""
    clocks = clock_select(FlowConfig().subject_type).subquery()
    return ctx.db.execute(
        clocks.select().where(
            clocks.c.tenant_id == ctx.tenant_id,
            clocks.c.subject_reference == ticket,
        )
    ).one()


@pytest.mark.journey("J1")
def test_a_tickets_clock_is_met_or_late(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting("supervisor", "supervisor") as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "ticket_category",
            given={"code": f"fault-{held.run[:8]}", "name": "Made-up line fault"},
        )
        carry_out(
            ctx,
            TicketCategory,
            "set_hours",
            UUID(held.ids["category"]),
            key=f"{key}:hours",
            values={
                "from_day": ctx.now.date().isoformat(),
                "priority": "",
                "response_hours": "4",
                "resolution_hours": "24",
            },
        )
    for name in ("solved", "left"):
        with cast.acting("supervisor", "supervisor") as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "ticket",
                given={
                    "title": "No service",
                    "description": "Line down",
                    "category_id": held.ids["category"],
                },
            )
    with cast.acting("supervisor", "supervisor") as ctx:
        for name in ("solved", "left"):
            clock = _clock(ctx, held.ids[name])
            assert clock.status == ClockStatus.RUNNING, f"{name}: no clock runs"
            assert clock.target_seconds == 24 * 3600, "not the category's hours"
    for action in ("take", "await_customer", "resolve"):
        with cast.acting("supervisor", "supervisor") as ctx:
            carry_out(
                ctx,
                TenantTicket,
                action,
                UUID(held.ids["solved"]),
                key=f"{key}:{action}",
                values=(
                    {"status_reason": "awaiting_customer_reply"}
                    if action == "await_customer"
                    else {}
                ),
            )
        if action == "await_customer":
            with cast.acting("supervisor", "supervisor") as ctx:
                waiting = _clock(ctx, held.ids["solved"])
                assert waiting.status == ClockStatus.PAUSED, "a wait counts as ours"
    # ten days on, whatever hours the company works
    with cast.acting("supervisor", "supervisor") as ctx:
        run_due(
            INSTALLED[0],
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            now=ctx.now + timedelta(days=10),
        )
    with cast.acting("supervisor", "supervisor") as ctx:
        solved = _clock(ctx, held.ids["solved"])
        assert solved.status == ClockStatus.MET, solved.status
        assert solved.breached_at is None
        left = _clock(ctx, held.ids["left"])
        assert left.breached_at is not None, "the one left is not marked late"
