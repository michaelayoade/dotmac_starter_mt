"""What bills say to purchasing's "received but not billed", where purchasing
is installed."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.contributions import Contribution, Partner
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payables.match import billed_against
from dotmac_payables.models import CreditNote, SupplierInvoice, SupplierInvoiceLine
from dotmac_payables.records import SupplierBill

#: What a booked bill says when its price difference found no road to the books.
PRICE_LEFT = "Price difference not booked"


class _Bills:
    def orders(self, db: Session, tenant_id: UUID) -> set[UUID]:
        return set(
            db.scalars(
                select(SupplierInvoiceLine.order_id)
                .where(
                    SupplierInvoiceLine.tenant_id == tenant_id,
                    SupplierInvoiceLine.order_id.is_not(None),
                )
                .distinct()
            )
        )

    def billed(
        self, db: Session, tenant_id: UUID, order_id: UUID
    ) -> dict[UUID, Decimal]:
        lines = billed_against(db, tenant_id, order_id)[0]
        return {key: found[0] for key, found in lines.items()}

    def suppliers_of(
        self, db: Session, tenant_id: UUID, ids: Sequence[UUID]
    ) -> dict[str, UUID]:
        out: dict[str, UUID] = {}
        for model in (SupplierInvoice, CreditNote):
            for key, supplier in db.execute(
                select(model.id, model.supplier_ref).where(
                    model.tenant_id == tenant_id, model.id.in_(ids)
                )
            ):
                out[str(key)] = UUID(supplier)
        return out

    def accounts_of(
        self, db: Session, tenant_id: UUID, order_lines: Sequence[UUID]
    ) -> set[UUID]:
        """The accounts bills of these order lines were booked on."""
        out = set()
        for said in db.scalars(
            select(SupplierInvoiceLine.posting_account_ref)
            .where(
                SupplierInvoiceLine.tenant_id == tenant_id,
                SupplierInvoiceLine.order_line_id.in_(order_lines),
            )
            .distinct()
        ):
            try:
                out.add(UUID(said))
            except ValueError:
                continue
        return out

    def price_left(self, db: Session, tenant_id: UUID) -> dict[UUID, str]:
        """By supplier, one bill that says so."""
        return dict(
            db.execute(
                select(SupplierBill.supplier, SupplierBill.number).where(
                    SupplierBill.tenant_id == tenant_id,
                    SupplierBill.status == "booked",
                    SupplierBill.asset_note.contains(PRICE_LEFT),
                )
            ).all()
        )


CONTRIBUTION = Contribution(
    "procurement.receipt_booking", Partner("payables", _Bills(), part="supplier bills")
)
