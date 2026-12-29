"""Stock another application keeps, read through the integrator.

An application that receives it declares a flow whose ``apply`` is ``take``, and
says which of its connections are current (``SOURCES_POINT``). The
rows are its own read-only copy (``OtherStock``): never this application's items,
balances or serials, so no movement can name them. Nothing here imports the
integrator.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit_record import write_fields
from dotmac_kernel.contributions import (
    ContributionError,
    Partner,
    active_contributions,
)
from sqlalchemy import select

from dotmac_inventory.models import OtherStock, OtherStockRow

#: ``Partner``s whose target has ``current(db, tenant_id)``: the connections
#: whose stock is current. None added: nothing is current.
SOURCES_POINT: Final = "inventory.other_stock_sources"

_SIZES: Final = (
    ("sku", 80),
    ("name", 200),
    ("unit", 32),
    ("category", 160),
    ("place_code", 64),
    ("place_name", 160),
    ("serial_number", 160),
)


def take(db: Any, record: Any) -> None:
    """The flow's ``apply``: the row as the other application now says it."""
    said = record.payload
    if said.get("deleted"):
        raise ValueError("a row of the stock list is never removed")
    sent = said["record"]
    quantity, as_at = sent["quantity"], sent["as_at"]
    values: dict[str, Any] = {
        "source": str(said["source_application"])[:80],
        "what": OtherStockRow(sent["kind"]),
        **{
            field: None if sent[field] is None else str(sent[field])[:size]
            for field, size in _SIZES
        },
        "stocked": sent["stocked"] is True,
        "serial_tracked": sent["serial_tracked"] is True,
        "free": sent["free"] is True,
        "active": sent["active"] is not False,
        "quantity": None if quantity is None else Decimal(quantity),
        "as_at": None if as_at is None else datetime.fromisoformat(as_at),
        "read_at": datetime.now(UTC),
        "last_known_on": None,
    }
    row = db.scalar(
        select(OtherStock)
        .where(
            OtherStock.tenant_id == record.tenant_id,
            OtherStock.installation_id == record.installation_id,
            OtherStock.other_id == str(said["id"]),
        )
        .with_for_update()
    )
    if row is None:
        db.add(
            OtherStock(
                tenant_id=record.tenant_id,
                installation_id=record.installation_id,
                other_id=str(said["id"]),
                **values,
            )
        )
    else:
        write_fields(OtherStock, row, values)
    db.flush()


def set_usable(db: Any, tenant_id: UUID, row_id: UUID, usable: bool) -> bool:
    """Mark an item row for field work, or take the mark away. False where the
    row is not an item (a level or a serial carries none)."""
    row = db.get(OtherStock, row_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id or row.what != OtherStockRow.ITEM:
        return False
    row.usable = usable
    db.flush()
    return True


def mark_last_known(db: Any, tenant_id: UUID, current: set[UUID]) -> int:
    """Rows of a connection that is not in ``current`` get the day they were
    last read; rows of one that is again lose it. How many changed."""
    changed = 0
    for row in db.scalars(select(OtherStock).where(OtherStock.tenant_id == tenant_id)):
        read = row.read_at
        day = None if row.installation_id in current or read is None else read.date()
        if row.last_known_on != day:
            row.last_known_on = day
            changed += 1
    db.flush()
    return changed


def current_connections(db: Any, tenant_id: UUID) -> set[UUID]:
    try:
        added = active_contributions(SOURCES_POINT)
    except ContributionError:  # nothing composed
        return set()
    found: set[UUID] = set()
    for entry in added:
        if isinstance(entry, Partner):
            source: Any = entry.target
            found |= source.current(db, tenant_id)
    return found


def run_other_stock_current(db: Any, scope: Any, run_context: Any) -> Any:
    """Stock of a connection that is off or replaced is shown as last known."""
    outcome = sys.modules[type(run_context).__module__].JobOutcome
    on = current_connections(db, scope.tenant_id)
    changed = mark_last_known(db, scope.tenant_id, on)
    return outcome(counters={"stock_rows": changed})


__all__ = ["SOURCES_POINT", "mark_last_known", "set_usable", "take"]
