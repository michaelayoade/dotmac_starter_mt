"""Tenant-only persistence for procurement decisions and evidence."""

from __future__ import annotations

import enum
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Any, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    THROUGH_PARENT,
    Record,
    action,
    amount,
    asked,
    choice,
    currency,
    day,
    existing,
    flag,
    kept,
    kind,
    lets_go,
    link,
    link_outside,
    moment,
    named_by,
    none,
    quantity,
    reference,
    removed_only,
    shown_to,
    steps,
    takes_access,
    text,
    whole,
)
from dotmac_kernel.models import Base, Party, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.needs import must
from dotmac_kernel.party_held import holds, ignored, says
from dotmac_kernel.record_numbers import numbered
from dotmac_kernel.web_surfaces import INSTALLER
from dotmac_party import module as _party  # noqa: F401  (declares "party")
from sqlalchemy import (
    CheckConstraint,
    ColumnDefault,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Table,
    Text,
    UniqueConstraint,
    Uuid,
    and_,
    event,
    select,
)
from sqlalchemy.orm import Mapped, foreign, mapped_column, relationship

from dotmac_procurement.contracts import (
    BidStatus,
    ChangeStatus,
    EvaluationStatus,
    InvitationStatus,
    PurchaseOrderStatus,
    ReceiptStatus,
    RequisitionStatus,
    ReturnStatus,
    SourcingMethod,
    SourcingStatus,
    VendorPersonStatus,
)
from dotmac_procurement.settings import ORDER_NEEDS_APPROVAL

SCHEMA = module_schema("procurement")
MONEY = Numeric(20, 6)
QUANTITY = Numeric(20, 6)
#: An order that still stands, which holds its old number (also in pc_0018).
_OLD_STANDS = "old_number IS NOT NULL AND old_number <> '' AND status <> 'cancelled'"


def _enum(enum_cls: type[Enum], name: str) -> sa.Enum:
    return sa.Enum(
        enum_cls,
        name=name,
        native_enum=False,
        values_callable=lambda members: [member.value for member in members],
        create_constraint=True,
    )


class PurchaseRequisition(Base, TimestampMixin):
    __tablename__ = "purchase_requisitions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_purchase_requisitions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "requisition_number",
            name="uq_purchase_requisitions_tenant_number",
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_event_id",
            name="uq_purchase_requisitions_source",
        ),
        Index("ix_purchase_requisitions_tenant_status", "tenant_id", "status"),
        CheckConstraint(
            "total_estimated_amount >= 0",
            name="ck_purchase_requisitions_total_non_negative",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    requisition_number: Mapped[str] = mapped_column(String(80), nullable=False)
    requested_on: Mapped[date] = mapped_column(Date(), nullable=False)
    requester_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    material_request_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    material_request_name: Mapped[str | None] = mapped_column(String(40), nullable=True)
    #: The low stock level this was asked for.
    stock_level_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    stock_level_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: The project this is bought for, with the name it had; its order takes it.
    project_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    project_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_by_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    urgency: Mapped[str] = mapped_column(String(40), nullable=False, default="normal")
    justification: Mapped[str | None] = mapped_column(Text(), nullable=True)
    #: Another application's words about it, at any moment; never part of what
    #: an approver signs.
    other_says: Mapped[str | None] = mapped_column(Text(), nullable=True)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    total_estimated_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0")
    )
    status: Mapped[RequisitionStatus] = mapped_column(
        _enum(RequisitionStatus, "procurement_requisition_status"),
        nullable=False,
        default=RequisitionStatus.DRAFT,
        server_default=RequisitionStatus.DRAFT.value,
    )
    source_owner: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_event_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    budget_authorization_ref: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    budget_authorized_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    approval_decision_ref: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PurchaseRequisitionLine(Base, TimestampMixin):
    __tablename__ = "purchase_requisition_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_purchase_requisition_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "requisition_id",
            "line_number",
            name="uq_purchase_requisition_lines_position",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "requisition_id"],
            [
                f"{SCHEMA}.purchase_requisitions.tenant_id",
                f"{SCHEMA}.purchase_requisitions.id",
            ],
            ondelete="CASCADE",
            name="fk_purchase_requisition_lines_tenant_requisition",
        ),
        CheckConstraint("quantity > 0", name="ck_requisition_lines_quantity_positive"),
        CheckConstraint(
            "estimated_unit_cost >= 0",
            name="ck_requisition_lines_unit_cost_non_negative",
        ),
        CheckConstraint(
            "estimated_total >= 0", name="ck_requisition_lines_total_non_negative"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    requisition_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    description: Mapped[str] = mapped_column(Text(), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(QUANTITY, nullable=False)
    unit: Mapped[str] = mapped_column(String(40), nullable=False)
    estimated_unit_cost: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    estimated_total: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0")
    )
    item_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    item_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expense_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cost_center_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subject_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    requested_delivery_date: Mapped[date | None] = mapped_column(Date(), nullable=True)


class SourcingEvent(Base, TimestampMixin):
    __tablename__ = "sourcing_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_sourcing_events_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "event_number", name="uq_sourcing_events_tenant_number"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_requisition_id"],
            [
                f"{SCHEMA}.purchase_requisitions.tenant_id",
                f"{SCHEMA}.purchase_requisitions.id",
            ],
            ondelete="RESTRICT",
            name="fk_sourcing_events_tenant_requisition",
        ),
        Index("ix_sourcing_events_tenant_status", "tenant_id", "status"),
        CheckConstraint("closes_at > opens_at", name="ck_sourcing_events_window"),
        CheckConstraint(
            "estimated_amount >= 0", name="ck_sourcing_events_estimate_non_negative"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    event_number: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False)
    #: Quotes are not seen while it takes them; said when it goes out.
    amounts_sealed: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=True, server_default="true"
    )
    #: The project the work belongs to, with the name it had.
    project_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    project_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    method: Mapped[SourcingMethod] = mapped_column(
        _enum(SourcingMethod, "procurement_sourcing_method"),
        nullable=False,
        default=SourcingMethod.SELECTIVE,
    )
    status: Mapped[SourcingStatus] = mapped_column(
        _enum(SourcingStatus, "procurement_sourcing_status"),
        nullable=False,
        default=SourcingStatus.DRAFT,
        server_default=SourcingStatus.DRAFT.value,
    )
    opens_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closes_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    criteria_json: Mapped[str] = mapped_column(Text(), nullable=False, default="")
    terms: Mapped[str | None] = mapped_column(Text(), nullable=True)
    estimated_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal(0)
    )
    source_requisition_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    created_by_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    awarded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SourcingEventLine(Base, TimestampMixin):
    __tablename__ = "sourcing_event_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_sourcing_event_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "event_id",
            "id",
            name="uq_sourcing_event_lines_tenant_event_id",
        ),
        UniqueConstraint(
            "tenant_id",
            "event_id",
            "line_number",
            name="uq_sourcing_event_lines_position",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id"],
            [f"{SCHEMA}.sourcing_events.tenant_id", f"{SCHEMA}.sourcing_events.id"],
            ondelete="CASCADE",
            name="fk_sourcing_event_lines_tenant_event",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_requisition_line_id"],
            [
                f"{SCHEMA}.purchase_requisition_lines.tenant_id",
                f"{SCHEMA}.purchase_requisition_lines.id",
            ],
            ondelete="RESTRICT",
            name="fk_sourcing_event_lines_tenant_requisition_line",
        ),
        CheckConstraint("quantity > 0", name="ck_sourcing_event_lines_quantity"),
        CheckConstraint(
            "target_unit_cost IS NULL OR target_unit_cost >= 0",
            name="ck_sourcing_event_lines_target_cost",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    description: Mapped[str] = mapped_column(Text(), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(QUANTITY, nullable=False)
    unit: Mapped[str] = mapped_column(String(40), nullable=False)
    source_requisition_line_id: Mapped[UUID | None] = mapped_column(
        Uuid(), nullable=True
    )
    item_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    item_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    asset_category_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    asset_category_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    target_unit_cost: Mapped[Decimal | None] = mapped_column(MONEY, nullable=True)
    requested_delivery_date: Mapped[date | None] = mapped_column(Date(), nullable=True)


class SourcingInvitation(Base, TimestampMixin):
    __tablename__ = "sourcing_invitations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "supplier_party_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_sourcing_invitations_supplier_party",
        ),
        UniqueConstraint(
            "tenant_id", "id", name="uq_sourcing_invitations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "event_id",
            "supplier_ref",
            name="uq_sourcing_invitations_supplier",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id"],
            [f"{SCHEMA}.sourcing_events.tenant_id", f"{SCHEMA}.sourcing_events.id"],
            ondelete="CASCADE",
            name="fk_sourcing_invitations_tenant_event",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    supplier_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    supplier_party_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    invited_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=sa.func.now()
    )
    invited_by_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    status: Mapped[InvitationStatus] = mapped_column(
        _enum(InvitationStatus, "procurement_invitation_status"),
        nullable=False,
        default=InvitationStatus.PLANNED,
        server_default="planned",
    )
    request_number: Mapped[str | None] = mapped_column(String(100), nullable=True)
    request_title: Mapped[str | None] = mapped_column(String(240), nullable=True)


class BidSubmission(Base, TimestampMixin):
    __tablename__ = "bid_submissions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "supplier_party_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_bid_submissions_supplier_party",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_bid_submissions_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "event_id", "id", name="uq_bid_submissions_tenant_event_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "event_id",
            "supplier_ref",
            name="uq_bid_submissions_supplier_event",
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_event_id",
            name="uq_bid_submissions_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id"],
            [f"{SCHEMA}.sourcing_events.tenant_id", f"{SCHEMA}.sourcing_events.id"],
            ondelete="CASCADE",
            name="fk_bid_submissions_tenant_event",
        ),
        CheckConstraint("total_amount >= 0", name="ck_bid_submissions_total"),
        Index("ix_bid_submissions_tenant_event", "tenant_id", "event_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    response_number: Mapped[str] = mapped_column(String(80), nullable=False)
    supplier_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    supplier_party_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    status: Mapped[BidStatus] = mapped_column(
        _enum(BidStatus, "procurement_bid_status"),
        nullable=False,
        default=BidStatus.DRAFT,
        server_default=BidStatus.DRAFT.value,
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=sa.func.now()
    )
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False, default="")
    total_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal(0)
    )
    validity_days: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    delivery_period_days: Mapped[int | None] = mapped_column(Integer(), nullable=True)
    technical_proposal: Mapped[str | None] = mapped_column(Text(), nullable=True)
    terms: Mapped[str | None] = mapped_column(Text(), nullable=True)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    source_event_id: Mapped[str] = mapped_column(
        String(255), nullable=False, default=""
    )
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    request_title: Mapped[str | None] = mapped_column(String(240), nullable=True)
    #: who of the staff typed it; nobody's for a vendor's own
    typed_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    withdrawn_reason: Mapped[str | None] = mapped_column(String(1000), nullable=True)


