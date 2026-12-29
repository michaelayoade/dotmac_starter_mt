"""What other modules announce that a request waits for."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions

from dotmac_service_changes.contracts import ServiceChangeStatus
from dotmac_service_changes.models import ServiceChangeRequest

#: Whoever does visits: ``done(db, tenant_id, request_ids)`` gives each one's
#: left-behind device and when its visit was finished.
VISITS_POINT: Final = "service_changes.visits"


def _finished(db: Any, tenant_id: UUID, request_id: UUID) -> datetime:
    """When the visit itself was finished, not when its word arrived; where
    nobody says, the moment it is heard."""
    try:
        entries = active_contributions(VISITS_POINT)
    except ContributionError:
        entries = ()
    for entry in entries:
        found = entry.target.done(db, tenant_id, [request_id])  # type: ignore[attr-defined]
        if request_id in found:
            return found[request_id][1]
    return datetime.now(UTC)


def visit_done(event: Any, db: Any) -> None:
    """A move is completed by its own visit and by no other. Safe to hear
    again."""
    try:
        request_id = UUID(str(event.payload.get("change_request_id")))
    except ValueError:
        return
    mark_visit_done(
        db,
        event.tenant_id,
        request_id,
        str(event.payload.get("old_device") or ""),
        _finished(db, event.tenant_id, request_id),
    )


def mark_visit_done(
    db: Any, tenant_id: UUID, request_id: UUID, old: str, finished: datetime
) -> None:
    row = db.get(ServiceChangeRequest, request_id)
    if (
        row is None
        or row.tenant_id != tenant_id
        or row.requested_offer_reference is not None
        or row.status != ServiceChangeStatus.APPROVED  # only an agreed move
        or row.visit_done_at is not None
    ):
        return
    row.visit_done_at = finished
    row.old_device = old or None
    db.flush()


__all__ = ["VISITS_POINT", "mark_visit_done", "visit_done"]
