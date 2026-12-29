"""Collections with payments: whether a payment the provider has for an invoice
or its account is on its way, from payments' own records. Runs exactly when both
run; whoever else can say so answers beside it, and any yes counts."""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.settings_resolver import resolve
from dotmac_payments import provider_has_payment, slip_waits_for
from sqlalchemy.orm import Session

from dotmac_collections import chasing
from dotmac_collections.settings import UNDER_WAY_DAYS


class _UnderWay:
    def slip_waits(
        self, db: Session, tenant_id: UUID, account_id: UUID, invoice_id: UUID
    ) -> bool:
        return slip_waits_for(
            db,
            scope=TenantScope(tenant_id),
            target_references=(f"invoice:{invoice_id}", f"account:{account_id}"),
            document_id=invoice_id,
        )

    def under_way(
        self, db: Session, tenant_id: UUID, account_id: UUID, invoice_id: UUID
    ) -> bool:
        return provider_has_payment(
            db,
            scope=TenantScope(tenant_id),
            # how an ask names what it pays
            target_references=(f"invoice:{invoice_id}", f"account:{account_id}"),
            document_id=invoice_id,
            stands=timedelta(
                days=int(resolve(db, UNDER_WAY_DAYS, tenant_id=tenant_id))
            ),
        )


module = ModuleManifest(
    code="collections_payments",
    version="0.1.0",
    joins=("collections", "payments"),
    effects=("none",),
    contributions=(
        Contribution(chasing.UNDER_WAY_POINT, Partner("payments", _UnderWay())),
    ),
)

__all__ = ["module"]
