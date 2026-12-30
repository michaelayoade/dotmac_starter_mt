"""An ONT that stays the company's is recorded, given to a customer's service
and, when the service ends, is on the list of what has to come back. It is taken
off the service, received back and its record retired; the record stays.

Every record of the device is made on its page by the network operator. The
customer and their subscription are the walks' kit. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.kind_conformance import World
from dotmac_pon_access import service as pon
from dotmac_pon_access.contracts import Owner
from dotmac_pon_access.models import Ont

from tests.scenarios.first_device import ends_the_service, gives
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.service_of import make_service

OPERATOR = ("network operator", "network_operator")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J25", "J51", "J55")
def test_a_lent_ont_is_asked_back_when_the_service_ends(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    serial = f"ONT{held.run[:8]}".upper()
    invoiced(cast, held, key, "prepaid", charged=False)
    service = make_service(cast, held, key)

    for name, code, given in (
        (
            "olt",
            "olt",
            {
                "code": f"olt-{held.run[:8]}",
                "name": "Made-up OLT",
                "management_ref": f"mgmt-{held.run[:8]}",
                "vendor_family": "Made",
            },
        ),
        (
            "port",
            "pon_port",
            {"slot": "1", "port": "1", "label": "0/1/1", "capacity": "32"},
        ),
        (
            "device",
            "customer_device",
            {
                "device_kind": "ont",
                "serial_number": serial,
                "vendor_family": "Made",
                "registration_ref": "1",
            },
        ),
    ):
        if name == "port":
            given["olt_id"] = held.ids["olt"]
        if name == "device":
            given["pon_port_id"] = held.ids["port"]
        with cast.acting(*OPERATOR) as ctx:
            make(ctx, held, f"{key}:{name}", name, code, given=given)

    def device() -> Ont:
        with cast.acting(*OPERATOR) as ctx:
            row = ctx.db.get(Ont, UUID(held.ids["device"]))
            assert pon.whose(ctx.db, ctx.tenant_id, serial) is Owner.LENT
            ctx.db.expunge(row)
            return row

    assert device().due_back_since is None
    gives(cast, held, key, service, serial)
    assert device().service_subject_ref == str(service)
    assert device().due_back_since is None, "asked back while the service runs"
    ends_the_service(cast, held, key, service)
    after = device()
    assert after.due_back_since is not None, "not asked back"
    assert after.due_back_from == str(service)

    def press(action: str, step: str, **values: str) -> None:
        with cast.acting(*OPERATOR) as ctx:
            carry_out(
                ctx,
                Ont,
                action,
                UUID(held.ids["device"]),
                key=f"{key}:{step}",
                values=values,
            )

    with pytest.raises(ActionRefused, match=r"refused\.still_with"):
        press("retire", "retire-on-service", why="Old model")
    press("take_off", "take-off", why="The customer left")
    assert device().service_subject_ref is None, "still on the service"
    with pytest.raises(ActionRefused, match=r"refused\.still_owed"):
        press("retire", "retire-owed", why="Old model")
    press("receive_back", "receive")
    assert device().due_back_since is None, "still asked back though it is here"
    press("retire", "retire", why="Old model")
    gone = device()
    assert gone.retired_on is not None and str(gone.state) == "retired", gone.state
    assert gone.serial_number == serial, "the record is gone"
