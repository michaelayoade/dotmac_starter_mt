"""Tenant-scoped persistence for physical work execution."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Party, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, moves, says
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    event,
    false,
    inspect,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

SCHEMA = module_schema("workorders")


class WorkOrder(Base, TimestampMixin):
    __tablename__ = "work_orders"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "follows_id"],
            [f"{SCHEMA}.work_orders.tenant_id", f"{SCHEMA}.work_orders.id"],
            name="fk_work_orders_follows_id",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_work_orders_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "public_id", name="uq_work_orders_tenant_public_id"
        ),
        Index("ix_work_orders_tenant_status", "tenant_id", "status"),
        ForeignKeyConstraint(
            ["tenant_id", "earning_payee_id"],
            [Party.__table__.c.tenant_id, Party.__table__.c.id],
            ondelete="RESTRICT",
            name="fk_work_orders_earning_payee",
        ),
        Index("ix_work_orders_tenant_earning_payee", "tenant_id", "earning_payee_id"),
        Index("ix_work_orders_tenant_project", "tenant_id", "project_id"),
        Index("ix_work_orders_tenant_task", "tenant_id", "task_id"),
        UniqueConstraint(
            "tenant_id", "order_line_id", name="uq_work_orders_tenant_order_line"
        ),
        Index("ix_work_orders_tenant_assignee", "tenant_id", "current_assignee_id"),
        Index("ix_work_orders_tenant_day_order", "tenant_id", "day_order"),
        *(
            ForeignKeyConstraint(
                ["tenant_id", f"{who}_id"],
                [Party.__table__.c.tenant_id, Party.__table__.c.id],
                name=f"fk_work_orders_{who}",
            )
            for who in ("customer", "installer")
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    public_id: Mapped[str] = mapped_column(String(80), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    #: Set while the sold order waits for money: nothing starts it.
    held_why: Mapped[str | None] = mapped_column(String(120))
    priority: Mapped[str] = mapped_column(String(20), nullable=False)
    work_type: Mapped[str | None] = mapped_column(String(80))
    current_assignee_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The finished or called-off visit this one was made to follow.
    follows_id: Mapped[UUID | None] = mapped_column(Uuid())
    current_assignee_kind: Mapped[str | None] = mapped_column(String(40))
    scheduled_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    scheduled_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The time first agreed, kept when the visit is moved.
    first_agreed_start: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The visit's place in its installer's day, "2030-01-02 03", set by hand.
    day_order: Mapped[str | None] = mapped_column(String(16))
    estimated_duration_minutes: Mapped[int | None] = mapped_column(Integer)
    address: Mapped[str | None] = mapped_column(String(255))
    access_notes: Mapped[str | None] = mapped_column(Text)
    required_skills: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    tags: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    minimum_photo_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    customer_signoff_required: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    signature_unavailable_reason_allowed: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False
    )
    required_evidence_kinds: Mapped[list[str]] = mapped_column(
        JSON, default=list, nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    total_active_seconds: Mapped[int] = mapped_column(
        Integer, default=0, nullable=False
    )
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    #: Who the visit is for; told when it moves. An installer never sees this.
    customer_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The installer (a person in Party) who sees it in their portal.
    installer_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Who to ask for there; all an installer is told about the customer.
    contact_name: Mapped[str | None] = mapped_column(String(200))
    contact_phone: Mapped[str | None] = mapped_column(String(40))
    #: A questionnaire that must be answered before the visit is done.
    questionnaire: Mapped[str | None] = mapped_column(String(80))
    #: Why it was not done.
    outcome_reason: Mapped[str | None] = mapped_column(Text)
    #: The service an installation makes ready.
    service_ref: Mapped[str | None] = mapped_column(String(80))
    #: What it is part of, where projects are installed, with the names it had.
    project_id: Mapped[UUID | None] = mapped_column(Uuid())
    project_name: Mapped[str | None] = mapped_column(String(200))
    task_id: Mapped[UUID | None] = mapped_column(Uuid())
    task_title: Mapped[str | None] = mapped_column(String(200))
    #: The sold order line it was made for.
    order_line_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The sales line the visit's project was made for.
    sold_line_id: Mapped[UUID | None] = mapped_column(Uuid())
    ticket_id: Mapped[UUID | None] = mapped_column(Uuid())
    ticket_title: Mapped[str | None] = mapped_column(String(200))
    service_id: Mapped[UUID | None] = mapped_column(Uuid())
    service_title: Mapped[str | None] = mapped_column(String(200))
    change_request_id: Mapped[UUID | None] = mapped_column(Uuid())
    moving: Mapped[bool] = mapped_column(Boolean(), default=False, nullable=False)
    #: What the customer said of the finished work: "signed" or "refused".
    signoff: Mapped[str | None] = mapped_column(String(10))
    signed_name: Mapped[str | None] = mapped_column(String(120))
    signed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    signoff_reason: Mapped[str | None] = mapped_column(String(255))
    #: "customer_portal" or "typed_in": whose hand gave the answer.
    signoff_by: Mapped[str | None] = mapped_column(String(20))
    #: At a move: whether the old device was taken along or left behind.
    old_device: Mapped[str | None] = mapped_column(String(16))
    order_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: Set when that order was cancelled: a person decides what happens here.
    order_cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Skills asked for, as the planning rules name them, comma between them.
    skills: Mapped[str | None] = mapped_column(String(255))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    en_route_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    arrived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When the visit was called off; a later change to it does not move this.
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When the installer last said they left; each press is kept as an event.
    left_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Where used material is taken from, and when it was taken.
    warehouse_id: Mapped[str | None] = mapped_column(String(36))
    material_booked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: What the installer earns: an amount to approve. Paid by a supplier bill.
    earning_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    earning_currency: Mapped[str | None] = mapped_column(String(3))
    earning_approved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    #: Who is paid, fixed when the amount was approved, as on the visit's day:
    #: a supplier, or nobody where it is our own employee (paid through salary).
    #: Neither: it could not be said then.
    earning_payee_id: Mapped[UUID | None] = mapped_column(Uuid())
    earning_own_staff: Mapped[bool] = mapped_column(
        Boolean(), default=False, server_default=false(), nullable=False
    )


class _WorkOrderChild:
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    work_order_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class WorkOrderAssignment(Base, _WorkOrderChild, TimestampMixin):
    __tablename__ = "work_order_assignments"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_work_order_assignments_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "client_assignment_id",
            name="uq_work_order_assignments_tenant_client",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "work_order_id"],
            [f"{SCHEMA}.work_orders.tenant_id", f"{SCHEMA}.work_orders.id"],
            ondelete="CASCADE",
            name="fk_work_order_assignments_work_order",
        ),
        Index(
            "ix_work_order_assignments_tenant_work_order",
            "tenant_id",
            "work_order_id",
        ),
        Index(
            "uq_work_order_assignments_one_active",
            "tenant_id",
            "work_order_id",
            unique=True,
            postgresql_where=text("active"),
            sqlite_where=text("active = 1"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    assignee_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    assignee_kind: Mapped[str] = mapped_column(String(40), nullable=False)
    assigned_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    client_assignment_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    assigned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    unassigned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unassigned_by_id: Mapped[UUID | None] = mapped_column(Uuid())
    unassignment_reason: Mapped[str | None] = mapped_column(Text)


# The visit holds who it is assigned to; no page shows these rows.
table_words.say(
    WorkOrderAssignment,
    written_by=(
        "dotmac_work_orders.service:assign_work_order",
        "dotmac_work_orders.service:unassign_work_order",
    ),
    shown=False,
)


class WorkOrderEvent(Base, _WorkOrderChild):
    __tablename__ = "work_order_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_work_order_events_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "client_event_id",
            name="uq_work_order_events_tenant_client",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "work_order_id"],
            [f"{SCHEMA}.work_orders.tenant_id", f"{SCHEMA}.work_orders.id"],
            ondelete="CASCADE",
            name="fk_work_order_events_work_order",
        ),
        Index(
            "ix_work_order_events_tenant_work_order_occurred",
            "tenant_id",
            "work_order_id",
            "occurred_at",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    actor_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    event: Mapped[str] = mapped_column(String(40), nullable=False)
    previous_status: Mapped[str] = mapped_column(String(20), nullable=False)
    new_status: Mapped[str] = mapped_column(String(20), nullable=False)
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    note: Mapped[str | None] = mapped_column(Text)
    payload: Mapped[dict[str, object]] = mapped_column(
        JSON, default=dict, nullable=False
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    client_event_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


# Shown only as figures: on the agreed day, and the days a service waited.
table_words.say(
    WorkOrderEvent,
    read=("work_orders.visit.read", "services.service.read"),
    written_by=(
        "dotmac_work_orders.moments:keep",
        "dotmac_work_orders.service:apply_execution_event",
    ),
    sees=table_words.STAFF,
)


class WorkOrderWorkLog(Base, _WorkOrderChild, TimestampMixin):
    __tablename__ = "work_order_worklogs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_work_order_worklogs_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "client_worklog_id",
            name="uq_work_order_worklogs_tenant_client",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "work_order_id"],
            [f"{SCHEMA}.work_orders.tenant_id", f"{SCHEMA}.work_orders.id"],
            ondelete="CASCADE",
            name="fk_work_order_worklogs_work_order",
        ),
        Index(
            "ix_work_order_worklogs_tenant_actor_start",
            "tenant_id",
            "actor_id",
            "started_at",
        ),
        Index(
            "uq_work_order_worklogs_one_open_actor",
            "tenant_id",
            "actor_id",
            unique=True,
            postgresql_where=text("ended_at IS NULL AND active"),
            sqlite_where=text("ended_at IS NULL AND active = 1"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    actor_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    client_worklog_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


table_words.say(
    WorkOrderWorkLog,
    written_by=(
        "dotmac_work_orders.service:_start_timer",
        "dotmac_work_orders.service:_stop_timer",
    ),
    shown=False,
)


class WorkOrderNote(Base, _WorkOrderChild):
    __tablename__ = "work_order_notes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_work_order_notes_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "client_note_id", name="uq_work_order_notes_tenant_client"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "work_order_id"],
            [f"{SCHEMA}.work_orders.tenant_id", f"{SCHEMA}.work_orders.id"],
            ondelete="CASCADE",
            name="fk_work_order_notes_work_order",
        ),
        Index("ix_work_order_notes_tenant_work_order", "tenant_id", "work_order_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    author_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    client_note_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    internal: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    metadata_: Mapped[dict[str, object]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


# No page of this module shows them.
table_words.say(
    WorkOrderNote,
    written_by=("dotmac_work_orders.service:add_note",),
    shown=False,
)


class WorkOrderEvidence(Base, _WorkOrderChild, TimestampMixin):
    __tablename__ = "work_order_evidence"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_work_order_evidence_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "client_evidence_id",
            name="uq_work_order_evidence_tenant_client",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "work_order_id"],
            [f"{SCHEMA}.work_orders.tenant_id", f"{SCHEMA}.work_orders.id"],
            ondelete="CASCADE",
            name="fk_work_order_evidence_work_order",
        ),
        Index(
            "ix_work_order_evidence_tenant_work_order_kind",
            "tenant_id",
            "work_order_id",
            "kind",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    artifact_reference: Mapped[str] = mapped_column(
        String(255), nullable=False, info={"file_reference": True}
    )
    recorded_by_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    client_evidence_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    captured_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    metadata_: Mapped[dict[str, object]] = mapped_column(
        "metadata", JSON, default=dict, nullable=False
    )


# Read only to see that completion has its evidence.
table_words.say(
    WorkOrderEvidence,
    written_by=("dotmac_work_orders.service:add_evidence",),
    shown=False,
)


class VisitMaterial(Base, _WorkOrderChild, TimestampMixin):
    """Material used on a visit; the stock movement is inventory's."""

    __tablename__ = "visit_materials"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_visit_materials_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "work_order_id", "line", name="uq_visit_materials_line"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "work_order_id"],
            [f"{SCHEMA}.work_orders.tenant_id", f"{SCHEMA}.work_orders.id"],
            ondelete="CASCADE",
            name="fk_visit_materials_work_order",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    line: Mapped[int] = mapped_column(Integer, nullable=False)
    item_id: Mapped[str] = mapped_column(String(36), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(18, 6), nullable=False)
    lot_code: Mapped[str | None] = mapped_column(String(100))
    serial_numbers: Mapped[str | None] = mapped_column(Text)


