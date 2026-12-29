"""What an approver decides, and what stays readable of each step: the document
of a request or an order, and the evidence row of what happened to it."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_procurement.contracts import digest_document
from dotmac_procurement.models import ProcurementEvidence


def canonical(document: object) -> str:
    return json.dumps(
        document, default=str, sort_keys=True, separators=(",", ":"), ensure_ascii=True
    )


def requisition_document(requisition: Any, lines: Iterable[Any]) -> dict[str, object]:
    return {
        "id": requisition.id,
        "number": requisition.requisition_number,
        "requested_on": requisition.requested_on,
        "requester_ref": requisition.requester_ref,
        "urgency": requisition.urgency,
        "justification": requisition.justification,
        "currency_code": requisition.currency_code,
        "lines": [
            {
                "id": line.id,
                "position": line.line_number,
                "description": line.description,
                "quantity": str(line.quantity),
                "unit": line.unit,
                "estimated_unit_cost": str(line.estimated_unit_cost),
                "estimated_total": str(line.estimated_total),
                "item_ref": line.item_ref,
                "item_id": line.item_id,
                "expense_ref": line.expense_ref,
                "cost_center_ref": line.cost_center_ref,
                "subject_ref": line.subject_ref,
                "requested_delivery_date": line.requested_delivery_date,
            }
            for line in sorted(lines, key=lambda x: x.line_number)
        ],
    }


def order_document(order: Any, lines: Iterable[Any]) -> dict[str, object]:
    return {
        "id": order.id,
        "number": order.order_number,
        "supplier_ref": order.supplier_ref,
        "ordered_on": order.ordered_on,
        "expected_delivery_date": order.expected_delivery_date,
        "currency_code": order.currency_code,
        "subtotal": str(order.subtotal),
        "tax": str(order.tax_amount),
        "total": str(order.total_amount),
        "source_requisition_id": order.source_requisition_id,
        "source_evaluation_id": order.source_evaluation_id,
        "ship_to_ref": order.ship_to_ref,
        "terms": order.terms,
        # said only where there is one: waiting approvals keep their fingerprint
        **({"contract_id": order.contract_id} if order.contract_id else {}),
        "lines": [
            {
                "id": line.id,
                "position": line.line_number,
                "description": line.description,
                "quantity": str(line.quantity_ordered),
                "unit": line.unit,
                "unit_price": str(line.unit_price),
                "line_amount": str(line.line_amount),
                "tax_amount": str(line.tax_amount),
                "item_ref": line.item_ref,
                "item_id": line.item_id,
                "expense_ref": line.expense_ref,
                "asset_ref": line.asset_ref,
                "cost_center_ref": line.cost_center_ref,
                "subject_ref": line.subject_ref,
                "expected_delivery_date": line.expected_delivery_date,
            }
            for line in sorted(lines, key=lambda x: x.line_number)
        ],
    }


def evidence_row(
    *,
    tenant_id: UUID,
    sequence: int,
    aggregate_kind: str,
    aggregate_id: UUID,
    event_type: str,
    occurred_at: datetime,
    details: dict[str, object],
    actor_ref: str | None = None,
    source_ref: str | None = None,
) -> ProcurementEvidence:
    return ProcurementEvidence(
        tenant_id=tenant_id,
        aggregate_kind=aggregate_kind,
        aggregate_id=aggregate_id,
        sequence=sequence,
        event_type=event_type,
        actor_ref=actor_ref,
        source_ref=source_ref,
        payload_sha256=digest_document(details),
        details_json=canonical(details),
        occurred_at=occurred_at,
    )


def record_evidence(db: Session, **said: Any) -> ProcurementEvidence:
    """For a write outside a command: sourcing, and a record being made."""
    highest = db.scalar(
        select(func.max(ProcurementEvidence.sequence)).where(
            ProcurementEvidence.tenant_id == said["tenant_id"],
            ProcurementEvidence.aggregate_kind == said["aggregate_kind"],
            ProcurementEvidence.aggregate_id == said["aggregate_id"],
        )
    )
    evidence = evidence_row(sequence=int(highest or 0) + 1, **said)
    db.add(evidence)
    db.flush()
    return evidence


def evidence_ids(db: Session, tenant_id: UUID, aggregate_id: UUID) -> Sequence[UUID]:
    """What a command locks so that the next row's number is known."""
    return db.scalars(
        select(ProcurementEvidence.id).where(
            ProcurementEvidence.tenant_id == tenant_id,
            ProcurementEvidence.aggregate_id == aggregate_id,
        )
    ).all()


def next_evidence(
    held: Iterable[Any], *, aggregate_id: UUID, **said: Any
) -> ProcurementEvidence:
    """The next row, from the rows a command locked."""
    highest = max(
        (x.sequence for x in held if x.aggregate_id == aggregate_id), default=0
    )
    return evidence_row(sequence=highest + 1, aggregate_id=aggregate_id, **said)
