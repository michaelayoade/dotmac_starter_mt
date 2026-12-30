"""What money-flows tells collections: whether a payment the provider has is on
its way. Money flows keeps the references the provider is asked with, so it
alone can answer. Compose ``module_with_chasing`` in place of
``module_with_portal``."""

from __future__ import annotations

from dataclasses import replace
from datetime import timedelta
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.settings_resolver import resolve
from dotmac_payments import provider_has_payment
from sqlalchemy.orm import Session

from dotmac_money_flows.own_payments import module_with_portal
from dotmac_money_flows.provider_money import ACCOUNT_TARGET, ASK_FOR, INVOICE_TARGET


class _UnderWay:
    def under_way(
        self, db: Session, tenant_id: UUID, account_id: UUID, invoice_id: UUID
    ) -> bool:
        """The provider says it has a payment that is not on the account yet."""
        return provider_has_payment(
            db,
            scope=TenantScope(tenant_id),
            target_references=(
                f"{INVOICE_TARGET}{invoice_id}",
                f"{ACCOUNT_TARGET}{account_id}",
            ),
            document_id=invoice_id,
            stands=timedelta(days=int(resolve(db, ASK_FOR, tenant_id=tenant_id))),
        )


module_with_chasing = replace(
    module_with_portal,
    works_with=(*module_with_portal.works_with, "collections"),
    contributions=(
        *module_with_portal.contributions,
        Contribution("collections.under_way", Partner("money_flows", _UnderWay())),
    ),
)

__all__ = ["module_with_chasing"]
