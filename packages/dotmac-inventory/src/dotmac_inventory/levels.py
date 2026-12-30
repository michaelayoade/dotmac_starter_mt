"""Which stock levels are low, kept on each level so that a list can show them."""

from __future__ import annotations

import sys
from datetime import UTC, date, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_day
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.free import free_stock
from dotmac_inventory.models import StockLevel


def check_levels(db: Session, tenant_id: UUID, today: date) -> list[StockLevel]:
    """Mark the levels that are low. ``low_since`` stays until the level is
    solved, so one shortage keeps one date."""
    low: list[StockLevel] = []
    for level in db.scalars(
        select(StockLevel).where(StockLevel.tenant_id == tenant_id)
    ):
        short = (
            free_stock(db, tenant_id, level.item, level.warehouse) <= level.reorder_at
        )
        if short != level.low:
            level.low = short
            level.low_since = today if short else None
        if short:
            low.append(level)
    db.flush()
    return low


def levels_job(db: Session, scope: Any, run_context: Any) -> Any:
    today = company_day(db, scope.tenant_id, datetime.now(UTC))
    low = check_levels(db, scope.tenant_id, today)
    # The outcome class belongs to the runner, which a module never imports.
    runner = sys.modules[type(run_context).__module__]
    return runner.JobOutcome(detail="checked", counters={"low": len(low)})


__all__ = ["check_levels", "levels_job"]
