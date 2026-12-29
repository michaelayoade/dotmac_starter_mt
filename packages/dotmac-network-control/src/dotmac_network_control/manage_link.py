"""Managing a device from its own record: how it is reached is written
down. Nothing is sent by this."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_network_control import desired, kinds
from dotmac_network_control.tasks import carrier

#: What a connection must be able to read to reach a device of some kind.
_READS: tuple[str, ...] = (
    "router.row.read.v1",
    "olt.ont.list.v1",
    "device.snmp.read.v1",
    "acs.device.find.v1",
)


class Manage:
    def connections(self, db: Session, tenant_id: UUID) -> list[tuple[str, str]]:
        """The connections that are set up, to choose from."""
        listed = getattr(carrier(), "device_connections", None)
        if listed is None:
            return []
        return [(name, name) for name in listed(db, tenant_id, _READS)]

    def manage(
        self,
        db: Session,
        tenant_id: UUID,
        device_ref: str,
        kind: str,
        connection: str,
        address: str,
    ) -> None:
        if desired.access_id_of(db, tenant_id, device_ref) is not None:
            held = desired._by_ref(db, tenant_id, device_ref)
            # a connection already written down is changed on its own record
            if held is not None and not kinds.of(held.device_type).vacant:
                raise desired.DeviceError("this device has a connection already")
        desired.attach(
            db,
            tenant_id=tenant_id,
            device_ref=device_ref,
            device_type=kind,
            connection=connection,
            address=address,
        )
