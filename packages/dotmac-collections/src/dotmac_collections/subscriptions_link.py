"""An account that is stopped for money, said to subscriptions: whoever moves a
service to it is told before the press."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_collections import service


class _StoppedAccounts:
    def stopped(self, db: Session, tenant_id: UUID, billing_account_id: UUID) -> bool:
        # the subject convention of every collection hold (billing's link says it)
        subject = f"billing-account:{billing_account_id}"
        return service.standing_stop(db, TenantScope(tenant_id), subject) is not None


module: Final = ModuleManifest(
    code="collections_subscriptions",
    version="0.1.0",
    joins=("collections", "subscriptions"),
    effects=("none",),
    contributions=(
        Contribution(
            "subscriptions.stopped_accounts",
            Partner("collections_subscriptions", _StoppedAccounts()),
        ),
    ),
)

__all__ = ["module"]
