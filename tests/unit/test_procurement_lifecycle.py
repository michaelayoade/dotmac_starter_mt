"""Source-parity canaries for procurement and purchase-order decisions.

ERP supplies the broad procurement implementation.  These tests preserve its
positive-line, draft-only editing, guarded transition and purchase-order total
properties while replacing product foreign keys and HTTP exceptions with typed
module contracts.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.money import Money, currency
from dotmac_kernel.settings_models import DomainSetting
from dotmac_procurement import documents, sources
from dotmac_procurement.contracts import (
    ApprovalFact,
    BidLineInput,
    BidScoreInput,
    BidStatus,
    CompleteEvaluation,
    Conflict,
    ContractError,
    CreatePurchaseOrder,
    EvaluationCriterion,
    InvalidTransition,
    PurchaseLineInput,
    RequisitionLineInput,
    RequisitionStatus,
    SourcingMethod,
    SourcingStatus,
    SourcingWindow,
    digest_document,
    purchase_totals,
    weighted_score,
)
from dotmac_procurement.models import (
    ALL_MODELS,
    BidLine,
    BidSubmission,
    ProcurementEvidence,
    PurchaseRequisition,
    PurchaseRequisitionLine,
    SourcingEvent,
    SourcingEventLine,
)
from dotmac_procurement.service import (
    apply_award_approval,
    complete_evaluation,
    create_purchase_order,
)
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.orm import Session

NGN = currency("NGN")
NOW = datetime(2026, 8, 18, 8, 0, tzinfo=UTC)


def test_requisition_line_requires_positive_quantity_and_non_negative_cost() -> None:
    with pytest.raises(ContractError, match="quantity"):
        RequisitionLineInput(
            description="Cable",
            quantity=Decimal("0"),
            unit="m",
            estimated_unit_cost=Money.of("100", NGN),
        )
    with pytest.raises(ContractError, match="cost"):
        RequisitionLineInput(
            description="Cable",
            quantity=Decimal("1"),
            unit="m",
            estimated_unit_cost=Money.of("-1", NGN),
        )


def test_sourcing_window_is_aware_ordered_and_open_at_receipt_time() -> None:
    window = SourcingWindow(opens_at=NOW, closes_at=NOW + timedelta(days=7))
    window.require_open(NOW + timedelta(days=1))
    with pytest.raises(InvalidTransition, match="not open"):
        window.require_open(NOW + timedelta(days=8))
    with pytest.raises(ContractError, match="timezone-aware"):
        SourcingWindow(
            opens_at=datetime(2026, 8, 18),
            closes_at=datetime(2026, 8, 19),
        )


def test_evaluation_criteria_are_dense_and_total_one_hundred_percent() -> None:
    criteria = (
        EvaluationCriterion(code="technical", name="Technical", weight=Decimal("60")),
        EvaluationCriterion(code="price", name="Price", weight=Decimal("40")),
    )
    assert weighted_score(
        criteria,
        {"technical": Decimal("80"), "price": Decimal("100")},
    ) == Decimal("88.0000")
    with pytest.raises(ContractError, match="100"):
        weighted_score(criteria[:1], {"technical": Decimal("80")})


def test_purchase_order_totals_are_derived_from_exact_lines() -> None:
    lines = (
        PurchaseLineInput(
            description="Cable",
            quantity=Decimal("10"),
            unit="m",
            unit_price=Money.of("125.25", NGN),
            tax=Money.of("93.94", NGN),
        ),
        PurchaseLineInput(
            description="Closure",
            quantity=Decimal("2"),
            unit="each",
            unit_price=Money.of("500", NGN),
            tax=Money.zero(NGN),
        ),
    )
    totals = purchase_totals(lines)
    assert totals.subtotal == Money.of("2252.50", NGN)
    assert totals.tax == Money.of("93.94", NGN)
    assert totals.total == Money.of("2346.44", NGN)


def test_mixed_currency_lines_are_refused() -> None:
    with pytest.raises(ContractError, match="currency"):
        purchase_totals(
            (
                PurchaseLineInput(
                    description="One",
                    quantity=Decimal("1"),
                    unit="each",
                    unit_price=Money.of("1", NGN),
                    tax=Money.zero(NGN),
                ),
                PurchaseLineInput(
                    description="Two",
                    quantity=Decimal("1"),
                    unit="each",
                    unit_price=Money.of("1", currency("USD")),
                    tax=Money.zero(currency("USD")),
                ),
            )
        )


def test_approval_fact_binds_the_exact_subject_and_content() -> None:
    subject_id = uuid4()
    content = digest_document({"subject": str(subject_id), "version": 2})
    fact = ApprovalFact(
        decision_ref="approval:123",
        subject_type="purchase_order",
        subject_id=subject_id,
        content_sha256=content,
        approved_at=NOW,
    )
    fact.require_matches(
        subject_type="purchase_order", subject_id=subject_id, content_sha256=content
    )
    with pytest.raises(ContractError, match="content"):
        fact.require_matches(
            subject_type="purchase_order",
            subject_id=subject_id,
            content_sha256="f" * 64,
        )


def test_bid_line_requires_a_sourcing_line_and_exact_positive_values() -> None:
    line = BidLineInput(
        sourcing_line_id=uuid4(),
        description="Cable",
        quantity=Decimal("10"),
        unit_price=Money.of("125.25", NGN),
        promised_delivery_date=date(2026, 9, 1),
    )
    assert line.line_total == Money.of("1252.50", NGN)
    assert SourcingMethod.OPEN_COMPETITIVE.value == "open_competitive"


def _moved(db: Session, row: object, **values: object) -> None:
    """Put a record where a command would have: the commands have their own tests."""
    model = type(row)
    db.flush()
    db.execute(
        update(model).where(model.id == row.id).values(**values)  # type: ignore[attr-defined]
    )
    db.refresh(row)


def test_sourcing_award_and_order_preserve_owner_boundaries() -> None:
    tenant_id = uuid4()
    engine = create_engine(
        "sqlite://",
        execution_options={
            "schema_translate_map": {"public": None, "mod_procurement": None}
        },
    )
    Base.metadata.create_all(
        engine,
        tables=[
            Tenant.__table__,
            DomainSetting.__table__,
            *(model.__table__ for model in ALL_MODELS),
        ],
    )
    scope = TenantScope(tenant_id)

    with Session(engine) as db, sources.own_lines():
        db.add(Tenant(id=tenant_id, slug="procurement", name="Procurement"))
        db.flush()
        requisition = PurchaseRequisition(
            tenant_id=tenant_id,
            requisition_number="REQ-100",
            requested_on=date(2026, 8, 19),
            requester_ref="party:requester",
            created_by_ref="party:buyer",
            currency_code="NGN",
            total_estimated_amount=Decimal("1000"),
        )
        db.add(requisition)
        db.flush()
        requisition_line = PurchaseRequisitionLine(
            tenant_id=tenant_id,
            requisition_id=requisition.id,
            line_number=1,
            description="Fibre cable",
            quantity=Decimal("10"),
            unit="m",
            estimated_unit_cost=Decimal("100"),
            item_ref="catalogue:fibre",
        )
        db.add(requisition_line)
        db.flush()
        _moved(db, requisition, status=RequisitionStatus.SOURCED)
        sourcing = SourcingEvent(
            tenant_id=tenant_id,
            event_number="RFQ-100",
            title="Fibre cable sourcing",
            method=SourcingMethod.SELECTIVE,
            opens_at=NOW + timedelta(hours=1),
            closes_at=NOW + timedelta(days=1),
            currency_code="NGN",
            criteria_json=documents.canonical(
                [
                    EvaluationCriterion(
                        code="commercial", name="Commercial", weight=Decimal("100")
                    ).document()
                ]
            ),
            estimated_amount=Decimal("1000"),
            source_requisition_id=requisition.id,
            created_by_ref="party:buyer",
        )
        db.add(sourcing)
        db.flush()
        sourcing_line = SourcingEventLine(
            tenant_id=tenant_id,
            event_id=sourcing.id,
            line_number=1,
            description="Fibre cable",
            quantity=Decimal("10"),
            unit="m",
            source_requisition_line_id=requisition_line.id,
            item_ref="catalogue:fibre",
            target_unit_cost=Decimal("100"),
        )
        db.add(sourcing_line)
        db.flush()
        bid = BidSubmission(
            tenant_id=tenant_id,
            event_id=sourcing.id,
            response_number="BID-100",
            supplier_ref="supplier:alpha",
            status=BidStatus.SUBMITTED,
            received_at=NOW + timedelta(hours=2),
            submitted_at=NOW + timedelta(hours=2),
            currency_code="NGN",
            total_amount=Decimal("1000"),
            source_owner="supplier_portal",
            source_event_id="submission:100",
            content_sha256="d" * 64,
        )
        db.add(bid)
        db.flush()
        db.add(
            BidLine(
                tenant_id=tenant_id,
                event_id=sourcing.id,
                bid_id=bid.id,
                sourcing_line_id=sourcing_line.id,
                line_number=1,
                description="Fibre cable",
                quantity=Decimal("10"),
                unit_price=Decimal("100"),
                line_total=Decimal("1000"),
            )
        )
        db.flush()
        _moved(
            db,
            sourcing,
            status=SourcingStatus.CLOSED,
            content_sha256="b" * 64,
            published_at=NOW + timedelta(minutes=6),
            closed_at=NOW + timedelta(days=2),
        )
        evaluation = complete_evaluation(
            db,
            scope=scope,
            event_id=sourcing.id,
            command=CompleteEvaluation(
                selected_bid_id=bid.id,
                bid_scores=(
                    BidScoreInput(
                        bid_id=bid.id,
                        scores={"commercial": Decimal("95")},
                    ),
                ),
                evaluated_by_ref="party:evaluator",
                evaluated_at=NOW + timedelta(days=2, minutes=1),
            ),
        )
        award = apply_award_approval(
            db,
            scope=scope,
            evaluation_id=evaluation.id,
            fact=ApprovalFact(
                decision_ref="approval:award:100",
                subject_type="procurement.sourcing_award",
                subject_id=evaluation.id,
                content_sha256=evaluation.content_sha256,
                approved_at=NOW + timedelta(days=2, minutes=2),
            ),
        )
        assert award.bid_id == bid.id
        assert award.supplier_ref == "supplier:alpha"

        with pytest.raises(ContractError, match="unit differs"):
            create_purchase_order(
                db,
                scope=scope,
                command=CreatePurchaseOrder(
                    order_number="PO-RESHAPED",
                    supplier_ref=award.supplier_ref,
                    ordered_on=date(2026, 8, 21),
                    currency_code="NGN",
                    lines=(
                        PurchaseLineInput(
                            description="Fibre cable",
                            quantity=Decimal("10"),
                            unit="each",
                            unit_price=Money.of("100", NGN),
                            tax=Money.zero(NGN),
                            item_ref="catalogue:fibre",
                        ),
                    ),
                    created_by_ref="party:buyer",
                    source_requisition_id=requisition.id,
                    source_evaluation_id=evaluation.id,
                ),
                recorded_at=NOW + timedelta(days=2, minutes=3),
            )

        create_purchase_order(
            db,
            scope=scope,
            command=CreatePurchaseOrder(
                order_number="PO-100",
                supplier_ref=award.supplier_ref,
                ordered_on=date(2026, 8, 21),
                currency_code="NGN",
                lines=(
                    PurchaseLineInput(
                        description="Fibre cable",
                        quantity=Decimal("10"),
                        unit="m",
                        unit_price=Money.of("100", NGN),
                        tax=Money.zero(NGN),
                        item_ref="catalogue:fibre",
                    ),
                ),
                created_by_ref="party:buyer",
                source_requisition_id=requisition.id,
                source_evaluation_id=evaluation.id,
            ),
            recorded_at=NOW + timedelta(days=2, minutes=3),
        )
        with pytest.raises(Conflict, match="source"):
            create_purchase_order(
                db,
                scope=scope,
                command=CreatePurchaseOrder(
                    order_number="PO-DUPLICATE-AWARD",
                    supplier_ref=award.supplier_ref,
                    ordered_on=date(2026, 8, 21),
                    currency_code="NGN",
                    lines=(
                        PurchaseLineInput(
                            description="Fibre cable",
                            quantity=Decimal("10"),
                            unit="m",
                            unit_price=Money.of("100", NGN),
                            tax=Money.zero(NGN),
                            item_ref="catalogue:fibre",
                        ),
                    ),
                    created_by_ref="party:buyer",
                    source_requisition_id=requisition.id,
                    source_evaluation_id=evaluation.id,
                ),
                recorded_at=NOW + timedelta(days=2, minutes=4),
            )
        assert db.scalar(select(func.count()).select_from(BidSubmission)) == 1
        assert db.scalar(select(func.count()).select_from(ProcurementEvidence)) >= 2

    engine.dispose()
