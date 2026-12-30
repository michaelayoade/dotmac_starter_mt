"""What stock says to purchasing's "received but not billed": the account goods
wait on, and what each stock document came from."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inventory.models import StockDocument, StockPostingAccounts


class _Stock:
    def account(self, db: Session, tenant_id: UUID) -> UUID | None:
        found = db.scalars(
            select(StockPostingAccounts).where(
                StockPostingAccounts.tenant_id == tenant_id
            )
        ).first()
        if found is None or not found.books or not found.intake_account:
            return None
        return UUID(found.intake_account)

    def causes(
        self, db: Session, tenant_id: UUID, ids: Sequence[UUID]
    ) -> dict[str, tuple[str, str]]:
        return {
            str(key): (str(kind), str(cause))
            for key, kind, cause in db.execute(
                select(
                    StockDocument.id,
                    StockDocument.caused_by_kind,
                    StockDocument.caused_by,
                ).where(
                    StockDocument.tenant_id == tenant_id,
                    StockDocument.id.in_(ids),
                    StockDocument.caused_by_kind.in_(
                        ("goods_receipt", "supplier_return", "bill_price")
                    ),
                )
            )
            if cause
        }


CONTRIBUTION = Contribution(
    "procurement.receipt_booking", Partner("inventory", _Stock(), part="stock")
)
