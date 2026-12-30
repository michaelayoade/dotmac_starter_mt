"""What a supplier still has of ours when a contract with them ends, said by
whoever knows. Nothing is refused for it: it is shown and listed."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_procurement.dues_point import CONTRACT_DUES
from dotmac_procurement.models import SupplierContract, SupplierContractStatus


def still_out(
    db: Session, tenant_id: UUID, supplier: UUID, holds: Callable[[str], bool]
) -> list[str]:
    """What is still out, said as far as the person asking may read."""
    found: list[str] = []
    for source in active_contributions(CONTRACT_DUES):
        lines = list(source.owing(db, tenant_id, supplier))  # type: ignore[attr-defined]
        right = source.permission  # type: ignore[attr-defined]
        if lines and right and not holds(right):
            lines = [source.without]  # type: ignore[attr-defined]
        found.extend(lines)
    return found


def still_out_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    """On contracts that are over: what has to come back."""
    over = db.execute(
        select(SupplierContract.id, SupplierContract.supplier).where(
            SupplierContract.tenant_id == scope.tenant_id,
            SupplierContract.id.in_(list(ids)),
            SupplierContract.status.in_(
                (SupplierContractStatus.ENDED, SupplierContractStatus.COMPLETED)
            ),
        )
    ).all()
    return {
        contract: "; ".join(found)
        for contract, supplier in over
        if (found := still_out(db, scope.tenant_id, supplier, viewer.holds))
    }