class BidLine(Base, TimestampMixin):
    __tablename__ = "bid_lines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bid_lines_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "bid_id", "line_number", name="uq_bid_lines_position"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id", "bid_id"],
            [
                f"{SCHEMA}.bid_submissions.tenant_id",
                f"{SCHEMA}.bid_submissions.event_id",
                f"{SCHEMA}.bid_submissions.id",
            ],
            ondelete="CASCADE",
            name="fk_bid_lines_tenant_event_bid",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id", "sourcing_line_id"],
            [
                f"{SCHEMA}.sourcing_event_lines.tenant_id",
                f"{SCHEMA}.sourcing_event_lines.event_id",
                f"{SCHEMA}.sourcing_event_lines.id",
            ],
            ondelete="RESTRICT",
            name="fk_bid_lines_tenant_event_sourcing_line",
        ),
        CheckConstraint("quantity > 0", name="ck_bid_lines_quantity"),
        CheckConstraint("unit_price >= 0", name="ck_bid_lines_unit_price"),
        CheckConstraint("line_total >= 0", name="ck_bid_lines_total"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, default=uuid4)
    bid_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sourcing_line_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer(), nullable=False, default=0)
    description: Mapped[str] = mapped_column(Text(), nullable=False, default="")
    quantity: Mapped[Decimal] = mapped_column(
        QUANTITY, nullable=False, default=Decimal(1)
    )
    unit_price: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    line_total: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal(0)
    )
    promised_delivery_date: Mapped[date | None] = mapped_column(Date(), nullable=True)


class BidEvaluation(Base, TimestampMixin):
    __tablename__ = "bid_evaluations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bid_evaluations_tenant_id_id"),
        # one choice stands; earlier rounds stay, set aside
        Index(
            "uq_bid_evaluations_standing",
            "tenant_id",
            "event_id",
            unique=True,
            postgresql_where=text("set_aside_at IS NULL"),
            sqlite_where=text("set_aside_at IS NULL"),
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id"],
            [f"{SCHEMA}.sourcing_events.tenant_id", f"{SCHEMA}.sourcing_events.id"],
            ondelete="CASCADE",
            name="fk_bid_evaluations_tenant_event",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "event_id", "selected_bid_id"],
            [
                f"{SCHEMA}.bid_submissions.tenant_id",
                f"{SCHEMA}.bid_submissions.event_id",
                f"{SCHEMA}.bid_submissions.id",
            ],
            ondelete="RESTRICT",
            name="fk_bid_evaluations_tenant_event_bid",
        ),
        CheckConstraint(
            "selected_total_score >= 0 AND selected_total_score <= 100",
            name="ck_bid_evaluations_score",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    selected_bid_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    status: Mapped[EvaluationStatus] = mapped_column(
        _enum(EvaluationStatus, "procurement_evaluation_status"),
        nullable=False,
        default=EvaluationStatus.COMPLETED,
        server_default=EvaluationStatus.COMPLETED.value,
    )
    scores_json: Mapped[str] = mapped_column(Text(), nullable=False)
    selected_total_score: Mapped[Decimal] = mapped_column(
        Numeric(10, 4), nullable=False
    )
    report: Mapped[str | None] = mapped_column(Text(), nullable=True)
    evaluated_by_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    #: "Choose again": this round is kept, and another may be made.
    set_aside_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    approval_decision_ref: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PurchaseOrder(Base, TimestampMixin):
    __tablename__ = "purchase_orders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_purchase_orders_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "order_number", name="uq_purchase_orders_tenant_number"
        ),
        # once among the supplier's orders that still stand
        Index(
            "uq_purchase_orders_old_number",
            "tenant_id",
            "supplier_party_id",
            "old_number",
            unique=True,
            postgresql_where=sa.text(_OLD_STANDS),
            sqlite_where=sa.text(_OLD_STANDS),
        ),
        UniqueConstraint(
            "tenant_id",
            "source_requisition_id",
            name="uq_purchase_orders_tenant_requisition_source",
        ),
        UniqueConstraint(
            "tenant_id",
            "source_evaluation_id",
            name="uq_purchase_orders_tenant_evaluation_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_requisition_id"],
            [
                f"{SCHEMA}.purchase_requisitions.tenant_id",
                f"{SCHEMA}.purchase_requisitions.id",
            ],
            ondelete="RESTRICT",
            name="fk_purchase_orders_tenant_requisition",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_evaluation_id"],
            [
                f"{SCHEMA}.bid_evaluations.tenant_id",
                f"{SCHEMA}.bid_evaluations.id",
            ],
            ondelete="RESTRICT",
            name="fk_purchase_orders_tenant_evaluation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "supplier_party_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_purchase_orders_supplier_party",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "contract_id"],
            [
                "mod_procurement.supplier_contracts.tenant_id",
                "mod_procurement.supplier_contracts.id",
            ],
            name="fk_purchase_orders_contract",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "subtotal >= 0 AND tax_amount >= 0 AND total_amount >= 0",
            name="ck_purchase_orders_totals",
        ),
        Index("ix_purchase_orders_tenant_status", "tenant_id", "status"),
        Index("ix_purchase_orders_contract_id", "tenant_id", "contract_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    order_number: Mapped[str] = mapped_column(String(80), nullable=False)
    #: Kept as history; the supplier is the Party below.
    supplier_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    #: What it was numbered where it came from; kept, never a number of ours.
    old_number: Mapped[str | None] = mapped_column(String(80))
    #: Words only: what the order had there. Nothing counts with it.
    old_order_figures: Mapped[str | None] = mapped_column(Text())
    supplier_party_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The project the work belongs to, with the name it had.
    project_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    project_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: Goes up with each approved change order.
    version: Mapped[int] = mapped_column(
        Integer(), nullable=False, default=1, server_default="1"
    )
    ordered_on: Mapped[date] = mapped_column(Date(), nullable=False)
    expected_delivery_date: Mapped[date | None] = mapped_column(Date(), nullable=True)
    currency_code: Mapped[str] = mapped_column(String(3), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0")
    )
    tax_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0")
    )
    total_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0")
    )
    status: Mapped[PurchaseOrderStatus] = mapped_column(
        _enum(PurchaseOrderStatus, "procurement_purchase_order_status"),
        nullable=False,
        default=PurchaseOrderStatus.DRAFT,
        server_default=PurchaseOrderStatus.DRAFT.value,
    )
    source_requisition_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: The contract this is ordered under, if any.
    contract_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    source_evaluation_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    created_by_ref: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    ship_to_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    terms: Mapped[str | None] = mapped_column(Text(), nullable=True)
    content_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    approval_decision_ref: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class PurchaseOrderLine(Base, TimestampMixin):
    __tablename__ = "purchase_order_lines"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_purchase_order_lines_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "order_id",
            "line_number",
            name="uq_purchase_order_lines_position",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            [f"{SCHEMA}.purchase_orders.tenant_id", f"{SCHEMA}.purchase_orders.id"],
            ondelete="CASCADE",
            name="fk_purchase_order_lines_tenant_order",
        ),
        CheckConstraint(
            # zero: taken out by a change order
            "quantity_ordered >= 0",
            name="ck_purchase_order_lines_quantity",
        ),
        CheckConstraint(
            # How far above the order a receipt may go is a setting.
            "quantity_received >= 0",
            name="ck_purchase_order_lines_received",
        ),
        CheckConstraint(
            "unit_price >= 0 AND line_amount >= 0 AND tax_amount >= 0",
            name="ck_purchase_order_lines_totals",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    order_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer(), nullable=False)
    description: Mapped[str] = mapped_column(Text(), nullable=False)
    quantity_ordered: Mapped[Decimal] = mapped_column(QUANTITY, nullable=False)
    quantity_received: Mapped[Decimal] = mapped_column(
        QUANTITY, nullable=False, default=Decimal("0"), server_default="0"
    )
    unit: Mapped[str] = mapped_column(String(40), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(MONEY, nullable=False)
    line_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0")
    )
    tax_amount: Mapped[Decimal] = mapped_column(
        MONEY, nullable=False, default=Decimal("0")
    )
    item_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    item_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    asset_category_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    asset_category_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    expense_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    asset_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    cost_center_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    subject_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    expected_delivery_date: Mapped[date | None] = mapped_column(Date(), nullable=True)
    #: The line's own project, with its name; empty: the order's.
    project_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    project_name: Mapped[str | None] = mapped_column(String(200), nullable=True)


