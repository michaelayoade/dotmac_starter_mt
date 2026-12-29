"""What other modules announce that concerns a customer's device."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from sqlalchemy import select

from dotmac_pon_access import service
from dotmac_pon_access.contracts import OntState
from dotmac_pon_access.models import Ont

#: A device in one of these is out at the customer.
OUT_STATES: Final = (
    OntState.ASSIGNED.value,
    OntState.COMMISSIONED.value,
    OntState.SUSPENDED.value,
)


def service_status(event: Any, db: Any) -> None:
    """A service that ended leaves its devices out, from now until each is
    received back. Safe to hear again."""
    if event.payload.get("status") != "terminated":
        return
    ref = str(event.payload.get("service_id") or "")
    if ref:
        mark_service_ended(db, event.tenant_id, ref)


def mark_service_ended(db: Any, tenant_id: UUID, ref: str) -> None:
    for row in db.scalars(
        select(Ont).where(
            Ont.tenant_id == tenant_id,
            Ont.service_subject_ref == ref,
            Ont.state.in_(OUT_STATES),
            Ont.service_ended_at.is_(None),
        )
    ):
        row.service_ended_at = datetime.now(UTC)
        service.owed_back(db, row, ref, row.service_ended_at)
    db.flush()
