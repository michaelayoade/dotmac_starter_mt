"""Whether the order a visit was sold on waits for money. Whoever keeps orders
answers; nobody answering means not held."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import ContributionError, active_contributions

#: ``target(db, tenant_id, line_id) -> bool``.
ORDER_HELD_POINT: Final = "work_orders.order_held"
HELD_WHY: Final = "The order waits for payment."


def order_held(db: Any, tenant_id: UUID, line_id: UUID | None) -> bool:
    if line_id is None:
        return False
    try:
        entries = active_contributions(ORDER_HELD_POINT)
    except ContributionError:
        return False
    return any(
        entry.target(db, tenant_id, line_id)  # type: ignore[attr-defined]
        for entry in entries
    )


__all__ = ["HELD_WHY", "ORDER_HELD_POINT", "order_held"]
