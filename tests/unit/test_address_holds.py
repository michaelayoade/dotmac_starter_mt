"""A device is never given an address somebody else holds."""

from __future__ import annotations

from uuid import uuid4

import pytest
from dotmac_ipam.contracts import ReservationKind, ReserveAddress
from dotmac_ipam.errors import IpamError
from dotmac_ipam.pools import reserve_address

from tests.unit.test_ipam_pools_prefixes_queries import env, seed_pool

__all__ = ["env"]


def test_a_reservation_made_by_hand_is_not_taken_over(env):
    db, tenant = env
    pool = seed_pool(db, tenant, cidr="192.0.2.0/24")
    reserve_address(db, tenant_id=tenant, command=ReserveAddress(pool, "192.0.2.9"))
    with pytest.raises(IpamError, match="already reserved"):
        reserve_address(
            db,
            tenant_id=tenant,
            command=ReserveAddress(
                pool, "192.0.2.9", kind=ReservationKind.DEVICE, device_ref=uuid4()
            ),
        )