class ReceiptObservationRecord(Base, TimestampMixin):
    __tablename__ = "receipt_observations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_receipt_observations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_event_id",
            name="uq_receipt_observations_source",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "order_id"],
            [f"{SCHEMA}.purchase_orders.tenant_id", f"{SCHEMA}.purchase_orders.id"],
            ondelete="CASCADE",
            name="fk_receipt_observations_tenant_order",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    order_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_owner: Mapped[str] = mapped_column(String(120), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    lines_json: Mapped[str] = mapped_column(Text(), nullable=False)


class ProcurementEvidence(Base, TimestampMixin):
    __tablename__ = "procurement_evidence"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_procurement_evidence_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "aggregate_kind",
            "aggregate_id",
            "sequence",
            name="uq_procurement_evidence_sequence",
        ),
        Index(
            "ix_procurement_evidence_aggregate",
            "tenant_id",
            "aggregate_kind",
            "aggregate_id",
        ),
        CheckConstraint("sequence >= 1", name="ck_procurement_evidence_sequence"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    aggregate_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    aggregate_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer(), nullable=False)
    event_type: Mapped[str] = mapped_column(String(120), nullable=False)
    actor_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    payload_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    details_json: Mapped[str] = mapped_column(Text(), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


_SHOWN = Use.LIST | Use.FORM | Use.FILE
_SEEN = Use.LIST | Use.FILE


#: A person of a vendor, ticked for the portal by an administrator; asked on
#: every request. Nothing is seen until that is done.
_VENDOR_PERSON = named_by(
    "procurement.vendor_person",
    account="person_id",
    record="supplier_id",
    column="supplier_party_id",
    while_={"status": ("active",), "portal": (True,)},
    signed_in=True,
)
_ASKED = named_by(
    "procurement.quote_invitation",
    record="event_id",
    while_={"status": ("asked",)},
    held_by=_VENDOR_PERSON,
)
_ORDERED = ("approved", "partially_received", "received", "closed")


def _to_vendor(*fields: str, **more: Any) -> Any:
    return (shown_to(INSTALLER, fields=fields, **more),)


def _status_less(code: str, name: str, plural: str, **more: object) -> object:
    """A record whose status the module's own commands move; a form changes it
    while it is a draft."""
    return kind(
        code,
        name,
        read=f"procurement.{code}.read",
        change=f"procurement.{code}.change",
        lifecycle=none("changed by the module's own commands"),
        plural=plural,
        sees=THROUGH_PARENT if more.get("parent") else EVERYONE_WITH_THE_RIGHT,
        **more,  # type: ignore[arg-type]
    )


def _stepped(
    code: str,
    name: str,
    plural: str,
    actions: list[Any],
    left_otherwise: tuple[str, ...] = (),
    **more: Any,
) -> Any:
    """A request or an order: its status moves by these actions only."""
    return kind(
        code,
        name,
        read=f"procurement.{code}.read",
        change=f"procurement.{code}.change",
        lifecycle=steps(
            "status",
            start="draft",
            running=("draft",),
            actions=actions,
            left_otherwise=left_otherwise,
        ),
        plural=plural,
        sees=EVERYONE_WITH_THE_RIGHT,
        **more,
    )


def _move(
    kind_code: str,
    code: str,
    label: str,
    from_states: tuple[str, ...],
    to: str,
    **more: Any,
) -> Any:
    return action(
        code,
        label,
        right=f"procurement.{kind_code}.{code}",
        from_states=from_states,
        to=to,
        **more,
    )


def _make_bill(
    from_states: tuple[str, ...],
    right: str,
    field: str,
    undone_by: str = "",
    **more: Any,
) -> Any:
    """Payables' own create, asked with what is known filled in."""
    return action(
        "make_bill",
        "Make the bill",
        right=right,
        from_states=from_states,
        asks={"payables.supplier_bill.create": asked(fill={field: "id", **more})},
        needs=True,
        undone_by=undone_by,
    )


def _hand_in_presses(move: Any) -> tuple[Any, Any]:
    """The vendor's own: a draft of their invoice, or of an advance asked.
    Payables carries them out; without it they are not offered."""
    # a question's name stands for one question in the kind
    invoice = {
        "their_number": text("Your invoice number", 120),
        "billed_on": day("Invoice date"),
        "net": amount("Amount before tax", currency="currency_code"),
        "tax": amount("Tax", currency="currency_code"),
        "what_for": text("What for", 500),
    }
    advance = {
        "advance_number": text("Your reference", 120),
        "asked_on": day("Date"),
        "advance_net": amount("Amount before tax", currency="currency_code"),
        "advance_for": text("What the advance is for", 500),
    }
    return (
        move(
            "hand_in_invoice",
            "Hand in an invoice",
            ("approved", "partially_received", "received"),
            "",
            ask=invoice,
            optional=("tax",),
            asks=("payables.contractor_invoice.create",),
            needs=True,
            undone_by="can't be undone, because staff cancel the draft it starts",
        ),
        move(
            "ask_advance",
            "Ask an advance",
            ("approved", "partially_received"),
            "",
            ask=advance,
            asks=("payables.contractor_invoice.create",),
            needs=True,
            undone_by="can't be undone, because staff cancel the draft it starts",
        ),
    )


def _request_steps() -> list[Any]:
    def move(*said: Any, **more: Any) -> Any:
        return _move("purchase_request", *said, **more)

    waiting = ("submitted", "budget_verified")
    return [
        move(
            "submit",
            "Submit",
            ("draft",),
            "submitted",
            undone_by="send_back",
        ),
        move(
            "authorize_budget",
            "Authorise budget",
            ("submitted",),
            "budget_verified",
            undone_by="cancel",
        ),
        move(
            "approve",
            "Approve",
            waiting,
            "approved",
            undone_by="cancel",
        ),
        lets_go(
            move(
                "send_back",
                "Send back",
                waiting,
                "draft",
                reason=True,
                undone_by="submit",
            )
        ),
        lets_go(
            move(
                "reject",
                "Reject",
                waiting,
                "rejected",
                reason=True,
                undone_by="can't be undone: ask again",
            )
        ),
        lets_go(
            move(
                "cancel",
                "Cancel",
                # "sourced": what the quotes and their orders left over
                ("draft", *waiting, "approved", "sourced"),
                "cancelled",
                reason=True,
                undone_by="can't be undone: nothing was booked; make a new one",
            )
        ),
        # moved by the sourcing event, never by hand
        move(
            "source",
            "Sourcing published",
            ("approved",),
            "sourced",
            undone_by="reopen",
        ),
        move(
            "reopen",
            "Sourcing cancelled",
            ("sourced",),
            "approved",
            undone_by="source",
        ),
    ]


def _order_steps() -> list[Any]:
    def move(*said: Any, **more: Any) -> Any:
        return _move("purchase_order", *said, **more)

    return [
        move(
            "submit",
            "Submit",
            ("draft",),
            "pending_approval",
            undone_by="send_back",
        ),
        move(
            "approve",
            "Approve",
            ("pending_approval",),
            "approved",
            undone_by="cancel",
        ),
        lets_go(
            move(
                "send_back",
                "Send back",
                ("pending_approval",),
                "draft",
                reason=True,
                undone_by="submit",
            )
        ),
        lets_go(
            move(
                "cancel",
                "Cancel",
                ("draft", "pending_approval", "approved"),
                "cancelled",
                reason=True,
                undone_by="can't be undone: nothing was booked; make a new one",
            )
        ),
        lets_go(
            move(
                "close",
                "Close",
                ("received",),
                "closed",
                undone_by="can't be undone: a closed order takes nothing more",
            )
        ),
        # the vendor's own: asks for material for the work
        move(
            "ask_release",
            "Ask for material",
            ("approved", "partially_received"),
            "",
            ask={"what": text("What is needed")},
            undone_by=(
                "can't be undone, because the release asked for is "
                "answered or refused on itself"
            ),
        ),
        *_hand_in_presses(move),
        _make_bill(
            ("approved", "partially_received", "received"),
            "procurement.purchase_order.make_bill",
            "purchase_order_id",
            supplier="supplier_party_id",
            currency_code="currency_code",
            undone_by="cancel the drafted bill",
        ),
    ]


def _given_number(model: type, column: str, made: object) -> None:
    """A described table's number, given by the server like a new record's."""
    held = model.__table__.c[column]  # type: ignore[attr-defined]
    held.info.update(made.column.info)  # type: ignore[attr-defined]
    held.default = ColumnDefault("")


# Lines are recorded: the parent takes their deletion over from the database.
PurchaseRequisition.lines = relationship(
    PurchaseRequisitionLine, cascade="all, delete-orphan"
)
PurchaseOrder.lines = relationship(PurchaseOrderLine, cascade="all, delete-orphan")


_request_number = numbered("Number", series="purchase_request", prefix="PR")


#: where a vendor asked, or given the order, sees the name kept
_SEEN_BY_VENDOR = "Project (the vendor reads its name)"


def _project(label: str = "Project") -> Any:
    """Chosen from the projects still open."""
    return reference(
        label,
        why="projects is optional: the project's name is kept beside it",
        of="projects.project",
        kept="project_name",
        only={"status": ("open", "planned", "active", "on_hold")},
        uses=Use.CREATE | Use.CHANGE,
    )


_order_number = numbered("Number", series="purchase_order", prefix="PO")
_figure = quantity

existing(
    PurchaseRequisition,
    _stepped(
        "purchase_request",
        "Purchase request",
        "Purchase requests",
        _request_steps(),
        from_file="A draft: people submit and approve it.",
        title="requisition_number",
        must=(must("lines:purchase_request_line", at="submit", checked_in_code=True),),
        ends=kept("A request is rejected or cancelled; it stays."),
    ),
    forms=True,
    requisition_number=_request_number,
    requested_on=day("Date", uses=_SHOWN | Use.FILTER),
    requester_ref=text("Asked by", 255, uses=_SEEN),
    material_request_id=reference(
        "Material request",
        why="stock is optional: what was short when this was asked",
        of="inventory.material_request",
        kept="material_request_name",
        uses=_SHOWN | Use.FILTER,
    ),
    material_request_name=text("Request", 40, uses=Use.FILE),
    stock_level_id=reference(
        "Low stock",
        why="stock is optional: the level that was low when this was asked",
        of="inventory.stock_level",
        kept="stock_level_name",
        uses=Use.CREATE | Use.PAGE | Use.FILTER,
    ),
    stock_level_name=text("Stock level", 200, uses=Use.FILE),
    project_id=_project(),
    project_name=text("Project name", 200, uses=_SEEN),
    justification=text("Justification", uses=Use.FORM),
    other_says=text("The other application says", uses=_SEEN),
    currency_code=currency("Currency", uses=_SHOWN),
    total_estimated_amount=amount("Total", currency="currency_code", uses=_SEEN),
    status=choice("Status", RequisitionStatus, uses=_SEEN | Use.FILTER),
)
_given_number(PurchaseRequisition, "requisition_number", _request_number)
existing(
    PurchaseRequisitionLine,
    _status_less(
        "purchase_request_line",
        "Purchase request line",
        "Purchase request lines",
        parent="requisition_id",
        numbered=True,
        line="line_number",
        title="line_number",
        ends=removed_only("when its request is still a draft"),
    ),  # type: ignore[arg-type]
    forms=True,
    requisition_id=link("purchase_request", "Purchase request", uses=_SHOWN),
    line_number=whole("Line", uses=_SEEN),
    description=text("Description", uses=_SHOWN),
    quantity=_figure("Quantity", uses=_SHOWN),
    unit=text("Unit", 40, uses=_SHOWN),
    estimated_unit_cost=_figure("Estimated price", uses=_SHOWN),
    estimated_total=_figure("Estimated total", uses=_SEEN),
    item_ref=text("Item (as written)", 255, uses=_SHOWN),
    item_id=reference(
        "Item in stock",
        why="stock is optional: the item's name is kept beside it",
        of="inventory.item",
        kept="item_ref",
        uses=Use.CREATE | Use.CHANGE,
    ),
    requested_delivery_date=day("Needed by", uses=Use.FORM),
)
existing(
    PurchaseOrder,
    _stepped(
        "purchase_order",
        "Purchase order",
        "Purchase orders",
        _order_steps(),
        from_file="A draft: people submit, approve and send it.",
        # goods still come, and the supplier's bill: left by receipts
        left_otherwise=("partially_received",),
        title="order_number",
        same_record=("supplier_party_id", "old_number"),
        files=(
            "draft",
            "pending_approval",
            "approved",
            "partially_received",
            "received",
            "closed",
        ),
        shown=_to_vendor(
            "order_number",
            "project_name",
            "ordered_on",
            "expected_delivery_date",
            "currency_code",
            "total_amount",
            "status",
            through=_VENDOR_PERSON,
            actions=("ask_release", "hand_in_invoice", "ask_advance"),
            only={"status": _ORDERED},
            named="Purchase orders",
        ),
        must=(
            must("lines:purchase_order_line", at="submit", checked_in_code=True),
            must(
                "supplier_party_id",
                at=("submit", "approve"),
                when=((ORDER_NEEDS_APPROVAL, "is", "refuse"),),
                checked_in_code=True,
            ),
            must("old_number", at="file"),
            must("supplier_party_id", at="file"),
        ),
        ends=kept("An order is cancelled or closed; it stays."),
    ),
    forms=True,
    order_number=_order_number,
    supplier_party_id=link_outside(
        "kernel",
        "party",
        "Supplier",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    ),
    project_id=_project(_SEEN_BY_VENDOR),
    project_name=text("Project name", 200, uses=_SEEN),
    supplier_ref=text("Supplier (earlier)", 255, uses=_SEEN | Use.SEARCH),
    old_number=text(
        "Old number", 80, uses=Use.CREATE | Use.PAGE | Use.SEARCH | Use.FILE
    ),
    old_order_figures=text("Before it came here", uses=Use.PAGE | Use.FILE),
    ordered_on=day("Date", uses=_SHOWN | Use.FILTER),
    contract_id=link("supplier_contract", "Contract", uses=_SHOWN | Use.FILTER),
    source_requisition_id=link(
        "purchase_request", "From request", uses=_SHOWN | Use.FILTER
    ),
    expected_delivery_date=day("Expected on", uses=_SHOWN),
    currency_code=currency("Currency", uses=_SHOWN),
    terms=text("Conditions", uses=Use.FORM),
    version=whole("Version", uses=_SEEN),
    total_amount=amount("Total", currency="currency_code", uses=_SEEN),
    status=choice("Status", PurchaseOrderStatus, uses=_SEEN | Use.FILTER),
)
_given_number(PurchaseOrder, "order_number", _order_number)
existing(
    PurchaseOrderLine,
    _status_less(
        "purchase_order_line",
        "Purchase order line",
        "Purchase order lines",
        parent="order_id",
        numbered=True,
        line="line_number",
        title="description",
        shown=_to_vendor(
            "order_id",
            "line_number",
            "description",
            "quantity_ordered",
            "quantity_received",
            "unit",
            "unit_price",
            "line_amount",
        ),
        ends=removed_only("when its order is still a draft"),
    ),  # type: ignore[arg-type]
    forms=True,
    order_id=link("purchase_order", "Purchase order", uses=_SHOWN),
    description=text("Description", uses=_SHOWN),
    line_number=whole("Line", uses=_SEEN),
    quantity_ordered=_figure("Ordered", uses=_SHOWN),
    quantity_received=_figure("Received", uses=_SEEN),
    unit=text("Unit", 40, uses=_SHOWN),
    unit_price=_figure("Unit price", uses=_SHOWN),
    tax_amount=_figure("Tax", uses=Use.FORM),
    line_amount=_figure("Amount", uses=_SEEN),
    item_ref=text("Item (as written)", 255, uses=_SHOWN),
    item_id=reference(
        "Item in stock",
        why="stock is optional: the item's name is kept beside it",
        of="inventory.item",
        kept="item_ref",
        uses=Use.CREATE | Use.CHANGE,
    ),
    asset_category_id=reference(
        "Becomes an asset in",
        why="assets are optional: the category's name is kept beside it",
        of="assets.asset_category",
        kept="asset_category_name",
        uses=_SHOWN,
    ),
    project_id=_project(),
    project_name=text("Project name", 200, uses=_SEEN),
    asset_category_name=text("Asset category", 200, uses=Use.FILE),
)


# -- work asked of vendors: a request with lines, who is asked, their quotes ----


def _quote_request_steps() -> list[Any]:
    def move(*said: Any, **more: Any) -> Any:
        return _move("quote_request", *said, **more)

    return [
        move(
            "publish",
            "Ask for quotes",
            ("draft",),
            "published",
            undone_by="cancel",
        ),
        lets_go(
            move(
                "close",
                "Stop taking quotes",
                ("published",),
                "closed",
                undone_by="can't be undone: ask for quotes again",
            )
        ),
        lets_go(
            move(
                "cancel",
                "Cancel",
                ("draft", "published"),
                "cancelled",
                reason=True,
                undone_by="can't be undone: nothing was booked; make a new one",
            )
        ),
        move(
            "approve",
            "Approve the choice",
            ("evaluated",),
            "awarded",
            undone_by="can't be undone: orders follow from it",
        ),
        lets_go(
            move(
                "send_back",
                "Choose again",
                ("evaluated",),
                "closed",
                reason=True,
                undone_by="can't be undone: choose a quote again",
            )
        ),
    ]


def _quote_steps() -> list[Any]:
    def move(*said: Any, **more: Any) -> Any:
        return _move("vendor_quote", *said, **more)

    return [
        move(
            "submit",
            "Send in",
            ("draft",),
            "submitted",
            undone_by="take_back",
        ),
        move(
            "choose",
            "Choose",
            ("submitted",),
            "under_evaluation",
            reason=True,
            undone_by="send the quote request back and choose again",
        ),
        # also after the staff withdrew it: a new one until closing
        move(
            "take_back",
            "Take back",
            ("submitted", "withdrawn"),
            "draft",
            undone_by="submit",
        ),
        lets_go(
            move(
                "withdraw",
                "Withdraw",
                ("draft", "submitted"),
                "withdrawn",
                reason=True,
                undone_by="take_back",
            )
        ),
    ]


# only along a key the model shows
for _keyed, _column, _target in (
    (BidSubmission, "event_id", SourcingEvent),
    (BidLine, "bid_id", BidSubmission),
    (BidLine, "sourcing_line_id", SourcingEventLine),
):
    cast(Table, _keyed.__table__).append_constraint(
        ForeignKeyConstraint(
            ["tenant_id", _column],
            [_target.__table__.c.tenant_id, _target.__table__.c.id],
            name=f"fk_{_keyed.__tablename__}_{_column}",
        )
    )

SourcingEvent.lines = relationship(SourcingEventLine, cascade="all, delete-orphan")
BidSubmission.lines = relationship(
    BidLine,
    cascade="all, delete-orphan",
    primaryjoin=lambda: and_(
        BidSubmission.tenant_id == foreign(BidLine.tenant_id),
        BidSubmission.event_id == foreign(BidLine.event_id),
        BidSubmission.id == foreign(BidLine.bid_id),
    ),
)
SourcingEvent.bids = relationship(BidSubmission, cascade="all, delete-orphan")
SourcingEvent.invitations = relationship(
    SourcingInvitation, cascade="all, delete-orphan"
)

_quote_request_number = numbered("Number", series="quote_request", prefix="RFQ")
_quote_number = numbered("Number", series="vendor_quote", prefix="VQ")


def _supplier(label: str) -> Any:
    return link_outside(
        "kernel",
        "party",
        label,
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )


existing(
    SourcingEvent,
    _stepped(
        "quote_request",
        "Quote request",
        "Quote requests",
        _quote_request_steps(),
        title="title",
        shown=_to_vendor(
            "event_number",
            "title",
            "project_name",
            "closes_at",
            "terms",
            "currency_code",
            "status",
            through=_ASKED,
            only={"status": ("published", "closed", "evaluated", "awarded")},
            named="Requests for quotes",
        ),
        must=(
            must("lines:quote_request_line", at="publish", checked_in_code=True),
            must("quote_invitation.event_id", at="publish", checked_in_code=True),
        ),
        from_file="A draft only: nothing is submitted or decided by it.",
        ends=kept("A request for quotes is closed or cancelled; it stays."),
    ),
    forms=True,
    event_number=_quote_request_number,
    title=text("What is asked for", 240, uses=_SHOWN | Use.SEARCH),
    #: Named, the request's lines are asked for.
    source_requisition_id=link(
        "purchase_request", "From request", uses=_SHOWN | Use.FILTER
    ),
    project_id=reference(
        _SEEN_BY_VENDOR,
        why="projects is optional: the project's name is kept beside it",
        of="projects.project",
        kept="project_name",
        uses=Use.CREATE | Use.CHANGE,
    ),
    project_name=text("Project name", 200, uses=_SEEN),
    currency_code=currency("Currency", uses=_SHOWN),
    opens_at=moment("Quotes from", uses=_SHOWN),
    closes_at=moment("Quotes until", uses=_SHOWN),
    terms=text("Conditions", uses=Use.FORM),
    estimated_amount=amount("Expected total", currency="currency_code", uses=_SEEN),
    status=choice("Status", SourcingStatus, uses=_SEEN | Use.FILTER),
)
_given_number(SourcingEvent, "event_number", _quote_request_number)
existing(
    SourcingEventLine,
    _status_less(
        "quote_request_line",
        "Quote request line",
        "Quote request lines",
        parent="event_id",
        numbered=True,
        line="line_number",
        title="description",
        # never the expected price
        shown=_to_vendor(
            "event_id",
            "line_number",
            "description",
            "quantity",
            "unit",
            "requested_delivery_date",
        ),
        ends=removed_only("when its request is still a draft"),
    ),  # type: ignore[arg-type]
    forms=True,
    event_id=link("quote_request", "Quote request", uses=_SHOWN),
    line_number=whole("Line", uses=_SEEN),
    description=text("Description", uses=_SHOWN),
    quantity=_figure("Quantity", uses=_SHOWN),
    unit=text("Unit", 40, uses=_SHOWN),
    item_ref=text("Item (as written)", 255, uses=_SHOWN),
    item_id=reference(
        "Item in stock",
        why="stock is optional: the item's name is kept beside it",
        of="inventory.item",
        kept="item_ref",
        uses=Use.CREATE | Use.CHANGE,
    ),
    asset_category_id=reference(
        "Becomes an asset in",
        why="assets are optional: the category's name is kept beside it",
        of="assets.asset_category",
        kept="asset_category_name",
        uses=_SHOWN,
    ),
    asset_category_name=text("Asset category", 200, uses=Use.FILE),
    target_unit_cost=_figure("Expected price", uses=_SHOWN),
    requested_delivery_date=day("Needed by", uses=Use.FORM),
)
existing(
    SourcingInvitation,
    kind(
        "quote_invitation",
        "Vendor asked",
        read="procurement.quote_invitation.read",
        change="procurement.quote_invitation.change",
        lifecycle=steps(
            "status",
            start="planned",
            running=("planned",),
            actions=[
                lets_go(
                    _move(
                        "quote_invitation",
                        "withdraw",
                        "Withdraw",
                        ("planned", "asked"),
                        "withdrawn",
                        undone_by="can't be undone: ask them in a new quote request",
                    )
                ),
                # the vendor's own: their draft, a line to price for each asked
                _move(
                    "quote_invitation",
                    "start_quote",
                    "Prepare my quote",
                    ("asked",),
                    "",
                    undone_by=(
                        "can't be undone, because the quote it starts is "
                        "withdrawn on the quote itself"
                    ),
                ),
            ],
        ),
        plural="Vendors asked",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="request_title",
        shown=_to_vendor(
            "request_number",
            "request_title",
            "invited_at",
            "status",
            through=_VENDOR_PERSON,
            only={"status": ("asked",)},
            actions=("start_quote",),
            named="Quotes asked of you",
        ),
        ends=kept("An invitation is withdrawn; it stays."),
    ),
    forms=True,
    event_id=link("quote_request", "Quote request", uses=_SHOWN | Use.FILTER),
    supplier_party_id=_supplier("Vendor"),
    invited_at=moment("Asked on", uses=_SEEN),
    request_number=text("Request", 100, uses=_SEEN),
    request_title=text("What is asked for", 240, uses=_SEEN),
    status=choice("Status", InvitationStatus, uses=_SEEN | Use.FILTER),
)
existing(
    BidSubmission,
    kind(
        "vendor_quote",
        "Vendor quote",
        read="procurement.vendor_quote.read",
        change="procurement.vendor_quote.change",
        lifecycle=steps(
            "status",
            start="draft",
            running=("draft",),
            actions=_quote_steps(),
            # chosen or not, or sent back: left by the answer to the request
            left_otherwise=("under_evaluation",),
        ),
        plural="Vendor quotes",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="response_number",
        # no amount in history or the audit log: what was sent is kept as
        # evidence, read only once quotes are open
        unrecorded=("total_amount",),
        shown=_to_vendor(
            "response_number",
            "request_title",
            "currency_code",
            "total_amount",
            "delivery_period_days",
            "validity_days",
            "technical_proposal",
            "terms",
            "status",
            "withdrawn_reason",
            through=_VENDOR_PERSON,
            changes=(
                "delivery_period_days",
                "validity_days",
                "technical_proposal",
                "terms",
            ),
            actions=("submit", "take_back"),
            named="My quotes",
        ),
        from_file="A draft only: nothing is submitted or decided by it.",
        ends=kept("A quote is taken back or withdrawn; it stays."),
    ),
    forms=True,
    response_number=_quote_number,
    request_title=text("What is asked for", 240, uses=_SEEN),
    event_id=link("quote_request", "Quote request", uses=_SHOWN | Use.FILTER),
    supplier_party_id=_supplier("Vendor"),
    currency_code=currency("Currency", uses=_SEEN),
    total_amount=amount("Total", currency="currency_code", uses=_SEEN),
    delivery_period_days=whole("Days to do it", minimum=0, uses=_SHOWN),
    validity_days=whole("Valid for (days)", minimum=0, uses=Use.FORM),
    technical_proposal=text("What is offered", uses=Use.FORM),
    terms=text("Conditions", uses=Use.FORM),
    received_at=moment("Received", uses=_SEEN),
    withdrawn_reason=text("Why it was withdrawn", 1000, uses=_SEEN),
    status=choice("Status", BidStatus, uses=_SEEN | Use.FILTER),
)
_given_number(BidSubmission, "response_number", _quote_number)
existing(
    BidLine,
    _status_less(
        "vendor_quote_line",
        "Vendor quote line",
        "Vendor quote lines",
        parent="bid_id",
        numbered=True,
        line="line_number",
        title="description",
        unrecorded=("unit_price", "line_total"),
        shown=_to_vendor(
            "bid_id",
            "line_number",
            "description",
            "quantity",
            "unit_price",
            "line_total",
            changes=("unit_price",),
        ),
        ends=removed_only("when its quote is still a draft"),
    ),  # type: ignore[arg-type]
    forms=True,
    bid_id=link("vendor_quote", "Vendor quote", uses=_SHOWN),
    sourcing_line_id=link("quote_request_line", "Asked line", uses=_SHOWN),
    line_number=whole("Line", uses=_SEEN),
    description=text("Description", uses=_SEEN),
    quantity=_figure("Quantity", uses=_SEEN),
    unit_price=_figure("Unit price", uses=_SHOWN),
    line_total=_figure("Amount", uses=_SEEN),
)


class VendorPerson(Record):
    """A person who belongs to a vendor. Ending it works on the next request."""

    __tablename__ = "vendor_people"
    __kind__ = kind(
        "vendor_person",
        "Vendor's person",
        plural="Vendors' people",
        read="procurement.vendor_person.read",
        change="procurement.vendor_person.change",
        lifecycle=steps(
            "status",
            start="active",
            running=("active",),
            actions=(
                takes_access(
                    action(
                        "end",
                        "End",
                        right="procurement.vendor_person.change",
                        from_states=("active",),
                        to="ended",
                        undone_by="again",
                        # the vendor's contact ending ends it
                        follows=("contact_ended",),
                    )
                ),
                action(
                    "again",
                    "Let back in",
                    right="procurement.vendor_person.change",
                    from_states=("ended",),
                    to="active",
                    undone_by="end",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="status",
        never_from_file="It lets a person act for a vendor.",
        ends=kept("A person's access is ended; who had it stays."),
    )
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "person_id", "supplier_id", name="uq_vendor_people"
        ),
        {"schema": SCHEMA},
    )

    person_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Person",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )
    supplier_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Vendor",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )
    may_quote: Mapped[bool] = flag("May quote", True, uses=_SHOWN)
    may_bill: Mapped[bool] = flag("May bill", False, uses=_SHOWN)
    portal: Mapped[bool] = flag("Sees it in the portal", False, uses=_SHOWN)
    status: Mapped[VendorPersonStatus] = choice(
        "Status",
        VendorPersonStatus,
        default=VendorPersonStatus.ACTIVE,
        uses=_SHOWN | Use.FILTER,
    )
    ended_at: Mapped[datetime | None] = moment("Ended on", uses=_SEEN)


class ReleaseStatus(enum.StrEnum):
    ASKED = "asked"
    RELEASED = "released"
    REFUSED = "refused"


_RELEASE = "procurement.material_release.release"


class MaterialRelease(Record):
    """Material a vendor asks for, for the work of an order. Staff release or
    refuse it; the stores issue it by their own documents. No money moves."""

    __tablename__ = "material_releases"
    __kind__ = kind(
        "material_release",
        "Material asked by a vendor",
        plural="Material asked by vendors",
        read="procurement.material_release.read",
        change="procurement.material_release.change",
        title="what",
        lifecycle=steps(
            "status",
            start="asked",
            actions=(
                action(
                    "release",
                    "Release",
                    right=_RELEASE,
                    from_states=("asked",),
                    to="released",
                    sets=("released",),
                    undone_by="can't be undone here: return it by a stock document",
                ),
                lets_go(
                    action(
                        "refuse",
                        "Refuse",
                        right=_RELEASE,
                        from_states=("asked",),
                        to="refused",
                        reason=True,
                        undone_by="can't be undone: ask again",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        shown=_to_vendor(
            "order_id",
            "what",
            "status",
            "released",
            through=_VENDOR_PERSON,
            named="Material you asked for",
        ),
        ends=kept("What was released or refused."),
    )
    __table_args__ = ({"schema": SCHEMA},)

    order_id: Mapped[UUID] = link(
        "purchase_order", "Purchase order", uses=Use.LIST | Use.FILE | Use.FILTER
    )
    supplier_party_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Vendor",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST | Use.FILE | Use.FILTER,
    )
    asked_by_id: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Asked by",
        prerequisite="party_person_catalog.v1",
        uses=Use.LIST | Use.FILE,
    )
    project_name: Mapped[str | None] = text("Project", 200, uses=_SEEN)
    what: Mapped[str] = text("What is needed", uses=_SEEN | Use.SEARCH)
    released: Mapped[str | None] = text("What is released", uses=_SEEN)
    status: Mapped[ReleaseStatus] = choice(
        "Status",
        ReleaseStatus,
        default=ReleaseStatus.ASKED,
        uses=_SEEN | Use.FILTER,
    )


class GoodsReceipt(Record):
    """What came in against an order. Accepting it brings the stock in, in the
    same save; its bill belongs to payables."""

    __tablename__ = "goods_receipts"
    __kind__ = kind(
        "goods_receipt",
        "Goods receipt",
        read="procurement.goods_receipt.read",
        change="procurement.goods_receipt.change",
        lifecycle=steps(
            "status",
            start=ReceiptStatus.DRAFT.value,
            running=(ReceiptStatus.DRAFT.value,),
            actions=(
                action(
                    "accept",
                    "Accept",
                    right="procurement.goods_receipt.accept",
                    asks=("inventory.stock_movement.book",),
                    from_states=(ReceiptStatus.DRAFT.value,),
                    to=ReceiptStatus.ACCEPTED.value,
                    undone_by="reverse",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="procurement.goods_receipt.cancel",
                        from_states=(ReceiptStatus.DRAFT.value,),
                        to=ReceiptStatus.CANCELLED.value,
                        undone_by="can't be undone: nothing was booked; make a new one",
                    )
                ),
                _make_bill(
                    (ReceiptStatus.ACCEPTED.value,),
                    "procurement.goods_receipt.make_bill",
                    "goods_receipt_id",
                    undone_by="cancel the drafted bill",
                ),
                action(
                    "reverse",
                    "Reverse",
                    right="procurement.goods_receipt.reverse",
                    asks=("inventory.stock_movement.reverse",),
                    from_states=(ReceiptStatus.ACCEPTED.value,),
                    to=ReceiptStatus.REVERSED.value,
                    reason=True,
                    undone_by="can't be undone, it is the undoing: receive again",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        files=("draft", "accepted", "reversed"),
        title="number",
        shown=_to_vendor(
            "number",
            "order_number",
            "received_on",
            "status",
            through=named_by(
                "procurement.purchase_order",
                column="purchase_order",
                while_={"status": _ORDERED},
                held_by=_VENDOR_PERSON,
            ),
            only={"status": ("accepted",)},
            named="Accepted deliveries",
        ),
        must=(must("lines:goods_receipt_line", at="accept", checked_in_code=True),),
        ends=kept("A receipt is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_goods_receipts_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="goods_receipt", prefix="GR", length=40
    )
    purchase_order: Mapped[UUID] = link(
        "purchase_order", "Purchase order", uses=_SHOWN | Use.FILTER
    )
    received_on: Mapped[date] = day("Received on", uses=_SHOWN | Use.FILTER)
    warehouse: Mapped[str | None] = text("Warehouse name", 160, uses=Use.FORM)
    warehouse_id: Mapped[UUID | None] = reference(
        "Warehouse",
        why="stock is optional: the warehouse's name is kept beside it",
        of="inventory.warehouse",
        kept="warehouse",
        uses=Use.CREATE | Use.CHANGE,
    )
    delivery_note: Mapped[str | None] = text("Delivery note", 120, uses=Use.FORM)
    #: Company money for one unit of the order's currency, fixed by accepting.
    rate: Mapped[Decimal | None] = quantity("Exchange rate", uses=Use.FORM)
    rate_reason: Mapped[str | None] = text(
        "Why another rate than the day's", 240, uses=Use.FORM
    )
    notes: Mapped[str | None] = text("Notes", uses=Use.FORM)
    status: Mapped[ReceiptStatus] = choice(
        "Status", ReceiptStatus, default=ReceiptStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )
    #: Kept so a vendor reads which order without reading the order's id.
    order_number: Mapped[str | None] = text("Order number", 100, uses=_SEEN)


class GoodsReceiptLine(Record):
    __tablename__ = "goods_receipt_lines"
    __kind__ = kind(
        "goods_receipt_line",
        "Goods receipt line",
        read="procurement.goods_receipt_line.read",
        change="procurement.goods_receipt_line.change",
        lifecycle=none("moves with its receipt"),
        sees=THROUGH_PARENT,
        parent="receipt",
        numbered=True,
        title="line",
        shown=_to_vendor("receipt", "line", "received", "refused"),
        ends=removed_only("when its receipt is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    receipt: Mapped[UUID] = link("goods_receipt", "Goods receipt", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    order_line: Mapped[UUID] = link("purchase_order_line", "Order line", uses=_SHOWN)
    received: Mapped[Decimal] = quantity("Received", uses=_SHOWN)
    refused: Mapped[Decimal | None] = quantity("Refused", uses=_SHOWN)
    why: Mapped[str | None] = text("Why refused", 500, uses=Use.FORM)
    lot_code: Mapped[str | None] = text("Lot", 100, uses=Use.FORM)
    #: The assets of the line's pieces; the server's.
    asset_pieces: Mapped[str | None] = mapped_column(Text(), nullable=True)
    serial_numbers: Mapped[str | None] = text("Serial numbers", uses=Use.FORM)
    #: "Received, not yet billed" as this line was booked; the server's. The
    #: company may name another account before the bill comes.
    intake_account: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


class PurchaseOrderChange(Record):
    """A change to an approved order. Until it is approved the order stands as it
    was; each version stays readable in the order's evidence."""

    __tablename__ = "purchase_order_changes"
    __kind__ = kind(
        "purchase_order_change",
        "Change order",
        read="procurement.purchase_order_change.read",
        change="procurement.purchase_order_change.change",
        lifecycle=steps(
            "status",
            start=ChangeStatus.DRAFT.value,
            running=(ChangeStatus.DRAFT.value, ChangeStatus.WAITING.value),
            actions=(
                action(
                    "submit",
                    "Submit",
                    right="procurement.purchase_order_change.submit",
                    from_states=(ChangeStatus.DRAFT.value,),
                    to=ChangeStatus.WAITING.value,
                    undone_by="refuse",
                ),
                action(
                    "approve",
                    "Approve",
                    right="procurement.purchase_order_change.approve",
                    from_states=(ChangeStatus.WAITING.value,),
                    to=ChangeStatus.APPROVED.value,
                    decides=True,
                    undone_by="can't be undone: make another change",
                ),
                lets_go(
                    action(
                        "refuse",
                        "Refuse",
                        right="procurement.purchase_order_change.refuse",
                        from_states=(
                            ChangeStatus.DRAFT.value,
                            ChangeStatus.WAITING.value,
                        ),
                        to=ChangeStatus.REFUSED.value,
                        reason=True,
                        decides=True,
                        undone_by="can't be undone: make another change",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="number",
        never_from_file=(
            "A change to one agreed order, written on that order. Nobody has a file of"
            " these."
        ),
        ends=kept("A change is approved or refused; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_purchase_order_changes_no"),
        Index(
            "uq_purchase_order_changes_open",
            "tenant_id",
            "purchase_order",
            unique=True,
            postgresql_where=sa.text("status IN ('draft', 'waiting')"),
            sqlite_where=sa.text("status IN ('draft', 'waiting')"),
        ),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="purchase_order_change", prefix="PC", length=40
    )
    purchase_order: Mapped[UUID] = link(
        "purchase_order", "Purchase order", uses=_SHOWN | Use.FILTER
    )
    explanation: Mapped[str] = text("Why", 500, uses=_SHOWN)
    approval_run: Mapped[str | None] = text("Approval", 36, uses=Use.LIST)
    status: Mapped[ChangeStatus] = choice(
        "Status", ChangeStatus, default=ChangeStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )


class PurchaseOrderChangeLine(Record):
    """With an order line: its new quantity and price (quantity 0 takes it out).
    Without one: a new line."""

    __tablename__ = "purchase_order_change_lines"
    __kind__ = kind(
        "purchase_order_change_line",
        "Change order line",
        read="procurement.purchase_order_change_line.read",
        change="procurement.purchase_order_change_line.change",
        lifecycle=none("moves with its change order"),
        sees=THROUGH_PARENT,
        parent="change_order",
        numbered=True,
        title="line",
        ends=removed_only("when its change is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    change_order: Mapped[UUID] = link(
        "purchase_order_change", "Change order", uses=_SHOWN
    )
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    order_line: Mapped[UUID | None] = link(
        "purchase_order_line", "Order line", uses=_SHOWN
    )
    description: Mapped[str | None] = text("Description", uses=Use.FORM)
    ordered: Mapped[Decimal] = _figure("Quantity", uses=_SHOWN)
    unit: Mapped[str | None] = text("Unit", 40, uses=Use.FORM)
    unit_price: Mapped[Decimal] = _figure("Unit price", uses=_SHOWN)
    tax: Mapped[Decimal | None] = _figure("Tax", uses=Use.FORM)
    item_ref: Mapped[str | None] = text("Item (as written)", 255, uses=Use.FORM)
    item_id: Mapped[UUID | None] = reference(
        "Item in stock",
        why="stock is optional: the item's name is kept beside it",
        of="inventory.item",
        kept="item_ref",
        uses=Use.CREATE | Use.CHANGE,
    )


class SupplierStop(Record):
    """Don't buy from: while active, no new order is made for the supplier."""

    __tablename__ = "supplier_stops"
    __kind__ = kind(
        "supplier_stop",
        "Do not buy from",
        read="procurement.supplier_stop.read",
        change="procurement.supplier_stop.change",
        lifecycle=none("switched on and off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="why",
        ends="active",
    )
    __table_args__ = ({"schema": SCHEMA},)

    supplier: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Supplier",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN,
    )
    why: Mapped[str] = text("Why", 500, uses=_SHOWN)
    active: Mapped[bool] = flag("Active", True, uses=_SHOWN, switches=True)


class SupplierApprovalStatus(enum.StrEnum):
    ASKED = "asked"
    APPROVED = "approved"
    REFUSED = "refused"
    WITHDRAWN = "withdrawn"


_APPROVE = "procurement.supplier_approval.approve"


class SupplierApproval(Record):
    """A supplier approved beforehand, between two days, for the item
    categories of its lines; none: for everything."""

    __tablename__ = "supplier_approvals"
    __kind__ = kind(
        "supplier_approval",
        "Supplier approval",
        read="procurement.supplier_approval.read",
        change="procurement.supplier_approval.change",
        title="number",
        lifecycle=steps(
            "status",
            start="asked",
            running=("asked",),
            actions=(
                action(
                    "approve",
                    "Approve",
                    right=_APPROVE,
                    from_states=("asked",),
                    to="approved",
                    undone_by="withdraw",
                ),
                action(
                    "refuse",
                    "Refuse",
                    right=_APPROVE,
                    from_states=("asked",),
                    to="refused",
                    reason=True,
                    undone_by="can't be undone: ask again",
                ),
                action(
                    "withdraw",
                    "Withdraw",
                    right=_APPROVE,
                    from_states=("asked", "approved"),
                    to="withdrawn",
                    reason=True,
                    undone_by="can't be undone: ask again",
                ),
                # a renewed certificate; the earlier lines stay
                action(
                    "add_proof",
                    "Add proof",
                    right="procurement.supplier_approval.change",
                    from_states=("asked", "approved"),
                    adds_lines=(
                        "lines.proof",
                        "lines.valid_until",
                        "lines.certificate",
                    ),
                    undone_by=(
                        "can't be undone, because what a supplier handed in "
                        "stays as proof"
                    ),
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        files=("asked", "approved"),
        ends=kept("who was approved for what stays on record"),
        never_from_file="A decision is never made by a file.",
    )
    __table_args__ = (
        CheckConstraint("valid_to >= valid_from", name="ck_supplier_approvals_days"),
        UniqueConstraint("tenant_id", "number", name="uq_supplier_approvals_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="supplier_approval", prefix="SA", length=40
    )
    supplier: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Supplier",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )
    valid_from: Mapped[date] = day("Valid from", uses=_SHOWN)
    valid_to: Mapped[date] = day("Valid to", uses=_SHOWN | Use.FILTER)
    note: Mapped[str | None] = text("Note", 500, uses=Use.FORM)
    status: Mapped[SupplierApprovalStatus] = choice(
        "Status",
        SupplierApprovalStatus,
        default=SupplierApprovalStatus.ASKED,
        uses=_SHOWN | Use.FILTER,
    )


class SupplierApprovalProof(Record):
    """A certificate or clearance behind an approval; it ends by itself."""

    __tablename__ = "supplier_approval_proofs"
    __kind__ = kind(
        "supplier_approval_proof",
        "Proof",
        read="procurement.supplier_approval_proof.read",
        change="procurement.supplier_approval_proof.change",
        lifecycle=none("moves with its approval"),
        sees=THROUGH_PARENT,
        parent="supplier_approval",
        numbered=True,
        title="proof",
        ends=kept("an ended proof stays beside its renewal"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    supplier_approval: Mapped[UUID] = link("supplier_approval", "Approval", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    #: One of the kinds the company's setting names.
    proof: Mapped[str] = text("Proof", 80, uses=_SHOWN)
    valid_until: Mapped[date] = day("Valid until", uses=_SHOWN)
    certificate: Mapped[str | None] = text("Certificate number", 120, uses=_SHOWN)


class SupplierApprovalCategory(Record):
    """An item category the approval is for. None: for everything."""

    __tablename__ = "supplier_approval_categories"
    __kind__ = kind(
        "supplier_approval_category",
        "Approved category",
        plural="Approved categories",
        read="procurement.supplier_approval_category.read",
        change="procurement.supplier_approval_category.change",
        lifecycle=none("moves with its approval"),
        sees=THROUGH_PARENT,
        parent="supplier_approval",
        numbered=True,
        title="category",
        ends=kept("what was approved stays on record"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    supplier_approval: Mapped[UUID] = link("supplier_approval", "Approval", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    category_id: Mapped[UUID | None] = reference(
        "Category",
        why="stock is optional: the category's name is kept beside it",
        of="inventory.item_category",
        kept="category",
        uses=_SHOWN | Use.CREATE,
    )
    category: Mapped[str | None] = text("Category name", 160, uses=Use.FILE)


class SupplierContractStatus(enum.StrEnum):
    DRAFT = "draft"
    ACTIVE = "active"
    COMPLETED = "completed"
    ENDED = "ended"


_CONTRACT = "procurement.supplier_contract.change"


def _left_running(ctx: Any, record_id: str, values: Any) -> Any:
    """What the End early question says before it is pressed."""
    from dotmac_procurement.suppliers import open_orders

    return open_orders(ctx, record_id)


class SupplierContract(Record):
    """An agreement with a supplier that orders can be placed under. Running
    out is read from the end date; no job writes it."""

    __tablename__ = "supplier_contracts"
    __kind__ = kind(
        "supplier_contract",
        "Supplier contract",
        read="procurement.supplier_contract.read",
        change=_CONTRACT,
        title="number",
        lifecycle=steps(
            "status",
            start="draft",
            running=("draft",),
            actions=(
                action(
                    "activate",
                    "Activate",
                    right=_CONTRACT,
                    from_states=("draft",),
                    to="active",
                    undone_by="end_early",
                ),
                action(
                    "complete",
                    "Complete",
                    works_out=_left_running,
                    right=_CONTRACT,
                    from_states=("active",),
                    to="completed",
                    undone_by="can't be undone: make a new contract",
                ),
                lets_go(
                    action(
                        "end_early",
                        "End early",
                        works_out=_left_running,
                        right=_CONTRACT,
                        from_states=("draft", "active"),
                        to="ended",
                        reason=True,
                        undone_by="can't be undone: make a new contract",
                    )
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        files=("draft", "active"),
        ends=kept("orders name their contract"),
        must=(must("value_currency", when=(("value", "not_empty", ""),)),),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_supplier_contracts_number"),
        CheckConstraint("ends_on >= starts_on", name="ck_supplier_contracts_days"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="supplier_contract", prefix="SC", length=40
    )
    supplier: Mapped[UUID] = link_outside(
        "kernel",
        "party",
        "Supplier",
        prerequisite="party_person_catalog.v1",
        uses=_SHOWN | Use.FILTER,
    )
    title: Mapped[str] = text("Title", 200, uses=_SHOWN | Use.SEARCH)
    starts_on: Mapped[date] = day("Starts", uses=_SHOWN)
    ends_on: Mapped[date] = day("Ends", uses=_SHOWN | Use.FILTER)
    value: Mapped[Decimal | None] = amount(
        "Value", currency="value_currency", uses=_SHOWN
    )
    value_currency: Mapped[str | None] = currency("Currency", uses=_SHOWN)
    payment_terms: Mapped[str | None] = text("Payment terms", 500, uses=Use.FORM)
    quote_request: Mapped[UUID | None] = link(
        "quote_request", "Quote request", uses=_SHOWN | Use.FILTER
    )
    note: Mapped[str | None] = text("Note", 500, uses=Use.FORM)
    status: Mapped[SupplierContractStatus] = choice(
        "Status",
        SupplierContractStatus,
        default=SupplierContractStatus.DRAFT,
        uses=_SHOWN | Use.FILTER,
    )


class SupplierReturn(Record):
    """Part or all of a receipt going back. Sending it takes the goods out of
    stock and makes the order wait for them again, in one save."""

    __tablename__ = "supplier_returns"
    __kind__ = kind(
        "supplier_return",
        "Return to supplier",
        read="procurement.supplier_return.read",
        change="procurement.supplier_return.change",
        lifecycle=steps(
            "status",
            start=ReturnStatus.DRAFT.value,
            running=(ReturnStatus.DRAFT.value,),
            actions=(
                action(
                    "approve",
                    "Approve",
                    right="procurement.supplier_return.approve",
                    from_states=(ReturnStatus.DRAFT.value,),
                    sets=("approved_on",),
                    optional=("approved_on",),
                    undone_by="cancel",
                ),
                action(
                    "send",
                    "Send back",
                    right="procurement.supplier_return.send",
                    asks=("inventory.stock_movement.book",),
                    from_states=(ReturnStatus.DRAFT.value,),
                    to=ReturnStatus.SENT.value,
                    undone_by="reverse",
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="procurement.supplier_return.cancel",
                        from_states=(ReturnStatus.DRAFT.value,),
                        to=ReturnStatus.CANCELLED.value,
                        undone_by="can't be undone: nothing was booked; make a new one",
                    )
                ),
                action(
                    "reverse",
                    "Reverse",
                    right="procurement.supplier_return.reverse",
                    asks=("inventory.stock_movement.reverse",),
                    from_states=(ReturnStatus.SENT.value,),
                    to=ReturnStatus.REVERSED.value,
                    reason=True,
                    undone_by="can't be undone, it is the undoing: return again",
                ),
            ),
        ),
        sees=EVERYONE_WITH_THE_RIGHT,
        files=("draft", "sent", "reversed"),
        title="number",
        plural="Returns to suppliers",
        must=(must("lines:supplier_return_line", at="approve", checked_in_code=True),),
        ends=kept("A return is cancelled or reversed; it stays."),
    )
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_supplier_returns_number"),
        {"schema": SCHEMA},
    )

    number: Mapped[str] = numbered(
        "Number", series="supplier_return", prefix="SR", length=40
    )
    receipt: Mapped[UUID] = link(
        "goods_receipt", "Goods receipt", uses=_SHOWN | Use.FILTER
    )
    returned_on: Mapped[date] = day("Returned on", uses=_SHOWN | Use.FILTER)
    explanation: Mapped[str] = text("Why", 500, uses=_SHOWN)
    approved_on: Mapped[date | None] = day("Approved on", uses=Use.LIST)
    #: The lines as they were approved.
    approved_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[ReturnStatus] = choice(
        "Status", ReturnStatus, default=ReturnStatus.DRAFT, uses=_SHOWN | Use.FILTER
    )


class SupplierReturnLine(Record):
    __tablename__ = "supplier_return_lines"
    __kind__ = kind(
        "supplier_return_line",
        "Return line",
        read="procurement.supplier_return_line.read",
        change="procurement.supplier_return_line.change",
        lifecycle=none("moves with its return"),
        sees=THROUGH_PARENT,
        parent="supplier_return",
        numbered=True,
        title="line",
        ends=removed_only("when its return is still a draft"),
    )
    __table_args__ = ({"schema": SCHEMA},)

    supplier_return: Mapped[UUID] = link("supplier_return", "Return", uses=_SHOWN)
    line: Mapped[int] = whole("Line", uses=Use.LIST)
    receipt_line: Mapped[UUID] = link("goods_receipt_line", "Receipt line", uses=_SHOWN)
    returned: Mapped[Decimal] = _figure("Returned", uses=_SHOWN)
    #: The assets of the line's pieces; the server's.
    asset_pieces: Mapped[str | None] = mapped_column(Text(), nullable=True)
    serial_numbers: Mapped[str | None] = text("Serial numbers", uses=Use.FORM)
    serial_id: Mapped[UUID | None] = reference(
        "Serial in stock",
        why="stock is optional: its number is added to the serial numbers",
        of="inventory.serial_number",
        uses=Use.CREATE | Use.CHANGE,
    )


# So a page offers each form: the number is given by the server.
for _model in (
    GoodsReceipt,
    PurchaseOrderChange,
    SupplierReturn,
    SupplierApproval,
    SupplierContract,
):
    _model.__table__.c.number.default = ColumnDefault("")


class OrderShare(Base):
    """A purchase order as the application whose project it is for may read it:
    one row for each of its projects. Never a supplier, price, amount or line."""

    __tablename__ = "order_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_order_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: Who may read the row: the application the project came from.
    application: Mapped[str] = mapped_column(String(120), nullable=False)
    order_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    number: Mapped[str] = mapped_column(String(80), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    ordered_on: Mapped[date] = mapped_column(Date(), nullable=False)
    expected_on: Mapped[date | None] = mapped_column(Date())
    #: The reader's own id of the project, as matched here.
    project: Mapped[str] = mapped_column(String(80), nullable=False)
    #: Set when the order stops being one that application is told of.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(Integer(), nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.text("now()")
    )


class TheirOrder(Base):
    """A purchase another application made for a project of ours, as it last
    said. Read only: nothing is ordered, received or booked from it here."""

    __tablename__ = "their_orders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_their_orders_id"),
        UniqueConstraint(
            "tenant_id",
            "source",
            "other_id",
            name="uq_their_orders_sender",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    other_id: Mapped[str] = mapped_column(String(80), nullable=False)
    source: Mapped[str] = mapped_column(String(120), nullable=False)
    number: Mapped[str] = mapped_column(String(80), nullable=False)
    #: Their word for how far it is; no status of ours.
    their_status: Mapped[str | None] = mapped_column(String(40))
    ordered_on: Mapped[date | None] = mapped_column(Date())
    expected_on: Mapped[date | None] = mapped_column(Date())
    project_id: Mapped[UUID | None] = mapped_column(Uuid())
    project_number: Mapped[str | None] = mapped_column(String(40))
    project_name: Mapped[str | None] = mapped_column(String(200))
    removed: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


ALL_MODELS = (
    PurchaseRequisition,
    PurchaseRequisitionLine,
    SourcingEvent,
    SourcingEventLine,
    SourcingInvitation,
    BidSubmission,
    BidLine,
    BidEvaluation,
    PurchaseOrder,
    PurchaseOrderLine,
    ReceiptObservationRecord,
    ProcurementEvidence,
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrderChange,
    PurchaseOrderChangeLine,
    SupplierReturn,
    SupplierReturnLine,
    SupplierStop,
    SupplierApproval,
    SupplierApprovalProof,
    SupplierApprovalCategory,
    SupplierContract,
    MaterialRelease,
    OrderShare,
    TheirOrder,
)
TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


#: What each id of this module is, where its column does not say it: a link to a
#: record, or an id that is no link, with why.
for _model, _column, _word in (
    (
        ProcurementEvidence,
        "aggregate_id",
        reference(
            "Aggregate", why="any record of purchasing; its kind stands beside it"
        ),
    ),
    (
        PurchaseRequisition,
        "source_event_id",
        reference("Source event", why="the sender's own name for what happened"),
    ),
    (
        BidSubmission,
        "source_event_id",
        reference("Source event", why="the sender's own name for what happened"),
    ),
    (
        SourcingEventLine,
        "source_requisition_line_id",
        link("purchase_request_line", "Source requisition line"),
    ),
    (
        BidEvaluation,
        "event_id",
        reference(
            "Event", why="a database key to sourcing events, no record of its own"
        ),
    ),
    (
        BidEvaluation,
        "selected_bid_id",
        reference(
            "Selected bid",
            why="a database key to bid submissions, no record of its own",
        ),
    ),
    (
        BidLine,
        "event_id",
        reference(
            "Event", why="a database key to bid submissions, no record of its own"
        ),
    ),
    (
        PurchaseOrder,
        "source_evaluation_id",
        reference(
            "Source evaluation",
            why="a database key to bid evaluations, no record of its own",
        ),
    ),
    (ReceiptObservationRecord, "order_id", link("purchase_order", "Order")),
    (
        ReceiptObservationRecord,
        "source_event_id",
        reference("Source event", why="the sender's own name for what happened"),
    ),
):
    _model.__table__.c[_column].info.update(_word.column.info)

# What the register cannot read of the tables that are no record
# (docs/RELATIONSHIP_WORDS.md).
table_words.say(
    BidEvaluation,
    written_by=(
        "procurement.vendor_quote.choose",
        "procurement.quote_request.approve",
        "procurement.quote_request.send_back",
    ),
    shown=False,
)
table_words.say(
    ReceiptObservationRecord,
    written_by=(
        "procurement.goods_receipt.accept",
        "procurement.supplier_return.reverse",
    ),
    shown=False,
)

__all__ = [
    "ALL_MODELS",
    "SCHEMA",
    "TABLES",
    "BidEvaluation",
    "BidLine",
    "BidSubmission",
    "GoodsReceipt",
    "GoodsReceiptLine",
    "ProcurementEvidence",
    "PurchaseOrder",
    "PurchaseOrderChange",
    "PurchaseOrderChangeLine",
    "PurchaseOrderLine",
    "PurchaseRequisition",
    "PurchaseRequisitionLine",
    "ReceiptObservationRecord",
    "SourcingEvent",
    "SourcingEventLine",
    "SourcingInvitation",
    "SupplierReturn",
    "SupplierReturnLine",
    "SupplierStop",
    "SupplierApproval",
    "SupplierApprovalProof",
    "SupplierApprovalCategory",
    "SupplierContract",
]


@event.listens_for(GoodsReceipt, "before_insert")
def _order_named(mapper: Any, connection: Any, receipt: GoodsReceipt) -> None:
    receipt.order_number = connection.scalar(
        select(PurchaseOrder.order_number).where(
            PurchaseOrder.tenant_id == receipt.tenant_id,
            PurchaseOrder.id == receipt.purchase_order,
        )
    )


# what a merge and a retiring do with each column that may name a person
says(
    BidSubmission.supplier_party_id,
    holds(
        "open bid", "status IN ('draft', 'submitted', 'under_evaluation', 'selected')"
    ),
)
says(BidSubmission.supplier_ref, ignored("said by the bid's supplier"))
says(
    MaterialRelease.supplier_party_id,
    holds("material release asked", "status = 'asked'"),
)
says(PurchaseOrderLine.subject_ref, ignored("another record, not a person"))
says(
    PurchaseOrder.supplier_party_id,
    holds("open purchase order", "status NOT IN ('received', 'cancelled', 'closed')"),
)
says(PurchaseOrder.supplier_ref, ignored("said by the order's supplier"))
says(PurchaseRequisitionLine.subject_ref, ignored("another record, not a person"))
says(
    SourcingInvitation.supplier_party_id,
    holds("open invitation to bid", "status IN ('planned', 'asked')"),
)
says(SourcingInvitation.supplier_ref, ignored("said by the invitation's supplier"))
says(
    SupplierApproval.supplier,
    holds("supplier approval", "status IN ('asked', 'approved')"),
)
says(
    SupplierContract.supplier,
    holds("supplier contract in force", "status IN ('draft', 'active')"),
)
says(SupplierStop.supplier, holds("stop on a supplier", "active"))
# it carries the portal and billing ticks an administrator gave: end it, then
# give it again to the one that stays
says(VendorPerson.person_id, holds("place at a supplier", "status = 'active'"))
says(
    VendorPerson.supplier_id,
    holds("person who speaks for this supplier", "status = 'active'"),
)

# who these name when two are put together or one is retired (party_held)
says(PurchaseRequisition.requester_ref, ignored("who asked, kept as it was"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        BidSubmission,
        "typed_by",
        reference(
            "Typed by",
            why=(
                "Our person who typed the bid for the vendor, empty where the vendor "
                "typed it; while amounts are sealed a draft is shown to them only."
            ),
        ),
    ),
    (
        GoodsReceiptLine,
        "intake_account",
        reference(
            "Intake account",
            why=(
                "The account the receipt was booked to as received and not billed; "
                "the bill and a return are booked against the same one."
            ),
        ),
    ),
    (
        OrderShare,
        "order_id",
        reference("Order", why="The purchase order this copy is of; no database key."),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
