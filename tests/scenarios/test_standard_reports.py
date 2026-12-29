"""Somebody who may see everything runs every ready report the modules offer:
business reports, pay, stock and the figures behind the dashboards.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.figures import reports_for, run_report
from dotmac_sales.public_intake import LEAD_HAND_IN

from tests.scenarios.books import open_books
from tests.scenarios.journey import Held, Missing, gap
from tests.scenarios.people import Cast
from tests.scenarios.roles import (
    OPEN_CUSTOMER,
    RECEIVE_STOCK,
    SETUP,
    STOCK_SETUP,
    of,
)
from tests.scenarios.selling import _customer
from tests.scenarios.test_equipment_is_installed import _receive, _stock_setup


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


#: No one role of the pack reads every ready report; the administrator does.
READER = ("first administrator", "staff")


def _counts(cast: Cast) -> dict[str, int]:
    """How many records two ready reports count now."""
    with cast.acting(*READER) as ctx:
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        return {
            item.code: run_report(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                viewer=viewer,
                shape=item.shape,
                now=datetime.now(UTC),
            ).record_count
            for item in reports_for(viewer)
            if item.code in ("sales.leads_by_source", "customers.by_status")
        }


@pytest.mark.journey("J66")
@pytest.mark.journey("J65")
@pytest.mark.journey("E73", part=True)
def test_every_ready_report_runs(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP | of(STOCK_SETUP)) as ctx:
        _stock_setup(ctx, held, f"{key}:stock")
    with cast.staff("store", of(RECEIVE_STOCK)) as ctx:
        _receive(ctx, held, f"{key}:receive")
    # what the leads and customers reports say before anything more is made
    before = _counts(cast)
    for n in ("one", "two"):
        with cast.staff("form", frozenset()) as ctx:
            LEAD_HAND_IN.take(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor=UUID(ctx.actor_id),
                submission_id=uuid4(),
                form_name="contact",
                answers={
                    "name": f"Walk {n}",
                    "email": f"{n}-{held.run[:8]}@example.com",
                    "message": "Internet",
                },
                consent="Yes, write to me",
                received_at=ctx.now,
            )
    with cast.staff("front", of(OPEN_CUSTOMER)) as ctx:
        _customer(ctx, held, f"{key}:customer")
    after = _counts(cast)
    more = {code: after[code] - before[code] for code in after}
    assert more == {"sales.leads_by_source": 2, "customers.by_status": 1}, more

    with cast.acting(*READER) as ctx:
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        offered = reports_for(viewer)
        codes = {item.code for item in offered}
        for wanted in ("payroll.by_component", "inventory.value_on_day"):
            assert wanted in codes, f"{wanted} is not offered"
        for item in offered:
            figures = run_report(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                viewer=viewer,
                shape=item.shape,
                now=datetime.now(UTC),
            )
            if item.code == "inventory.value_on_day":
                # two received at 50.00 each
                said = {cell for row in figures.totals for cell in row}
                assert said & {"100", "100.00", "100.000000"}, figures.totals
    raise Missing(
        "the ready reports, not fully played:\n"
        + "\n".join(
            (
                gap(
                    "reporting",
                    "stock value, the count of leads and of customers are checked "
                    "against made records; the other ready reports only answer",
                ),
                gap("analytics", "AI insights come from stage 5"),
            )
        )
    )
