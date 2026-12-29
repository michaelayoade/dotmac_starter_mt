"""What services told a customer before switching off for an unpaid prepaid
period (``money_flows.stop_told``). Reads only; a service money can't switch
off is owed no notice."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.notice_road import (
    notice_accepted_at,
    notice_state,
    notice_unreached_since,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_services.contracts import ServiceStatus
from dotmac_services.models import ServiceInstance
from dotmac_services.running import kept_on

STOPS_ON_CODE: Final = "services.stops_on"


def will_be_stopped(db: Session, row: ServiceInstance) -> bool:
    """Money can still take it off: it is on, and not one that is kept on."""
    return row.status == ServiceStatus.ACTIVE and not kept_on(db, row)


class _Told:
    def free_from(
        self,
        db: Session,
        tenant_id: UUID,
        service_ref: str,
        *,
        stops_on: date | None,
        since: datetime | None,
        days: int,
        unreached_days: int,
        now: datetime,
    ) -> datetime | None:
        try:
            subscription = UUID(service_ref)
        except ValueError:
            return None
        rows = [
            row
            for row in db.scalars(
                select(ServiceInstance).where(
                    ServiceInstance.tenant_id == tenant_id,
                    ServiceInstance.subscription_id == subscription,
                    ServiceInstance.status == ServiceStatus.ACTIVE,
                )
            )
            if will_be_stopped(db, row)
        ]
        if not rows:
            return now  # nothing is on: an unpaid service must not start
        if stops_on is None:
            return None
        found: list[datetime] = []
        for row in rows:
            key = f"stops_on:{row.id}:{stops_on}"
            handed: Any = None
            if notice_state(db, tenant_id, STOPS_ON_CODE, key) in (
                "accepted",
                "delivered",
            ):
                handed = notice_accepted_at(db, tenant_id, STOPS_ON_CODE, key)
            if handed is not None and handed.tzinfo is None:
                handed = handed.replace(tzinfo=now.tzinfo)
            # handed over before this notice began: stops were off since
            if handed is not None and (since is None or handed >= since):
                found.append(handed + timedelta(days=days))
                continue
            first = (
                notice_unreached_since(
                    db, tenant_id, STOPS_ON_CODE, f"stops_on:{row.id}:", since
                )
                if unreached_days
                else None
            )
            if first is None or first + timedelta(days=unreached_days) > now:
                return None  # one not told: none stops
            found.append(first + timedelta(days=unreached_days))
        return max(found)


TOLD: Final = _Told()

__all__ = ["STOPS_ON_CODE", "TOLD", "will_be_stopped"]