class VisitShare(Base):
    """A work order as another application may read it; ``id`` is the visit's.
    Never its title, customer, address, technician, note or money."""

    __tablename__ = "visit_shares"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_visit_shares_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = mapped_column(Uuid(), primary_key=True)
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    number: Mapped[str] = mapped_column(String(80), nullable=False)
    sort: Mapped[str | None] = mapped_column(String(80))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    planned_on: Mapped[date | None] = mapped_column(Date)
    done_on: Mapped[date | None] = mapped_column(Date)
    #: This application's own id of the project; the reader matches it.
    project: Mapped[UUID | None] = mapped_column(Uuid())
    #: Set while the visit is removed: the other application is told it is gone.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Stamped by the database, for the list another application reads.
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )


class TheirVisit(Base):
    """A work order another application keeps, as it last said. Read only:
    nothing here is made from it, and that application alone changes it."""

    __tablename__ = "their_visits"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_their_visits_id"),
        UniqueConstraint(
            "tenant_id",
            "source",
            "other_id",
            name="uq_their_visits_sender",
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
    visit_kind: Mapped[str | None] = mapped_column(String(80))
    #: Their word for how far it is; no status of ours.
    their_status: Mapped[str | None] = mapped_column(String(40))
    planned_on: Mapped[date | None] = mapped_column(Date)
    done_on: Mapped[date | None] = mapped_column(Date)
    #: Their id of the project, and ours where the two are matched.
    their_project: Mapped[str | None] = mapped_column(String(80))
    project_id: Mapped[UUID | None] = mapped_column(Uuid())
    project_number: Mapped[str | None] = mapped_column(String(40))
    project_name: Mapped[str | None] = mapped_column(String(200))
    removed: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=false()
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


TENANT_TABLES: tuple[str, ...] = (
    "work_orders",
    "work_order_assignments",
    "work_order_events",
    "work_order_worklogs",
    "work_order_notes",
    "work_order_evidence",
    "visit_materials",
    "review_points",
    "visit_reviews",
    "visit_shares",
    "their_visits",
)

# Recorded rows the database would remove with their parent: the ORM takes them.
WorkOrder.materials = relationship(VisitMaterial, cascade="all, delete-orphan")

#: Before these, a planned time is only proposed.
_PROPOSED = ("draft", "offered", "canceled")


@event.listens_for(WorkOrder.scheduled_start, "set", active_history=True)
@event.listens_for(WorkOrder.status, "set", active_history=True)
def _keep_what_was(row: object, value: object, old: object, initiator: object) -> None:
    """Only so that the value before is at hand when the row is saved."""


@event.listens_for(WorkOrder, "before_insert")
@event.listens_for(WorkOrder, "before_update")
def _keep_when_canceled(mapper: object, connection: object, row: WorkOrder) -> None:
    """Here, so that no road of calling a visit off can leave it out."""
    if row.status == "canceled" and row.canceled_at is None:
        state = inspect(row)
        was = state.committed_state if state.has_identity else {"status": None}
        if "status" in was:  # it is called off by this save
            row.canceled_at = datetime.now(UTC)


@event.listens_for(WorkOrder.scheduled_start, "set")
@event.listens_for(WorkOrder.installer_id, "set", active_history=True)
def _order_again(row: WorkOrder, value: object, old: object, initiator: object) -> None:
    """A visit moved to another time or installer has no place in a day yet."""
    if value != old:
        row.day_order = None


@event.listens_for(WorkOrder, "before_insert")
@event.listens_for(WorkOrder, "before_update")
def _keep_first_agreed(mapper: object, connection: object, row: WorkOrder) -> None:
    """Here, so that no road of planning a visit can leave it out. Set by the
    save that first makes the time agreed: the time was empty until now, or the
    visit leaves draft or offered. A visit from before stays empty, which is
    "not known": its time now may already be a moved one."""
    if (
        row.first_agreed_start is not None
        or row.scheduled_start is None
        or row.status in _PROPOSED
    ):
        return
    state = inspect(row)
    if state.has_identity:
        was = state.committed_state
        had_no_time = "scheduled_start" in was and was["scheduled_start"] is None
        if not had_no_time and was.get("status") not in ("draft", "offered"):
            return
    row.first_agreed_start = row.scheduled_start


__all__ = [
    "SCHEMA",
    "TheirVisit",
    "VisitShare",
    "VisitMaterial",
    "TENANT_TABLES",
    "WorkOrder",
    "WorkOrderAssignment",
    "WorkOrderEvidence",
    "WorkOrderEvent",
    "WorkOrderNote",
    "WorkOrderWorkLog",
]


# what a merge and a retiring do with each column that may name a person
# what is done stays with the record it was done under: only open visits move
_OPEN = "status NOT IN ('approved', 'canceled')"
says(
    WorkOrderAssignment.assignee_id,
    moves(
        "visit assignment",
        "active",
        in_merge="active AND work_order_id IN "  # noqa: S608
        f"(SELECT id FROM {SCHEMA}.work_orders WHERE {_OPEN})",
    ),
)
says(WorkOrder.customer_id, moves("visit", "status NOT IN ('approved', 'canceled')"))
says(
    WorkOrder.installer_id,
    moves(
        "visit to do",
        "status NOT IN ('approved', 'canceled')",
        in_merge="status NOT IN ('approved', 'canceled')",
    ),
)
says(
    WorkOrder.earning_payee_id,
    ignored("money, kept in the name it was made in"),
)

# who these name when two are put together or one is retired (party_held)
# the visit's own note of who has it goes with the assignment
says(
    WorkOrder.current_assignee_id,
    moves("visit assignment", _OPEN, in_merge=_OPEN),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        WorkOrder,
        "current_assignee_id",
        reference(
            "Assigned to",
            why=(
                "Who has the visit now, of the kind beside it. Where no installer is "
                "named they are the one on it: they may be asked for the customer's "
                "identity paper and may say what is wrong with the place. Moved when "
                "two people are put together. No database key."
            ),
        ),
    ),
    (
        WorkOrder,
        "order_id",
        reference(
            "Order",
            why=(
                "The sold order the visit was made for: the order's cancelling is "
                "told to the visit by it. No database key."
            ),
        ),
    ),
    (
        WorkOrderAssignment,
        "assignee_id",
        reference(
            "Assigned to",
            why=(
                "Who the visit was given to, of the kind beside it. An open visit's "
                "is moved when two people are put together. No database key."
            ),
        ),
    ),
    (
        WorkOrderAssignment,
        "assigned_by_id",
        reference(
            "Given by",
            why=(
                "Who gave the visit, as the command that gave it named them; the "
                "module does not check it and no rule reads it. No database key."
            ),
        ),
    ),
    (
        WorkOrderAssignment,
        "unassigned_by_id",
        reference(
            "Taken back by",
            why=(
                "Who took the visit back, as the command that took it back named "
                "them; the module does not check it and no rule reads it. No database"
                " key."
            ),
        ),
    ),
    (
        WorkOrderAssignment,
        "client_assignment_id",
        reference(
            "Sent as",
            why=(
                "The id the command gave this assignment, so that a repeat is taken "
                "once; it names no record."
            ),
        ),
    ),
    (
        WorkOrderEvent,
        "actor_id",
        reference(
            "Done by",
            why=(
                "Who made the press, where a person pressed or a command named them; "
                "all noughts for what the module notes itself, such as a day agreed. "
                "An installer sees when their own or their team's presses were made. "
                "No database key."
            ),
        ),
    ),
    (
        WorkOrderEvent,
        "client_event_id",
        reference(
            "Sent as",
            why=(
                "Makes a repeat be taken once: the id the sender gave, or a new one "
                "where the module notes the press itself. It names no record."
            ),
        ),
    ),
    (
        WorkOrderWorkLog,
        "actor_id",
        reference(
            "Worked by",
            why=(
                "Who does the work, as the command named them: one person has one "
                "work timer open at a time, and only theirs is stopped by their "
                "press. No database key."
            ),
        ),
    ),
    (
        WorkOrderWorkLog,
        "client_worklog_id",
        reference(
            "Sent as",
            why=(
                "Makes a repeat be taken once: made from the press that started the "
                "timer. It names no record."
            ),
        ),
    ),
    (
        WorkOrderNote,
        "author_id",
        reference(
            "Written by",
            why=(
                "Who wrote the note, as the command that added it named them; the "
                "module does not check it and no rule reads it. No database key."
            ),
        ),
    ),
    (
        WorkOrderNote,
        "client_note_id",
        reference(
            "Sent as",
            why=(
                "The id the command gave this note, so that a repeat is taken once; "
                "it names no record."
            ),
        ),
    ),
    (
        WorkOrderEvidence,
        "recorded_by_id",
        reference(
            "Recorded by",
            why=(
                "Who recorded the proof, as the command that added it named them; the"
                " module does not check it and no rule reads it. No database key."
            ),
        ),
    ),
    (
        WorkOrderEvidence,
        "client_evidence_id",
        reference(
            "Sent as",
            why=(
                "The id the command gave this proof, so that a repeat is taken once; "
                "it names no record."
            ),
        ),
    ),
    (
        VisitShare,
        "project",
        reference(
            "Project",
            why=(
                "This application's own id of the visit's project, for the other "
                "application to match; no database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
