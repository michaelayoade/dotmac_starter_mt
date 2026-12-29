"""The one answer to "what money is on this sale": what was invoiced, paid and
given back on the invoices of its lines, and what is set aside for its order.
Read only. A sale's charges carry its LINES' ids; money set aside carries the
ORDER's id.

``paid`` is money on the invoices less what was taken off them again (given
back, bounced). A voided invoice doesn't count; the one made in its place does.
An invoice that also carries something else can't be divided, so the answer is
then not known (None, or the group left out), never guessed. Money on a
customer's account that is tied to no sale is not counted."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Partner
from dotmac_kernel.money import Money
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_billing import models, service
from dotmac_billing.earmarks import held_of_claim
from dotmac_billing.money_back import _credited

__all__ = ["CAMPAIGN_MONEY", "SaleMoneyV1", "money_of_sale", "money_of_sales"]

#: ``(source system, order reference, line references)``.
Sale = tuple[str, str, Sequence[str]]
_LINE = "sales_order_line"
_ORDER = "order"
_READ = "billing.invoice.read"


@dataclass(frozen=True, slots=True)
class SaleMoneyV1:
    """One sale in one currency. ``returned`` is what credit notes take off."""

    charged: Money
    paid: Money
    returned: Money
    set_aside: Money


def _of_sales(
    db: Session,
    tenant_id: UUID,
    sales: Sequence[Sale],
) -> dict[str, list[Decimal]] | None:
    """Per currency ``[charged, paid, returned, set aside]``; None where an
    invoice also carries something else."""
    scope = TenantScope(tenant_id)
    charge, line, document = (
        models.RatedObligation,
        models.DocumentLine,
        models.BillingDocument,
    )
    lines = [ref for _, _, refs in sales for ref in refs]
    orders = [order for _, order, _ in sales]
    systems = sorted({system for system, _, _ in sales})
    charges = set(
        db.scalars(
            select(charge.id).where(
                charge.tenant_id == tenant_id,
                charge.source_system.in_(systems),
                charge.source_kind == _LINE,
                charge.source_fact_id.in_(lines),
            )
        )
    )
    invoices = db.scalars(
        select(document)
        .join(line, line.document_id == document.id)
        .where(
            document.tenant_id == tenant_id,
            line.tenant_id == tenant_id,
            line.obligation_id.in_(charges),
            document.document_kind == "invoice",
            document.issued_at.is_not(None),
        )
        .distinct()
    ).all()
    found: dict[str, list[Decimal]] = {}

    def add(currency: str, at: int, amount: Decimal) -> None:
        found.setdefault(currency, [Decimal(0)] * 4)[at] += amount

    effect = models.AllocationEffect
    for invoice in invoices:
        event = models.DocumentEvent
        if db.scalar(
            select(event.id)
            .where(
                event.tenant_id == tenant_id,
                event.document_id == invoice.id,
                event.event_kind == "voided",
            )
            .limit(1)
        ):
            continue
        carried = db.scalars(
            select(line.obligation_id).where(
                line.tenant_id == tenant_id, line.document_id == invoice.id
            )
        ).all()
        if any(one not in charges for one in carried):
            return None
        add(invoice.currency, 0, invoice.grand_total)
        add(invoice.currency, 2, _credited(db, scope, invoice.id)[0])
        paid = db.scalar(
            select(func.coalesce(func.sum(effect.amount_delta), 0)).where(
                effect.tenant_id == tenant_id, effect.document_id == invoice.id
            )
        )
        add(invoice.currency, 1, Decimal(str(paid)))
    target, claim = models.SettlementEarmarkTarget, models.SettlementEarmark
    statement = (
        select(claim)
        .join(target, target.earmark_id == claim.id)
        .where(
            claim.tenant_id == tenant_id,
            target.tenant_id == tenant_id,
            target.source_system.in_(systems),
            target.source_kind == _ORDER,
            target.source_fact_id.in_(orders),
        )
        .distinct()
    )
    claims = db.scalars(statement).all()
    for held in claims:
        settlement = db.get(models.ConfirmedSettlement, held.settlement_id)
        if settlement is None or not service._settlement_has_active_backing(
            db, scope=scope, settlement=settlement
        ):
            continue  # bounced or reversed
        add(held.currency, 3, held_of_claim(db, scope, held.id))
    return found


def money_of_sale(
    db: Session,
    tenant_id: UUID,
    sale: Sale,
    *,
    currency: str,
    minor_units: int,
) -> SaleMoneyV1 | None:
    """None: not known, because an invoice of it also asks for something else.
    Nobody is then asked for money by itself."""
    found = _of_sales(db, tenant_id, (sale,))
    if found is None:
        return None
    amounts = found.get(currency, [Decimal(0)] * 4)
    return SaleMoneyV1(*(service._money(a, currency, minor_units) for a in amounts))


def money_of_sales(
    db: Session,
    tenant_id: UUID,
    groups: Mapping[Hashable, Sequence[Sale]],
    can: Callable[[str], bool],
) -> dict[Hashable, dict[str, dict[str, Decimal]]]:
    """``invoiced`` (less credits) and ``received`` (paid and set aside) per
    group and currency. Nothing for who may not read invoices."""
    if not can(_READ):
        return {}
    out = {}
    for key, sales in groups.items():
        found = _of_sales(db, tenant_id, sales)
        if found is None:
            continue
        totals = {
            code: (charged - returned, paid + held)
            for code, (charged, paid, returned, held) in found.items()
        }
        out[key] = {
            "invoiced": {c: v[0] for c, v in totals.items() if v[0]},
            "received": {c: v[1] for c, v in totals.items() if v[1]},
        }
    return out


#: For ``campaigns.money``.
CAMPAIGN_MONEY = Partner("billing", money_of_sales)
