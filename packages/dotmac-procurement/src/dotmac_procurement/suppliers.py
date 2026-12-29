"""The steps of approvals and contracts, and what their lists say."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import Worked
from dotmac_kernel.record_actions import Step, actions_of
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy import func, select
from sqlalchemy.orm import Session, object_session

from dotmac_procurement.dues import still_out
from dotmac_procurement.manifest import module
from dotmac_procurement.models import (
    PurchaseOrder,
    SupplierApproval,
    SupplierApprovalProof,
    SupplierContract,
    SupplierContractStatus,
)
from dotmac_procurement.settings import CONTRACT_VALUE_RULE, ORDER_NEEDS_APPROVAL
from dotmac_procurement.supplier_rules import (
    COUNTS,
    ended_proofs,
    live_approvals,
    today,
)
from dotmac_procurement.vendor_people import own_vendor


def _decidable(locked: Any, row: Any, ends: Any) -> str | None:
    db = object_session(row)
    assert db is not None
    # nobody decides about the vendor they belong to
    if why := own_vendor(
        db, row.tenant_id, locked.actor_id, row.supplier, row.created_at
    ):
        return why
    return "its end date has passed" if ends < today(db, row.tenant_id) else None


def _may_approve(locked: Any, row: Any) -> str | None:
    return _decidable(locked, row, row.valid_to)


def _may_activate(locked: Any, row: Any) -> str | None:
    return _decidable(locked, row, row.ends_on)


APPROVAL_ACTIONS = actions_of(
    SupplierApproval,
    module=module,
    steps={
        "approve": Step(blocked=_may_approve),
        "add_proof": Step(writes=(SupplierApprovalProof,)),
    },
)
CONTRACT_ACTIONS = actions_of(
    SupplierContract,
    module=module,
    steps={"activate": Step(blocked=_may_activate)},
)


def proofs_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    """Which proofs of an approval have ended."""
    lines: dict[UUID, list[Any]] = {}
    for line in db.scalars(
        select(SupplierApprovalProof).where(
            SupplierApprovalProof.tenant_id == scope.tenant_id,
            SupplierApprovalProof.supplier_approval.in_(list(ids)),
        )
    ):
        lines.setdefault(line.supplier_approval, []).append(line)
    on = today(db, scope.tenant_id)
    said = {key: ended_proofs(found, on) for key, found in lines.items()}
    return {
        key: "Ended: " + ", ".join(x.proof for x in ended)
        for key, ended in said.items()
        if ended
    }


def ordered_said(
    value: Decimal | None,
    currency: str | None,
    sums: Mapping[str, Decimal],
    warns: bool = True,
) -> str:
    """Ordered against the value. Another currency is named, never added."""
    if currency is None:
        return "; ".join(f"{sums[x]:,.2f} {x}" for x in sorted(sums))
    mine = sums.get(currency, Decimal(0))
    text = f"{mine:,.2f} {currency}"
    if value is not None:
        text += f" of {value:,.2f}"
        if warns and mine > value:
            text += ", over the value"
    others: Iterable[str] = sorted(set(sums) - {currency})
    for other in others:
        text += f"; also {sums[other]:,.2f} {other}"
    return text


def ordered_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    sums: dict[UUID, dict[str, Decimal]] = {}
    for contract_id, currency, total in db.execute(
        select(
            PurchaseOrder.contract_id,
            PurchaseOrder.currency_code,
            func.sum(PurchaseOrder.total_amount),
        )
        .where(
            PurchaseOrder.tenant_id == scope.tenant_id,
            PurchaseOrder.contract_id.in_(list(ids)),
            PurchaseOrder.status.in_(COUNTS),
        )
        .group_by(PurchaseOrder.contract_id, PurchaseOrder.currency_code)
    ):
        sums.setdefault(contract_id, {})[currency] = total
    warns = resolve(db, CONTRACT_VALUE_RULE, tenant_id=scope.tenant_id) != "off"
    return {
        row.id: ordered_said(row.value, row.value_currency, sums.get(row.id, {}), warns)
        for row in db.scalars(
            select(SupplierContract).where(
                SupplierContract.tenant_id == scope.tenant_id,
                SupplierContract.id.in_(list(ids)),
            )
        )
    }


_OPEN = ("draft", "pending_approval", "approved", "partially_received")


def open_orders_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    """What ending a contract would leave running."""
    return dict(
        db.execute(
            select(PurchaseOrder.contract_id, func.count())
            .where(
                PurchaseOrder.tenant_id == scope.tenant_id,
                PurchaseOrder.contract_id.in_(list(ids)),
                PurchaseOrder.status.in_(_OPEN),
            )
            .group_by(PurchaseOrder.contract_id)
        ).all()
    )


def open_orders(ctx: Any, record_id: str) -> Worked:
    """Said in the question: ending a contract leaves its orders running, and
    what of ours the supplier still has."""
    found = open_orders_column(ctx.db, ctx, [UUID(record_id)], None)
    count = found.get(UUID(record_id), 0)
    contract = ctx.db.get(SupplierContract, UUID(record_id))
    out: list[str] = []
    if contract is not None and contract.tenant_id == ctx.tenant_id:
        out = still_out(ctx.db, ctx.tenant_id, contract.supplier, ctx.can)
    return Worked(
        columns=("Still open",),
        rows=((f"Open orders: {count}",), *((line,) for line in out)),
    )


def run_out_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    on = today(db, scope.tenant_id)
    return dict.fromkeys(
        db.scalars(
            select(SupplierContract.id).where(
                SupplierContract.tenant_id == scope.tenant_id,
                SupplierContract.id.in_(list(ids)),
                SupplierContract.status == SupplierContractStatus.ACTIVE,
                SupplierContract.ends_on < on,
            )
        ),
        "Run out",
    )


def order_approval_column(db: Session, scope: Any, ids: Any, viewer: Any) -> Any:
    """On orders, where the company asks for approval: whose supplier has none."""
    if resolve(db, ORDER_NEEDS_APPROVAL, tenant_id=scope.tenant_id) == "off":
        return {}
    on = today(db, scope.tenant_id)
    found = db.execute(
        select(PurchaseOrder.id, PurchaseOrder.supplier_party_id).where(
            PurchaseOrder.tenant_id == scope.tenant_id,
            PurchaseOrder.id.in_(list(ids)),
            PurchaseOrder.supplier_party_id.is_not(None),
            PurchaseOrder.status.in_(("draft", "pending_approval")),
        )
    ).all()
    return {
        key: "Supplier not approved"
        for key, supplier in found
        if not live_approvals(db, scope.tenant_id, supplier, on)
    }


__all__ = [
    "APPROVAL_ACTIONS",
    "CONTRACT_ACTIONS",
    "open_orders_column",
    "order_approval_column",
    "ordered_column",
    "ordered_said",
    "proofs_column",
    "run_out_column",
]
