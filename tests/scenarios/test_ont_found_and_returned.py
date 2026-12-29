"""A device an OLT sees is admitted once, put on a paying customer's service and
later taken back. The OLT reading is handed over as its reader would. Settings
written to the OLT are J25's part (test_not_built). Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_pon_access.found import FoundDevices, admit_found
from dotmac_pon_access.models import FoundOnt, Ont
from dotmac_pon_access.service import PonAccessConflict, take_back_ont
from sqlalchemy import select

from tests.scenarios.equipment import assign, olt_with_ont
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import NETWORK
from tests.scenarios.running import paying_customer


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J25", "J55")
def test_a_found_device_is_admitted_and_returned(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    code, serial = f"olt-{held.run[:8]}", f"SEEN{held.run[:8]}".upper()
    olt_with_ont(cast, held, code)
    with cast.staff("network", NETWORK) as ctx:
        seen = [{"serial": serial, "vendor_id": "huawei", "port": "0/1/1"}]
        for _ in range(2):  # the same reading twice holds it once
            FoundDevices().found(ctx.db, ctx.tenant_id, f"mgmt:{code}", seen, ctx.now)
        row = ctx.db.scalars(
            select(FoundOnt).where(FoundOnt.serial_number == serial)
        ).one()
        wanted = {
            "tenant_id": ctx.tenant_id,
            "found_id": row.id,
            "pon_port_id": UUID(held.ids["port"]),
            "registration_ref": f"walk:{serial}",
            "now": ctx.now,
        }
        held.ids[serial] = str(admit_found(ctx.db, **wanted))
    with (
        cast.staff("network", NETWORK) as ctx,
        pytest.raises(
            PonAccessConflict, match="this device is not waiting to be admitted"
        ),
    ):
        admit_found(ctx.db, **wanted)
    assign(cast, held, serial, service)
    with cast.staff("network", NETWORK) as ctx:
        ont = UUID(held.ids[serial])
        assert ctx.db.get(Ont, ont).service_subject_ref == str(service)
        take_back_ont(
            ctx.db,
            tenant_id=ctx.tenant_id,
            ont_id=ont,
            reason="The service ended",
            actor_ref=ctx.actor_id,
            now=ctx.now,
        )
    with cast.staff("network", NETWORK) as ctx:
        gone = ctx.db.get(Ont, UUID(held.ids[serial]))
        assert gone.service_subject_ref != str(service), "still on the service"
