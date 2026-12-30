"""The leads list says who else is reached at a lead's address (D-2460). Written
new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.testing.kind_conformance import World
from dotmac_sales.models import Lead

from tests.scenarios.ad_to_sale import lead_of
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast

SELLER = ("the seller", "sales")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_two_leads_at_one_address_name_each_other(cast: Cast) -> None:
    held = Held()
    address = f"shared-{held.run[:8]}@example.com"
    leads: dict[str, UUID] = {}
    for name in ("Walk First", "Walk Second"):
        with cast.acting(*SELLER) as ctx:
            make(
                ctx,
                held,
                f"walk:{held.run}:{name}",
                "enquiry",
                "lead_enquiry",
                given={
                    "name": name,
                    "phone": "",
                    "email": address,
                    "source_kind": "phone",
                    "source_ref": "",
                    "conversation_ref": "",
                },
            )
            leads[name] = lead_of(ctx, held)[0]
        held.ids.pop("enquiry")

    with cast.acting(*SELLER) as ctx:
        people = {ctx.db.get(Lead, one).party_id for one in leads.values()}
        data = next(d for d in installed_datasets() if d.code == "sales.lead")
        viewer = Viewer(UUID(ctx.actor_id), ctx.can, ctx.audience, db=ctx.db)
        query = DatasetQuery(
            viewer,
            (data.key, "maybe_same"),
            {},
            None,
            5,
            ids=tuple(str(one) for one in leads.values()),
            road=Use.LIST,
        )
        page = data.reader.page(ctx.db, TenantScope(ctx.tenant_id), query)
        told = {str(row[data.key]): row["maybe_same"] for row in page.rows}
    assert len(people) == 2, "one person made both leads: nothing to compare"
    assert told[str(leads["Walk First"])] == "Walk Second"
    assert told[str(leads["Walk Second"])] == "Walk First"
