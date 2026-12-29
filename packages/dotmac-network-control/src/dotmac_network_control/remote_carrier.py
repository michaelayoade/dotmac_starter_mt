"""The network's answer to whoever gives access from outside: wish it on the
device, and say whether the device itself confirmed it."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_kernel.identity import normalize_serial
from dotmac_kernel.module_choice import switched_off
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_control import desired, sending
from dotmac_network_control.models import DeviceAccess

#: The schemas of what orders are sent through, added by network control's own
#: links. Its own is not one: shutting goes on with equipment control off.
SENDS_THROUGH: set[str] = set()


class RemoteCarrier:
    def running(self) -> bool:
        """With equipment control off, access is still shut and never given."""
        return not switched_off("mod_netctrl")

    def wish(
        self,
        db: Session,
        tenant_id: UUID,
        target_ref: str,
        *,
        opened: bool,
        until: datetime,
        actor_ref: str,
        now: datetime,
    ) -> None:
        desired.carry_remote_access(
            db,
            tenant_id=tenant_id,
            device_ref=target_ref,
            opened=opened,
            until=until,
            actor_ref=actor_ref,
            now=now,
        )

    def confirmed(
        self,
        db: Session,
        tenant_id: UUID,
        target_ref: str,
        *,
        opened: bool,
        until: datetime,
    ) -> bool:
        return desired.remote_access_confirmed(
            db, tenant_id=tenant_id, device_ref=target_ref, opened=opened, until=until
        )

    def why_not_shut(self, db: Session, tenant_id: UUID, target_ref: str) -> str:
        rows = db.scalars(
            select(DeviceAccess).where(
                DeviceAccess.tenant_id == tenant_id,
                func.upper(func.trim(DeviceAccess.device_ref))
                == normalize_serial(target_ref),
            )
        )
        return next(filter(None, (sending.refuses_shutting(db, r) for r in rows)), "")

    def sends_through(self) -> frozenset[str]:
        return frozenset(SENDS_THROUGH)
