"""Outside-plant identity and continuity evidence in ``mod_fiber``."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("fiber")


class Structure(Base):
    __tablename__ = "structures"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_structures_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_fiber_structures_tenant_code"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    location_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    #: "latitude,longitude" for the map.
    position: Mapped[str | None] = mapped_column(String(40))
    asset_ref: Mapped[str | None] = mapped_column(String(200))
    source_ref: Mapped[str | None] = mapped_column(String(240))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The day it stopped being there; it stays for its history.
    retired_on: Mapped[date | None] = mapped_column(Date)
    #: Cable ends it takes; empty is not counted.
    capacity: Mapped[int | None] = mapped_column(Integer)


class Cable(Base):
    __tablename__ = "cables"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_cables_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_fiber_cables_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "start_structure_id"],
            [f"{SCHEMA}.structures.tenant_id", f"{SCHEMA}.structures.id"],
            name="fk_fiber_cables_start",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "end_structure_id"],
            [f"{SCHEMA}.structures.tenant_id", f"{SCHEMA}.structures.id"],
            name="fk_fiber_cables_end",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    strand_count: Mapped[int] = mapped_column(Integer, nullable=False)
    start_structure_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    end_structure_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    route_ref: Mapped[str | None] = mapped_column(String(200))
    #: Points separated by ";", for the map.
    route_path: Mapped[str | None] = mapped_column(Text)
    asset_ref: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The day it stopped being there; it stays for its history.
    retired_on: Mapped[date | None] = mapped_column(Date)


class Strand(Base):
    __tablename__ = "strands"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_strands_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "cable_id", "ordinal", name="uq_fiber_strand_ordinal"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "cable_id"],
            [f"{SCHEMA}.cables.tenant_id", f"{SCHEMA}.cables.id"],
            name="fk_fiber_strands_cable",
            ondelete="CASCADE",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    cable_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    colour_code: Mapped[str] = mapped_column(String(40), nullable=False)
    #: Cable, number and colour: how a person picks it.
    label: Mapped[str] = mapped_column(
        String(140), nullable=False, default="", server_default=""
    )
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Splice(Base):
    __tablename__ = "splices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_splices_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "left_strand_id",
            "right_strand_id",
            name="uq_fiber_splice_pair",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "structure_id"],
            [f"{SCHEMA}.structures.tenant_id", f"{SCHEMA}.structures.id"],
            name="fk_fiber_splices_structure",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "left_strand_id"],
            [f"{SCHEMA}.strands.tenant_id", f"{SCHEMA}.strands.id"],
            name="fk_fiber_splices_left",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "right_strand_id"],
            [f"{SCHEMA}.strands.tenant_id", f"{SCHEMA}.strands.id"],
            name="fk_fiber_splices_right",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    structure_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    left_strand_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    right_strand_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    loss_db: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Termination(Base):
    __tablename__ = "terminations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_terminations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "strand_id",
            "endpoint_ref",
            name="uq_fiber_termination_endpoint",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "structure_id"],
            [f"{SCHEMA}.structures.tenant_id", f"{SCHEMA}.structures.id"],
            name="fk_fiber_terminations_structure",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "strand_id"],
            [f"{SCHEMA}.strands.tenant_id", f"{SCHEMA}.strands.id"],
            name="fk_fiber_terminations_strand",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    structure_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    strand_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    endpoint_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    port_ref: Mapped[str | None] = mapped_column(String(200))
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class FieldObservation(Base):
    __tablename__ = "field_observations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_observations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "evidence_ref", name="uq_fiber_observation_evidence"
        ),
        Index(
            "ix_fiber_observations_subject", "tenant_id", "subject_ref", "observed_at"
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    observation_kind: Mapped[str] = mapped_column(String(80), nullable=False)
    result_code: Mapped[str] = mapped_column(String(120), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    actor_ref: Mapped[str | None] = mapped_column(String(200))


class Change(Base):
    __tablename__ = "changes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_changes_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_fiber_changes_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "design_id"],
            [f"{SCHEMA}.designs.tenant_id", f"{SCHEMA}.designs.id"],
            name="fk_fiber_changes_design",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    summary: Mapped[str] = mapped_column(String(240), nullable=False)
    subject_refs: Mapped[list[str]] = mapped_column(JSON, nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False)
    desired_fingerprint: Mapped[str] = mapped_column(String(128), nullable=False)
    as_built_fingerprint: Mapped[str | None] = mapped_column(String(128))
    requested_by_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    approval_ref: Mapped[str | None] = mapped_column(String(240))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: What is changed, of which record, and to what.
    asset_kind: Mapped[str | None] = mapped_column(String(20))
    asset_id: Mapped[uuid.UUID | None] = mapped_column()
    operation: Mapped[str | None] = mapped_column(String(8))
    payload: Mapped[dict[str, str] | None] = mapped_column(JSON)
    #: The same, as a person reads it.
    what: Mapped[str | None] = mapped_column(String(1000))
    requested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decided_by_ref: Mapped[str | None] = mapped_column(String(200))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_note: Mapped[str | None] = mapped_column(String(500))
    approval_run_id: Mapped[uuid.UUID | None] = mapped_column()
    #: The issued design it was built to.
    design_id: Mapped[uuid.UUID | None] = mapped_column()


class Trace(Base):
    """Where a strand goes, as the joins stood when it was asked."""

    __tablename__ = "traces"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_traces_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "end_id"],
            [f"{SCHEMA}.terminations.tenant_id", f"{SCHEMA}.terminations.id"],
            name="fk_fiber_traces_end",
            ondelete="CASCADE",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    end_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    made_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: It ran to a far end; else it says where the record stops.
    complete: Mapped[bool] = mapped_column(Boolean, nullable=False)
    loss_db: Mapped[Decimal | None] = mapped_column(Numeric(10, 4))
    found: Mapped[str] = mapped_column(String(4000), nullable=False)


class FiberEvent(Base):
    __tablename__ = "fiber_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_events_tenant_id_id"),
        Index("ix_fiber_events_aggregate", "tenant_id", "aggregate_ref", "occurred_at"),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    aggregate_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    event_type: Mapped[str] = mapped_column(String(80), nullable=False)
    evidence_ref: Mapped[str] = mapped_column(String(240), nullable=False)
    payload: Mapped[dict[str, str]] = mapped_column(JSON, nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class SplitterPort(Base):
    """One side of a splitter. A strand ends on it through its termination's
    ``port_ref``, which names this row."""

    __tablename__ = "splitter_ports"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_splitter_ports_id"),
        UniqueConstraint(
            "tenant_id",
            "structure_id",
            "role",
            "number",
            name="uq_fiber_splitter_port_place",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "structure_id"],
            [f"{SCHEMA}.structures.tenant_id", f"{SCHEMA}.structures.id"],
            name="fk_fiber_splitter_ports_structure",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "role IN ('input', 'output') AND number > 0",
            name="ck_fiber_splitter_port_shape",
        ),
        Index(
            "uq_fiber_splitter_one_input",
            "tenant_id",
            "structure_id",
            unique=True,
            postgresql_where=text("role = 'input'"),
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    structure_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    role: Mapped[str] = mapped_column(String(8), nullable=False)
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The day it stopped being there; it stays for its history.
    retired_on: Mapped[date | None] = mapped_column(Date)
    #: ``free``, ``reserved`` or ``used``; a cable end makes it used.
    use: Mapped[str] = mapped_column(
        String(8), nullable=False, default="free", server_default="free"
    )
    reserved_for: Mapped[str | None] = mapped_column(String(200))


class Design(Base):
    """One version of what is to be built."""

    __tablename__ = "designs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_designs_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "code", "version", name="uq_fiber_design_version"
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    code: Mapped[str] = mapped_column(String(80), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    for_ref: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    summary: Mapped[str | None] = mapped_column(String(2000))
    route_path: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    drawn_by_ref: Mapped[str] = mapped_column(String(200), nullable=False)
    issued_by_ref: Mapped[str | None] = mapped_column(String(200))
    issued_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The record it is drawn for, as "<kind>:<id>"; ``for_ref`` holds its words.
    request_ref: Mapped[str | None] = mapped_column(String(80))


class FibreTest(Base):
    """What was measured at a fibre end when something was installed."""

    __tablename__ = "fibre_tests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_fiber_tests_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "end_id"],
            [f"{SCHEMA}.terminations.tenant_id", f"{SCHEMA}.terminations.id"],
            name="fk_fiber_tests_end",
            ondelete="RESTRICT",
        ),
        {"schema": SCHEMA},
    )
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    end_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    job_ref: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    wavelength_nm: Mapped[int | None] = mapped_column(Integer)
    power_dbm: Mapped[Decimal | None] = mapped_column(Numeric(18, 6))
    passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    tested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    tested_by_ref: Mapped[str] = mapped_column(String(200), nullable=False)


ALL_MODELS = (
    Design,
    FibreTest,
    SplitterPort,
    Structure,
    Cable,
    Strand,
    Splice,
    Termination,
    FieldObservation,
    Change,
    FiberEvent,
    Trace,
)
TENANT_TABLES = tuple(model.__tablename__ for model in ALL_MODELS)
__all__ = [
    "Design",
    "FibreTest",
    "ALL_MODELS",
    "Cable",
    "Change",
    "FiberEvent",
    "FieldObservation",
    "SCHEMA",
    "SplitterPort",
    "Splice",
    "Strand",
    "Structure",
    "TENANT_TABLES",
    "Termination",
    "Trace",
]


# what a merge and a retiring do with each column that may name a person
says(FieldObservation.subject_ref, ignored("a service or a device, not a person"))


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        Change,
        "asset_id",
        reference(
            "Plant record",
            why=(
                "The plant record that is changed, of the kind beside it; no database "
                "key."
            ),
        ),
    ),
    (
        Change,
        "approval_run_id",
        reference(
            "Approval",
            why=(
                "The run of the approvals module that decides the change, where that "
                "is on: only that run's answer is taken. No database key."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
