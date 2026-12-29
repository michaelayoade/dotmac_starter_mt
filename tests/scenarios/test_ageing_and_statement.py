"""What a customer owes shows by age, to a hired head of finance.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.access import Viewer
from dotmac_reporting.figures import reports_for, run_report

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E15")
def test_what_is_owed_shows_by_age(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    with cast.acting("report reader", "head_of_finance") as ctx:
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        offered = {item.code: item for item in reports_for(viewer)}
        figures = run_report(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            viewer=viewer,
            shape=offered["billing.customer_ageing"].shape,
            now=datetime.now(UTC),
        )
        assert TOTAL.rstrip("0") in str(figures), "the debt is not in the ageing"
