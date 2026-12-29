"""Billing says, in the same save, that an invoice may now be paid from what
lies on its account: it was issued, tax withheld on it was recorded, an
expected deduction was released, or money came in that no provider's settling
places. Another module decides what to do."""

from __future__ import annotations

from typing import Any, Final, Literal, cast
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import ContributionError, active_contributions
from sqlalchemy.orm import Session

#: ``Partner(name, told)``: ``told.money_due(db, tenant_id, kind, document_id,
#: cause_id)``. It may queue work in the save; it writes no money there.
MONEY_DUE_POINT: Final = "billing.money_due"
#: "received": ``document_id`` is the account, ``cause_id`` the settlement.
Kind = Literal["issued", "withheld", "released", "received"]


def money_due(
    db: Session, scope: Any, kind: Kind, document_id: UUID, cause_id: UUID
) -> None:
    if not isinstance(scope, TenantScope):
        return
    try:
        entries = active_contributions(MONEY_DUE_POINT)
    except ContributionError:  # nothing is composed
        return
    for entry in entries:
        cast(Any, entry).target.money_due(
            db, scope.tenant_id, kind, document_id, cause_id
        )
