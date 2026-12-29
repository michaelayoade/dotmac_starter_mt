"""Giving a network device its address from the device's own record: held
for that device, so it is never given to anybody else."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_ipam import pools
from dotmac_ipam.contracts import ReservationKind, ReserveAddress
from dotmac_ipam.errors import IpamError
from dotmac_ipam.models import IpPool


class DeviceAddresses:
    def ranges(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        rows = db.execute(
            select(IpPool.id, IpPool.name)
            .where(
                IpPool.tenant_id == tenant_id,
                IpPool.is_active.is_(True),
                IpPool.ip_version == "ipv4",
            )
            .order_by(IpPool.name)
        )
        return [(str(found), name) for found, name in rows]

    def give(
        self,
        db: Session,
        tenant_id: UUID,
        device_id: UUID,
        range_id: UUID,
        address: str,
    ) -> None:
        try:
            pools.reserve_address(
                db,
                tenant_id=tenant_id,
                command=ReserveAddress(
                    pool_id=range_id,
                    address=address,
                    kind=ReservationKind.DEVICE,
                    device_ref=device_id,
                ),
            )
        except IpamError as exc:
            raise ValueError(str(exc)) from None
