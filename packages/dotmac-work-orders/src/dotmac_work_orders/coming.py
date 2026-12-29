"""What a customer sees of a visit on its way: who comes, and how far it is.
Both are empty until the company switches it on."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.display import load_display
from dotmac_kernel.display import said as said_value
from dotmac_kernel.models import Party
from dotmac_kernel.settings_resolver import resolve_value

from dotmac_work_orders.models import WorkOrder
from dotmac_work_orders.settings import CUSTOMERS_SEE_PROGRESS

#: A person is named only while the visit is still to be done.
_COMING: Final = ("scheduled", "dispatched", "in_progress", "paused")
_STEPS: Final = (
    ("accepted_at", "Accepted"),
    ("en_route_at", "On the way"),
    ("arrived_at", "Arrived"),
    ("started_at", "Started"),
    ("completed_at", "Done"),
)


def _open(db: Any, tenant_id: UUID) -> bool:
    spec = CUSTOMERS_SEE_PROGRESS
    return resolve_value(db, spec.domain, spec.key, tenant_id=tenant_id) is True


def who_comes(db: Any, scope: Any, ids: Sequence[UUID], viewer: Any) -> Any:
    if not _open(db, scope.tenant_id):
        return {}
    rows = db.execute(
        sa.select(WorkOrder.id, Party.display_name)
        .join(Party, Party.id == WorkOrder.installer_id)
        .where(
            WorkOrder.tenant_id == scope.tenant_id,
            WorkOrder.id.in_(ids),
            WorkOrder.status.in_(_COMING),
        )
    )
    return dict(rows.tuples().all())


def progress(db: Any, scope: Any, ids: Sequence[UUID], viewer: Any) -> Any:
    if not _open(db, scope.tenant_id):
        return {}
    shown = load_display(db, scope.tenant_id)
    rows = db.scalars(
        sa.select(WorkOrder).where(
            WorkOrder.tenant_id == scope.tenant_id, WorkOrder.id.in_(ids)
        )
    )
    found = {}
    for row in rows:
        said = [
            f"{word} {said_value(at, shown)}"
            for name, word in _STEPS
            if (at := getattr(row, name)) is not None
        ]
        if said:
            found[row.id] = "; ".join(said)
    return found
