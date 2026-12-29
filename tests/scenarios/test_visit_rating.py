"""A finished visit's customer is asked to rate it, only where switched on, once,
and with no person named. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.commands import tenant_session
from dotmac_kernel.testing.kind_conformance import World
from dotmac_surveys.contracts import RatingSubject
from dotmac_surveys.limits import RATING_AFTER_VISIT
from dotmac_surveys.rating_reads import rating_for
from dotmac_surveys.sending import visit_done
from dotmac_work_orders.models import WorkOrder

from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.running import paying_customer
from tests.scenarios.selling import party_of
from tests.scenarios.teams import technician_in_a_team


def _next_week(ctx: object) -> str:
    """A planned start still ahead, whatever day the walk runs."""
    day = (ctx.now + timedelta(days=7)).date()  # type: ignore[attr-defined]
    return f"{day.isoformat()}T09:00:00+00:00"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _finished(cast: Cast, visit: UUID) -> None:
    with tenant_session(cast.engine, cast.organisation) as db:
        visit_done(
            SimpleNamespace(
                tenant_id=cast.organisation, payload={"visit_id": str(visit)}
            ),
            db,
        )


def _asked(cast: Cast, visit: UUID):  # type: ignore[no-untyped-def]
    with tenant_session(cast.engine, cast.organisation) as db:
        return rating_for(
            db,
            scope=TenantScope(cast.organisation),
            subject=RatingSubject("visit", str(visit)),
        )


@pytest.mark.journey("J48", part=True)
def test_the_customer_is_asked_to_rate_a_finished_visit(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    paying_customer(cast, held, key)
    technician = technician_in_a_team(cast, held, key)
    with cast.acting("planner", "planner") as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={
                "title": "Made-up repair",
                "customer_id": party_of(ctx, held.ids["customer"]),
                "warehouse_id": "",
            },
        )
    visit = UUID(held.ids["visit"])
    with cast.acting("planner", "planner") as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            visit,
            key=f"{key}:plan",
            values={
                "installer": str(technician),
                "scheduled_start": _next_week(ctx),
            },
        )
        for step in ("start", "complete"):
            carry_out(ctx, WorkOrder, step, visit, key=f"{key}:{step}")

    _finished(cast, visit)
    assert _asked(cast, visit) is None, "asked while switched off"
    cast.switch_on(RATING_AFTER_VISIT)
    _finished(cast, visit)
    first = _asked(cast, visit)
    assert first is not None, "the customer is not asked"
    _finished(cast, visit)
    again = _asked(cast, visit)
    assert again is not None and again.cycle_key == first.cycle_key
