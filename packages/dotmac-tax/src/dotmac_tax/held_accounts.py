"""The ledger accounts tax names (``accounting.held_accounts``): what a fiscal
position takes and what it takes instead."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_tax.positions import FiscalPosition, FiscalPositionMap


def held(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    out: dict[str, tuple[str, bool]] = {}
    rows = db.execute(
        select(
            FiscalPosition.name,
            FiscalPosition.active,
            FiscalPositionMap.from_account_id,
            FiscalPositionMap.to_account_id,
        )
        .join(
            FiscalPosition,
            (FiscalPosition.tenant_id == FiscalPositionMap.tenant_id)
            & (FiscalPosition.id == FiscalPositionMap.position_id),
        )
        .where(FiscalPositionMap.tenant_id == tenant_id)
    )
    for name, active, taken, instead in rows:
        for account in (taken, instead):
            ref = str(account or "")
            if ref and (active or ref not in out):
                out[ref] = (f"the fiscal position {name}", active)
    return out
