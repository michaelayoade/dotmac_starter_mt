"""A router upstream of an OLT is down: the customers behind the OLT are named.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance.models import Impact
from dotmac_network_topology.contracts import DeclareLink, LinkKind
from dotmac_network_topology.service import declare_link
from sqlalchemy import select

from tests.scenarios.equipment import assign, olt_with_ont
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import NETWORK, NOC
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J29")
def test_a_router_down_names_who_is_behind(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    olt, router = f"olt-{held.run[:8]}", f"router-{held.run[:8]}"
    serial = f"ONT{held.run[:8]}".upper()
    olt_with_ont(cast, held, olt, serial)
    assign(cast, held, serial, service)
    with cast.staff("network", NETWORK) as ctx:
        declare_link(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=DeclareLink(
                router, olt, LinkKind.PHYSICAL, f"walk:{held.run}", "directed"
            ),
        )
    with cast.staff("noc", NOC) as ctx:
        make(
            ctx,
            held,
            f"{key}:outage",
            "outage",
            "incident",
            given={
                "summary": "Router down",
                "severity": "critical",
                "affected": router,
            },
        )
    cast.run_job("network_assurance", "name_who_is_hit")
    with cast.staff("noc", NOC) as ctx:
        hit = ctx.db.scalars(
            select(Impact.subject_ref).where(
                Impact.incident_id == UUID(held.ids["outage"])
            )
        ).all()
        assert str(service) in hit, "the customer behind the router is not named"
