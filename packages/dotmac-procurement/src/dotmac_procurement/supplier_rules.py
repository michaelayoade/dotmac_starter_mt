"""What holds for approvals, proofs and contracts, and at ordering.

"Don't buy from" stays the only bar; an approval is asked for only where the
company says so."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_procurement import ports
from dotmac_procurement.contracts import (
    Refused,
)
from dotmac_procurement.models import (
    PurchaseOrder,
    PurchaseOrderLine,
    SupplierApproval,
    SupplierApprovalCategory,
    SupplierApprovalProof,
    SupplierApprovalStatus,
    SupplierContract,
    SupplierContractStatus,
    SupplierStop,
)
from dotmac_procurement.settings import (
    CONTRACT_VALUE_RULE,
    ENDED_PROOF_ENDS,
    ORDER_NEEDS_APPROVAL,
    PROOF_KINDS,
)

#: An order counts against its contract from its approval on.
COUNTS = ("approved", "partially_received", "received", "closed")


def today(db: Session, tenant_id: UUID) -> date:
    return company_day(db, tenant_id, datetime.now(UTC))


def proof_kinds(said: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in said.split(",") if part.strip())


def check_proof(db: Session, row: Any) -> None:
    """A proof is of one of the kinds the company names."""
    kinds = proof_kinds(resolve(db, PROOF_KINDS, tenant_id=row.tenant_id))
    said = (row.proof or "").strip().casefold()
    found = next((one for one in kinds if one.casefold() == said), None)
    if found is None:
        named = ", ".join(kinds) or "none is named in the settings"
        raise Refused(f"a proof is one of: {named}")
    row.proof = found


def ended_proofs(lines: Iterable[Any], on: date) -> list[Any]:
    """Of each kind the latest counts: those that have ended."""
    latest: dict[str, Any] = {}
    for line in lines:
        held = latest.get(line.proof)
        if held is None or line.valid_until > held.valid_until:
            latest[line.proof] = line
    return sorted(
        (x for x in latest.values() if x.valid_until < on), key=lambda x: x.proof
    )


def live_approvals(
    db: Session, tenant_id: UUID, supplier: UUID, on: date
) -> list[SupplierApproval]:
    """The approvals that count today."""
    found = list(
        db.scalars(
            select(SupplierApproval).where(
                SupplierApproval.tenant_id == tenant_id,
                SupplierApproval.supplier == supplier,
                SupplierApproval.status == SupplierApprovalStatus.APPROVED,
                SupplierApproval.valid_from <= on,
                SupplierApproval.valid_to >= on,
            )
        )
    )
    if not found or not resolve(db, ENDED_PROOF_ENDS, tenant_id=tenant_id):
        return found
    lines: dict[UUID, list[Any]] = {}
    for line in db.scalars(
        select(SupplierApprovalProof).where(
            SupplierApprovalProof.tenant_id == tenant_id,
            SupplierApprovalProof.supplier_approval.in_([x.id for x in found]),
        )
    ):
        lines.setdefault(line.supplier_approval, []).append(line)
    return [x for x in found if not ended_proofs(lines.get(x.id, []), on)]


def covered(approved: Iterable[frozenset[UUID]], chain: Iterable[UUID]) -> bool:
    """One approval's categories take the item: none named takes everything."""
    above = set(chain)
    return any(not one or one & above for one in approved)


def _outside(
    db: Session,
    order: Any,
    approvals: list[SupplierApproval],
    lines: Iterable[Any] | None,
) -> str | None:
    """The first order line no approval is for."""
    stock = ports.stock()
    if stock is None:  # no categories without stock: nothing to ask
        return None
    # a typed name without an id covers nothing: never "for everything"
    named: dict[UUID, set[UUID | None]] = {x.id: set() for x in approvals}
    for row in db.scalars(
        select(SupplierApprovalCategory).where(
            SupplierApprovalCategory.tenant_id == order.tenant_id,
            SupplierApprovalCategory.supplier_approval.in_(list(named)),
        )
    ):
        named[row.supplier_approval].add(row.category_id)
    sets = [frozenset(x) for x in named.values()]
    if any(not one for one in sets):
        return None
    if lines is None:
        lines = db.scalars(
            select(PurchaseOrderLine).where(
                PurchaseOrderLine.tenant_id == order.tenant_id,
                PurchaseOrderLine.order_id == order.id,
            )
        )
    for line in lines:
        item = ports.stock_item(line)
        chain = () if item is None else stock.category_chain(db, order.tenant_id, item)
        if not covered(sets, chain):
            return line.description
    return None


