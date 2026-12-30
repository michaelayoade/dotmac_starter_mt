"""A fibre is cut: from the fibre's end to the port, the devices and the
customers. A port takes only a fibre end that exists.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_fiber_plant.contracts import (
    RecordTermination,
    RegisterCable,
    RegisterStrand,
    RegisterStructure,
    StructureKind,
)
from dotmac_fiber_plant.service import (
    record_termination,
    register_cable,
    register_strand,
    register_structure,
)
from dotmac_kernel.testing.kind_conformance import World
from dotmac_network_assurance.models import Impact
from dotmac_pon_access.contracts import RegisterPonPort
from dotmac_pon_access.models import PonPort
from dotmac_pon_access.service import PonAccessNotFound, register_pon_port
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


def _fibre(cast: Cast, held: Held) -> str:
    """Two structures, a cable, one strand ending at the second; the end's name."""
    end = f"end-{held.run[:8]}"
    with cast.staff("network", NETWORK) as ctx:
        kind_ = next(iter(StructureKind))
        near, far = (
            register_structure(
                ctx.db,
                tenant_id=ctx.tenant_id,
                command=RegisterStructure(
                    f"{name}-{held.run[:6]}", name, kind_, f"place:{name}"
                ),
            )
            for name in ("near", "far")
        )
        cable = register_cable(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RegisterCable(
                f"cable-{held.run[:6]}", "Feeder", 1, near.id, far.id
            ),
        )
        strand = register_strand(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RegisterStrand(cable.id, 1, "blue"),
        )
        record_termination(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RecordTermination(
                far.id, strand.id, end, None, f"walk:{held.run}", ctx.now
            ),
        )
    return end


@pytest.mark.journey("J30")
def test_a_fibre_cut_reaches_the_customer(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    olt, serial = f"olt-{held.run[:8]}", f"ONT{held.run[:8]}".upper()
    olt_with_ont(cast, held, olt, serial)
    assign(cast, held, serial, service)
    end = _fibre(cast, held)
    with cast.staff("network", NETWORK) as ctx:
        ctx.db.get(PonPort, UUID(held.ids["port"])).fiber_endpoint_ref = end
    with cast.staff("noc", NOC) as ctx:
        make(
            ctx,
            held,
            f"{key}:outage",
            "outage",
            "incident",
            given={"summary": "Fibre cut", "severity": "critical", "affected": end},
        )
    cast.run_job("network_assurance", "name_who_is_hit")
    with cast.staff("noc", NOC) as ctx:
        hit = ctx.db.scalars(
            select(Impact.subject_ref).where(
                Impact.incident_id == UUID(held.ids["outage"])
            )
        ).all()
        assert str(service) in hit, "the customer on the cut fibre is not named"
    # a port takes only a fibre end that exists
    # today nothing refuses it: register_pon_port checks no fibre end
    with cast.staff("network", NETWORK) as ctx, pytest.raises(PonAccessNotFound):
        olt_id = ctx.db.get(PonPort, UUID(held.ids["port"])).olt_id
        register_pon_port(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=RegisterPonPort(olt_id, 1, 2, "0/1/2", 32, "no-such-end"),
        )
