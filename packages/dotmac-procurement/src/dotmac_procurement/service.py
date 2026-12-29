"""One transaction-owned service for procurement and purchasing decisions."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import TypeVar, cast
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money, currency
from sqlalchemy import Select, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_procurement import documents, sources
from dotmac_procurement.contracts import (
    ApprovalFact,
    AwardFact,
    BidScoreInput,
    BidStatus,
    CompleteEvaluation,
    Conflict,
    ContractError,
    CreatePurchaseOrder,
    EvaluationCriterion,
    EvaluationStatus,
    InvalidTransition,
    InvitationStatus,
    NotFound,
    Refused,
    RequisitionStatus,
    SourcingStatus,
    digest_document,
    purchase_totals,
    weighted_score,
)
from dotmac_procurement.documents import record_evidence
from dotmac_procurement.models import (
    BidEvaluation,
    BidLine,
    BidSubmission,
    PurchaseOrder,
    PurchaseOrderLine,
    PurchaseRequisition,
    PurchaseRequisitionLine,
    SourcingEvent,
    SourcingEventLine,
    SourcingInvitation,
)

_Model = TypeVar("_Model")


def _tenant(scope: TenantScope) -> UUID:
    if not isinstance(scope, TenantScope):
        raise TypeError("dotmac-procurement requires an explicit TenantScope")
    return scope.tenant_id


def _aware(name: str, value: datetime) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ContractError(f"fault: {name} must be timezone-aware")


def _one(db: Session, statement: Select[tuple[_Model]], *, detail: str) -> _Model:
    record = db.scalar(statement)
    if record is None:
        raise NotFound(detail)
    return record


def _requisition_document(
    db: Session, requisition: PurchaseRequisition
) -> dict[str, object]:
    lines = _requisition_lines(db, requisition.tenant_id, requisition.id)
    return documents.requisition_document(requisition, lines)


def _purchase_document(db: Session, order: PurchaseOrder) -> dict[str, object]:
    lines = _purchase_lines(db, order.tenant_id, order.id)
    return documents.order_document(order, lines)


def _requisition(
    db: Session, tenant_id: UUID, requisition_id: UUID, *, lock: bool = False
) -> PurchaseRequisition:
    statement = select(PurchaseRequisition).where(
        PurchaseRequisition.tenant_id == tenant_id,
        PurchaseRequisition.id == requisition_id,
    )
    if lock:
        statement = statement.with_for_update()
    return _one(db, statement, detail="purchase requisition not found")


def _requisition_lines(
    db: Session, tenant_id: UUID, requisition_id: UUID
) -> tuple[PurchaseRequisitionLine, ...]:
    return tuple(
        db.scalars(
            select(PurchaseRequisitionLine)
            .where(
                PurchaseRequisitionLine.tenant_id == tenant_id,
                PurchaseRequisitionLine.requisition_id == requisition_id,
            )
            .order_by(PurchaseRequisitionLine.line_number)
        ).all()
    )


def _sourcing_event(
    db: Session, tenant_id: UUID, event_id: UUID, *, lock: bool = False
) -> SourcingEvent:
    statement = select(SourcingEvent).where(
        SourcingEvent.tenant_id == tenant_id, SourcingEvent.id == event_id
    )
    if lock:
        statement = statement.with_for_update()
    return _one(db, statement, detail="sourcing event not found")


def _sourcing_lines(
    db: Session, tenant_id: UUID, event_id: UUID
) -> tuple[SourcingEventLine, ...]:
    return tuple(
        db.scalars(
            select(SourcingEventLine)
            .where(
                SourcingEventLine.tenant_id == tenant_id,
                SourcingEventLine.event_id == event_id,
            )
            .order_by(SourcingEventLine.line_number)
        ).all()
    )


def _criteria(event: SourcingEvent) -> tuple[EvaluationCriterion, ...]:
    documents = cast(list[dict[str, str]], json.loads(event.criteria_json))
    return tuple(
        EvaluationCriterion(
            code=document["code"],
            name=document["name"],
            weight=Decimal(document["weight"]),
        )
        for document in documents
    )


def _event_document(db: Session, event: SourcingEvent) -> dict[str, object]:
    return {
        "id": event.id,
        "number": event.event_number,
        "title": event.title,
        "method": event.method.value,
        "opens_at": event.opens_at,
        "closes_at": event.closes_at,
        "currency_code": event.currency_code,
        "criteria": [criterion.document() for criterion in _criteria(event)],
        "terms": event.terms,
        "source_requisition_id": event.source_requisition_id,
        "lines": [
            {
                "id": line.id,
                "position": line.line_number,
                "description": line.description,
                "quantity": str(line.quantity),
                "unit": line.unit,
                "source_requisition_line_id": line.source_requisition_line_id,
                "item_ref": line.item_ref,
                "target_unit_cost": (
                    str(line.target_unit_cost)
                    if line.target_unit_cost is not None
                    else None
                ),
                "requested_delivery_date": line.requested_delivery_date,
            }
            for line in _sourcing_lines(db, event.tenant_id, event.id)
        ],
    }


def mark_asked(db: Session, event: SourcingEvent) -> None:
    """Those planned are asked, once the request is sent out."""
    for invitation in db.scalars(
        select(SourcingInvitation).where(
            SourcingInvitation.tenant_id == event.tenant_id,
            SourcingInvitation.event_id == event.id,
            SourcingInvitation.status == InvitationStatus.PLANNED,
        )
    ):
        invitation.status = InvitationStatus.ASKED
        invitation.request_number = event.event_number
        invitation.request_title = event.title


def _score_document(
    criteria: tuple[EvaluationCriterion, ...], entry: BidScoreInput
) -> dict[str, object]:
    return {
        "bid_id": entry.bid_id,
        "scores": {code: str(value) for code, value in sorted(entry.scores.items())},
        "weighted_total": str(weighted_score(criteria, entry.scores)),
        "comments": entry.comments,
    }


def complete_evaluation(
    db: Session,
    *,
    scope: TenantScope,
    event_id: UUID,
    command: CompleteEvaluation,
) -> BidEvaluation:
    tenant_id = _tenant(scope)
    event = _sourcing_event(db, tenant_id, event_id, lock=True)
    if event.status != SourcingStatus.CLOSED:
        raise InvalidTransition("only a closed sourcing event can be evaluated")
    if db.scalar(
        select(BidEvaluation.id).where(
            BidEvaluation.tenant_id == tenant_id,
            BidEvaluation.event_id == event.id,
            BidEvaluation.set_aside_at.is_(None),
        )
    ):
        raise Conflict("the sourcing event already has an evaluation")
    bids = tuple(
        db.scalars(
            select(BidSubmission)
            .where(
                BidSubmission.tenant_id == tenant_id,
                BidSubmission.event_id == event.id,
                BidSubmission.status == BidStatus.SUBMITTED,
            )
            .with_for_update()
        ).all()
    )
    scores_by_bid = {entry.bid_id: entry for entry in command.bid_scores}
    if set(scores_by_bid) != {bid.id for bid in bids}:
        raise ContractError(
            "fault: evaluation must score every submitted bid exactly once"
        )
    criteria = _criteria(event)
    scored = [
        _score_document(criteria, scores_by_bid[bid.id])
        for bid in sorted(bids, key=lambda row: str(row.id))
    ]
    selected_document = next(
        document for document in scored if document["bid_id"] == command.selected_bid_id
    )
    content_document = {
        "event_id": event.id,
        "selected_bid_id": command.selected_bid_id,
        "scores": scored,
        "report": command.report,
        "evaluated_by_ref": command.evaluated_by_ref,
        "evaluated_at": command.evaluated_at,
    }
    evaluation = BidEvaluation(
        tenant_id=tenant_id,
        event_id=event.id,
        selected_bid_id=command.selected_bid_id,
        status=EvaluationStatus.COMPLETED,
        scores_json=documents.canonical(scored),
        selected_total_score=Decimal(cast(str, selected_document["weighted_total"])),
        report=command.report,
        evaluated_by_ref=command.evaluated_by_ref,
        evaluated_at=command.evaluated_at,
        content_sha256=digest_document(content_document),
    )
    db.add(evaluation)
    for bid in bids:
        bid.status = BidStatus.UNDER_EVALUATION
    event.status = SourcingStatus.EVALUATED
    db.flush()
    record_evidence(
        db,
        tenant_id=tenant_id,
        aggregate_kind="sourcing_event",
        aggregate_id=event.id,
        event_type="procurement.bid_evaluation_completed.v1",
        occurred_at=command.evaluated_at,
        actor_ref=command.evaluated_by_ref,
        details={
            "evaluation_id": evaluation.id,
            "selected_bid_id": evaluation.selected_bid_id,
            "content_sha256": evaluation.content_sha256,
        },
    )
    return evaluation


def apply_award_approval(
    db: Session,
    *,
    scope: TenantScope,
    evaluation_id: UUID,
    fact: ApprovalFact,
) -> AwardFact:
    tenant_id = _tenant(scope)
    evaluation = _one(
        db,
        select(BidEvaluation)
        .where(
            BidEvaluation.tenant_id == tenant_id,
            BidEvaluation.id == evaluation_id,
        )
        .with_for_update(),
        detail="bid evaluation not found",
    )
    if evaluation.status != EvaluationStatus.COMPLETED:
        raise InvalidTransition("evaluation is not awaiting award approval")
    fact.require_matches(
        subject_type="procurement.sourcing_award",
        subject_id=evaluation.id,
        content_sha256=evaluation.content_sha256,
    )
    event = _sourcing_event(db, tenant_id, evaluation.event_id, lock=True)
    selected = _one(
        db,
        select(BidSubmission)
        .where(
            BidSubmission.tenant_id == tenant_id,
            BidSubmission.id == evaluation.selected_bid_id,
        )
        .with_for_update(),
        detail="selected bid not found",
    )
    bids = tuple(
        db.scalars(
            select(BidSubmission)
            .where(
                BidSubmission.tenant_id == tenant_id,
                BidSubmission.event_id == event.id,
            )
            .with_for_update()
        ).all()
    )
    evaluation.status = EvaluationStatus.APPROVED
    evaluation.approval_decision_ref = fact.decision_ref
    evaluation.approved_at = fact.approved_at
    event.status = SourcingStatus.AWARDED
    event.awarded_at = fact.approved_at
    for bid in bids:
        # what was never sent, or is withdrawn, was not in the running
        if bid.status not in (BidStatus.DRAFT, BidStatus.WITHDRAWN):
            bid.status = (
                BidStatus.SELECTED if bid.id == selected.id else BidStatus.REJECTED
            )
    db.flush()
    record_evidence(
        db,
        tenant_id=tenant_id,
        aggregate_kind="sourcing_event",
        aggregate_id=event.id,
        event_type="procurement.sourcing_awarded.v1",
        occurred_at=fact.approved_at,
        source_ref=fact.decision_ref,
        details={"evaluation_id": evaluation.id, "selected_bid_id": selected.id},
    )
    return AwardFact(
        sourcing_event_id=event.id,
        evaluation_id=evaluation.id,
        bid_id=selected.id,
        supplier_ref=selected.supplier_ref,
        total=Money.of(selected.total_amount, currency(selected.currency_code)),
        approved_at=fact.approved_at,
    )


def _purchase_lines(
    db: Session, tenant_id: UUID, order_id: UUID, *, lock: bool = False
) -> tuple[PurchaseOrderLine, ...]:
    statement = (
        select(PurchaseOrderLine)
        .where(
            PurchaseOrderLine.tenant_id == tenant_id,
            PurchaseOrderLine.order_id == order_id,
        )
        .order_by(PurchaseOrderLine.line_number)
    )
    if lock:
        statement = statement.with_for_update()
    return tuple(db.scalars(statement).all())


def _validate_purchase_source(
    db: Session, tenant_id: UUID, command: CreatePurchaseOrder
) -> None:
    totals = purchase_totals(command.lines)
    requisition: PurchaseRequisition | None = None
    if command.source_requisition_id is not None:
        requisition = _requisition(
            db, tenant_id, command.source_requisition_id, lock=True
        )
        required_status = (
            RequisitionStatus.SOURCED
            if command.source_evaluation_id is not None
            else RequisitionStatus.APPROVED
        )
        if requisition.status != required_status:
            raise InvalidTransition("purchase source requisition is not approved")
        if requisition.currency_code != command.currency_code:
            raise Refused("purchase currency differs from the requisition")
        # above the estimate, a chosen quote has had its approval saying so
        if (
            command.source_evaluation_id is None
            and totals.subtotal.amount > requisition.total_estimated_amount
        ):
            raise Refused("purchase subtotal exceeds the requisition estimate")
        requisition_lines = _requisition_lines(db, tenant_id, requisition.id)
        if len(command.lines) != len(requisition_lines):
            raise Refused("purchase lines differ from the requisition")
        for purchase_line, requisition_line in zip(
            command.lines, requisition_lines, strict=True
        ):
            if purchase_line.quantity != requisition_line.quantity:
                raise Refused("purchase quantity differs from the requisition")
            if purchase_line.unit != requisition_line.unit:
                raise Refused("purchase unit differs from the requisition")
            if purchase_line.item_ref != requisition_line.item_ref:
                raise Refused("purchase item differs from the requisition")
            for field in ("expense_ref", "cost_center_ref", "subject_ref"):
                if getattr(purchase_line, field) != getattr(requisition_line, field):
                    raise Refused(f"purchase {field} differs from the requisition")
    if command.source_evaluation_id is not None:
        evaluation = _one(
            db,
            select(BidEvaluation)
            .where(
                BidEvaluation.tenant_id == tenant_id,
                BidEvaluation.id == command.source_evaluation_id,
            )
            .with_for_update(),
            detail="source bid evaluation not found",
        )
        if evaluation.status != EvaluationStatus.APPROVED:
            raise InvalidTransition("purchase source award is not approved")
        event = _sourcing_event(db, tenant_id, evaluation.event_id)
        if event.source_requisition_id != command.source_requisition_id:
            raise Refused("purchase sources do not belong to the same decision")
        selected = _one(
            db,
            select(BidSubmission)
            .where(
                BidSubmission.tenant_id == tenant_id,
                BidSubmission.id == evaluation.selected_bid_id,
                BidSubmission.event_id == evaluation.event_id,
            )
            .with_for_update(),
            detail="selected source bid not found",
        )
        if selected.status != BidStatus.SELECTED:
            raise InvalidTransition("awarded bid is not selected")
        if selected.supplier_ref != command.supplier_ref:
            raise Refused("purchase supplier differs from the award")
        if selected.currency_code != command.currency_code:
            raise Refused("purchase currency differs from the award")
        if totals.subtotal.amount != selected.total_amount:
            raise Refused("purchase subtotal differs from the awarded bid")
        awarded_lines = tuple(
            db.scalars(
                select(BidLine)
                .where(
                    BidLine.tenant_id == tenant_id,
                    BidLine.bid_id == selected.id,
                )
                .order_by(BidLine.line_number)
            ).all()
        )
        if len(command.lines) != len(awarded_lines):
            raise Refused("purchase lines differ from the awarded bid")
        sourcing_lines = {
            line.id: line for line in _sourcing_lines(db, tenant_id, event.id)
        }
        for purchase_line, awarded_line in zip(
            command.lines, awarded_lines, strict=True
        ):
            sourcing_line = sourcing_lines.get(awarded_line.sourcing_line_id)
            if sourcing_line is None:
                raise ContractError("fault: awarded bid line has no sourcing line")
            if purchase_line.quantity != awarded_line.quantity:
                raise Refused("purchase quantity differs from the awarded bid")
            if purchase_line.unit != sourcing_line.unit:
                raise Refused("purchase unit differs from the awarded sourcing line")
            if purchase_line.unit_price.amount != awarded_line.unit_price:
                raise Refused("purchase unit price differs from the awarded bid")
            if purchase_line.item_ref != sourcing_line.item_ref:
                raise Refused("purchase item differs from the awarded sourcing line")


def _add_purchase_lines(
    db: Session,
    *,
    tenant_id: UUID,
    order_id: UUID,
    command: CreatePurchaseOrder,
) -> None:
    for position, line in enumerate(command.lines, start=1):
        db.add(
            PurchaseOrderLine(
                tenant_id=tenant_id,
                order_id=order_id,
                line_number=position,
                description=line.description,
                quantity_ordered=line.quantity,
                quantity_received=Decimal("0"),
                unit=line.unit,
                unit_price=line.unit_price.amount,
                line_amount=line.line_total.amount,
                tax_amount=line.tax.amount,
                item_ref=line.item_ref,
                expense_ref=line.expense_ref,
                asset_ref=line.asset_ref,
                cost_center_ref=line.cost_center_ref,
                subject_ref=line.subject_ref,
                expected_delivery_date=line.expected_delivery_date,
            )
        )


def create_purchase_order(
    db: Session,
    *,
    scope: TenantScope,
    command: CreatePurchaseOrder,
    recorded_at: datetime,
) -> PurchaseOrder:
    _aware("recorded_at", recorded_at)
    tenant_id = _tenant(scope)
    _validate_purchase_source(db, tenant_id, command)
    totals = purchase_totals(command.lines)
    order = PurchaseOrder(
        tenant_id=tenant_id,
        order_number=command.order_number,
        supplier_ref=command.supplier_ref,
        ordered_on=command.ordered_on,
        expected_delivery_date=command.expected_delivery_date,
        currency_code=command.currency_code,
        subtotal=totals.subtotal.amount,
        tax_amount=totals.tax.amount,
        total_amount=totals.total.amount,
        source_requisition_id=command.source_requisition_id,
        source_evaluation_id=command.source_evaluation_id,
        created_by_ref=command.created_by_ref,
        ship_to_ref=command.ship_to_ref,
        terms=command.terms,
        created_at=recorded_at,
        updated_at=recorded_at,
    )
    from dotmac_kernel.db import conflict_savepoint

    try:
        with conflict_savepoint(db), sources.own_lines():
            sources.carry_project(db, order)
            db.add(order)
            db.flush()
            _add_purchase_lines(
                db, tenant_id=tenant_id, order_id=order.id, command=command
            )
            db.flush()
            record_evidence(
                db,
                tenant_id=tenant_id,
                aggregate_kind="purchase_order",
                aggregate_id=order.id,
                event_type="procurement.purchase_order_created.v1",
                occurred_at=recorded_at,
                actor_ref=command.created_by_ref,
                details={
                    "order_number": order.order_number,
                    "total": str(order.total_amount),
                    "currency_code": order.currency_code,
                },
            )
    except IntegrityError as exc:
        raise Conflict("purchase order number or source already committed") from exc
    return order


__all__ = [
    "apply_award_approval",
    "complete_evaluation",
    "create_purchase_order",
]