def refuse_stopped(db: Session, order: Any) -> None:
    """Don't buy from: nothing is ordered from a stopped supplier."""
    if not order.supplier_party_id:
        return
    reason = db.scalar(
        select(SupplierStop.why).where(
            SupplierStop.tenant_id == order.tenant_id,
            SupplierStop.supplier == order.supplier_party_id,
            SupplierStop.active,
        )
    )
    if reason is not None:
        raise Refused(f"do not buy from this supplier: {reason}")


class StoppedSupplier:
    """Projects' question before a contractor is newly chosen. The stop's reason
    stays with purchasing."""

    def why_not(self, db: Session, tenant_id: UUID, party_id: UUID) -> str | None:
        stopped = db.scalar(
            select(SupplierStop.id)
            .where(
                SupplierStop.tenant_id == tenant_id,
                SupplierStop.supplier == party_id,
                SupplierStop.active,
            )
            .limit(1)
        )
        if stopped is None:
            return None
        return "Do not buy from this supplier. Choose another contractor."


def unapproved(db: Session, tenant_id: UUID, supplier_id: UUID | None) -> str | None:
    """Under "refuse": why nobody may choose this supplier, said before the
    round's approvers have done their work."""
    if supplier_id is None:
        return None
    if resolve(db, ORDER_NEEDS_APPROVAL, tenant_id=tenant_id) != "refuse":
        return None
    if live_approvals(db, tenant_id, supplier_id, today(db, tenant_id)):
        return None
    return "this supplier is not approved for orders"


def contract_refusal(contract: Any, order: Any, on: date) -> str | None:
    """Why the order can't name this contract today."""
    if contract is None:
        return "that contract was not found"
    if contract.supplier != order.supplier_party_id:
        return "the contract is with another supplier"
    if contract.status != SupplierContractStatus.ACTIVE:
        return "the contract is not active"
    if contract.ends_on < on:
        return "the contract has run out"
    if contract.starts_on > on:
        return "the contract has not started"
    return None


def over_value(value: Decimal | None, ordered: Decimal, this: Decimal) -> bool:
    return value is not None and ordered + this > value


def _check_value(db: Session, order: Any, contract: Any) -> None:
    if contract.value is None:
        return
    if resolve(db, CONTRACT_VALUE_RULE, tenant_id=order.tenant_id) != "refuse":
        return
    if order.currency_code != contract.value_currency:
        raise Refused("the order is in another currency than the contract")
    ordered = db.scalar(
        select(func.sum(PurchaseOrder.total_amount)).where(
            PurchaseOrder.tenant_id == order.tenant_id,
            PurchaseOrder.contract_id == contract.id,
            PurchaseOrder.id != order.id,
            PurchaseOrder.status.in_(COUNTS),
        )
    )
    if over_value(contract.value, ordered or Decimal(0), order.total_amount or 0):
        raise Refused("that is over what is left of the contract's value")


def check_order(db: Session, order: Any, lines: Iterable[Any] | None = None) -> None:
    """At making, submitting, approving and raising an order."""
    refuse_stopped(db, order)
    on: date | None = None
    if resolve(db, ORDER_NEEDS_APPROVAL, tenant_id=order.tenant_id) == "refuse":
        if not order.supplier_party_id:
            raise Refused("choose the supplier")
        on = today(db, order.tenant_id)
        approvals = live_approvals(db, order.tenant_id, order.supplier_party_id, on)
        if not approvals:
            raise Refused("this supplier is not approved for orders")
        if order.id is not None and (what := _outside(db, order, approvals, lines)):
            raise Refused(f"this supplier is not approved for: {what}")
    if order.contract_id is None:
        return
    contract = db.scalar(
        select(SupplierContract)
        .where(
            SupplierContract.tenant_id == order.tenant_id,
            SupplierContract.id == order.contract_id,
        )
        # two orders against one value take their turns
        .with_for_update()
    )
    if why := contract_refusal(contract, order, on or today(db, order.tenant_id)):
        raise Refused(why)
    _check_value(db, order, contract)
