"""A customer is found by the login of their service, by who may read logins and
by nobody else; by the address the service has, now and on a day; and by the
serial number of their device.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_customers.lists import LIST_SPEC
from dotmac_customers.presentation import LIST_DEFINITION
from dotmac_ipam.contracts import AssignAddress
from dotmac_ipam.service import assign_address
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.equipment import assign, olt_with_ont, sends_to
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import FRONT, NETWORK
from tests.scenarios.running import paying_customer
from tests.scenarios.test_ip_addresses import OPERATOR, _range


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _search(ctx: ListContext, words: str) -> set[str]:
    query = LIST_DEFINITION.build_query(search=words, filters={})
    return {str(row["id"]) for row in LIST_SPEC.reader.page(ctx, query)}


@pytest.mark.journey("J15")
def test_a_customer_is_found_by_their_login(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    service = paying_customer(cast, held, key)
    sends_to(cast, held, key, "radius-1")
    login = f"walk-{held.run[:8]}"
    with cast.staff("network", NETWORK) as ctx:
        make(
            ctx,
            held,
            f"{key}:login",
            "login",
            "access_login",
            given={"service_ref": str(service), "username": login},
        )
    with cast.staff("second desk", FRONT | {"network_access.login.read"}) as ctx:
        assert held.ids["customer"] in _search(ctx, login), "not found by login"
    with cast.staff("second front", FRONT) as ctx:
        assert held.ids["customer"] not in _search(ctx, login), (
            "found by a login they may not read"
        )

    # by the address their service has, now and on a given day
    with cast.acting(*OPERATOR) as ctx:
        make(
            ctx,
            held,
            f"{key}:site",
            "site",
            "network_site",
            given={
                "code": f"s-{held.run[:8]}",
                "name": "Made-up mast",
                "site_kind": "pop",
            },
        )
    _range(cast, held, "v4", "198.51.100.0/28", "ipv4")
    with cast.acting(*OPERATOR) as ctx:
        assign_address(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=AssignAddress(
                "198.51.100.5",
                UUID(held.ids["subscription"]),
                UUID(held.ids["customer"]),
                pool_id=UUID(held.ids["v4"]),
            ),
        )
        today = ctx.now.date().isoformat()
    with cast.staff("third desk", FRONT | {"ipam.ip_address.read"}) as ctx:
        for words in ("198.51.100.5", f"198.51.100.5 {today}"):
            assert held.ids["customer"] in _search(ctx, words), words

    # by the serial number of the device they have
    serial = f"ONT{held.run[:8]}".upper()
    olt_with_ont(cast, held, f"olt-{held.run[:8]}", serial)
    assign(cast, held, serial, service)
    with cast.staff("fourth desk", FRONT | {"pon_access.customer_device.read"}) as ctx:
        assert held.ids["customer"] in _search(ctx, serial), "not found by serial"
