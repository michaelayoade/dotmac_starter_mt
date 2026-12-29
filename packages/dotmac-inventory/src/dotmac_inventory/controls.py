"""Holding back a lot, and choosing the default warehouse."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from sqlalchemy import select

from dotmac_inventory.contracts import LotStatus
from dotmac_inventory.models import Lot, LotBalance, Warehouse


def _lot(ctx: ListContext, lot_id: UUID) -> Lot:
    lot = ctx.db.get(Lot, lot_id, with_for_update=True)
    if lot is None or lot.tenant_id != ctx.tenant_id:
        raise ConflictError("The lot was not found.", code="blocked")
    return lot


def quarantine(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Nothing of a quarantined lot moves until it is released."""
    lot = _lot(ctx, record_id)
    why = str(values.get("why") or "").strip()
    if lot.status == LotStatus.QUARANTINED.value or not why:
        raise ConflictError("The lot is in quarantine already.", code="blocked")
    lot.status = LotStatus.QUARANTINED.value
    lot.quarantine_reason = why[:240]
    ctx.db.flush()


def release_lot(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    lot = _lot(ctx, record_id)
    if lot.status != LotStatus.QUARANTINED.value:
        raise ConflictError("The lot is not in quarantine.", code="blocked")
    held = ctx.db.scalar(
        select(LotBalance.id)
        .where(
            LotBalance.tenant_id == ctx.tenant_id,
            LotBalance.lot_id == lot.id,
            LotBalance.quantity_on_hand > 0,
        )
        .limit(1)
    )
    lot.status = (LotStatus.AVAILABLE if held else LotStatus.DEPLETED).value
    lot.quarantine_reason = None
    ctx.db.flush()


def use_for_transit(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Transfers sent in two steps are held here; one store at a time."""
    chosen = ctx.db.get(Warehouse, record_id)
    if chosen is None or chosen.tenant_id != ctx.tenant_id or not chosen.is_active:
        raise ConflictError("Choose an active warehouse.", code="blocked")
    for other in ctx.db.scalars(
        select(Warehouse)
        .where(Warehouse.tenant_id == ctx.tenant_id, Warehouse.holds_transit)
        .with_for_update()
    ):
        other.holds_transit = False
    ctx.db.flush()  # one at any moment
    chosen.holds_transit = True
    ctx.db.flush()


def stop_transit(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """New transfers are one step again; what is on the way still arrives."""
    chosen = ctx.db.get(Warehouse, record_id)
    if chosen is None or chosen.tenant_id != ctx.tenant_id:
        raise ConflictError("No such warehouse.", code="blocked")
    chosen.holds_transit = False
    ctx.db.flush()


def make_default(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    chosen = ctx.db.get(Warehouse, record_id)
    if chosen is None or chosen.tenant_id != ctx.tenant_id or not chosen.is_active:
        raise ConflictError("Choose an active warehouse.", code="blocked")
    for other in ctx.db.scalars(
        select(Warehouse)
        .where(Warehouse.tenant_id == ctx.tenant_id, Warehouse.is_default)
        .with_for_update()
    ):
        other.is_default = False
    ctx.db.flush()  # one default at any moment
    chosen.is_default = True
    ctx.db.flush()
