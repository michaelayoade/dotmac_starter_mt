"""An account that is stopped for money, said to services: a service made on it
or moved to it carries the same stop."""

from __future__ import annotations

from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy.orm import Session

from dotmac_collections import service


class _AccountHolds:
    def standing(
        self,
        db: Session,
        tenant_id: UUID,
        billing_account_id: UUID,
        *,
        keep: bool = False,
    ) -> int | None:
        # the subject convention of every collection hold (billing's link says it)
        subject = f"billing-account:{billing_account_id}"
        return service.standing_stop(db, TenantScope(tenant_id), subject, keep=keep)

    def ended(
        self, db: Session, tenant_id: UUID, billing_account_id: UUID
    ) -> int | None:
        subject = f"billing-account:{billing_account_id}"
        return service.ended_stop(db, TenantScope(tenant_id), subject)


module: Final = ModuleManifest(
    code="collections_services",
    version="0.1.0",
    joins=("collections", "services"),
    effects=("none",),
    contributions=(
        Contribution(
            "services.account_stop",
            Partner("collections_services", _AccountHolds()),
        ),
    ),
)

__all__ = ["module"]
