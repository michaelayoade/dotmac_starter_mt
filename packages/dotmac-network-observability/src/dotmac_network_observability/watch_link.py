"""Watching a device from its own record."""

from __future__ import annotations

from uuid import UUID, uuid4

from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.identity import normalize_serial
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_network_observability.models import WatchedDevice


class Watch:
    def watch(self, db: Session, tenant_id: UUID, device_ref: str) -> None:
        rows = db.scalars(
            select(WatchedDevice).where(
                WatchedDevice.tenant_id == tenant_id,
                func.upper(func.trim(WatchedDevice.device_ref))
                == normalize_serial(device_ref),
            )
        ).all()
        row = next((r for r in rows if r.device_ref == device_ref), None)
        if row is None and len(rows) > 1:
            raise ConflictError(
                "More than one watched device differs from this name only in capitals.",
                code="blocked",
            )
        row = row or (rows[0] if rows else None)
        if row is None:
            row = WatchedDevice(
                id=uuid4(),
                tenant_id=tenant_id,
                device_ref=device_ref,
                interfaces="",
            )
            db.add(row)
        row.watched = True
        db.flush()
