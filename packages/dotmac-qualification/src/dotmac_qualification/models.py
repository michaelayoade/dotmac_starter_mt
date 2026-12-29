"""Qualification persistence contract."""

from __future__ import annotations

import enum
from datetime import datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.doctype import link_outside, reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.places import Place
from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_qualification.contracts import DecisionOutcome

SCHEMA = module_schema("qual")


class QualificationCase(Base, TimestampMixin):
    __tablename__ = "qualification_cases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_qualification_cases_tenant_id_id"),
        Index(
            "ix_qualification_cases_tenant_subject", "tenant_id", "subject_reference"
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    subject_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    specification_reference: Mapped[str] = mapped_column(String(160), nullable=False)
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    closed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class QualificationEvidence(Base, TimestampMixin):
    __tablename__ = "qualification_evidence"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_qualification_evidence_tenant_id_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            [
                f"{SCHEMA}.qualification_cases.tenant_id",
                f"{SCHEMA}.qualification_cases.id",
            ],
            ondelete="CASCADE",
            name="fk_qualification_evidence_tenant_case",
        ),
        Index(
            "ix_qualification_evidence_tenant_case_valid",
            "tenant_id",
            "case_id",
            "valid_until",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    source_type: Mapped[str] = mapped_column(String(60), nullable=False)
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    valid_until: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    facts: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)


class QualificationDecision(Base, TimestampMixin):
    __tablename__ = "qualification_decisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_qualification_decisions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "case_id", name="uq_qualification_decisions_tenant_case"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            [
                f"{SCHEMA}.qualification_cases.tenant_id",
                f"{SCHEMA}.qualification_cases.id",
            ],
            ondelete="CASCADE",
            name="fk_qualification_decisions_tenant_case",
        ),
        Index("ix_qualification_decisions_tenant_expiry", "tenant_id", "expires_at"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    case_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    outcome: Mapped[DecisionOutcome] = mapped_column(
        sa.Enum(
            DecisionOutcome,
            name="qualification_decision_outcome",
            native_enum=False,
            values_callable=lambda cls: [member.value for member in cls],
            create_constraint=True,
        ),
        nullable=False,
    )
    decided_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    rationale: Mapped[str] = mapped_column(Text, nullable=False)


class NetworkState(enum.StrEnum):
    PLANNED = "planned"
    BEING_BUILT = "being_built"
    READY = "ready"
    NOT_PLANNED = "not_planned"


class CoverageAnswer(enum.StrEnum):
    YES = "yes"
    NO = "no"
    MUST_BE_BUILT = "must_be_built"
    #: Nothing recorded tells: somebody has to look. Never read as no.
    CHECK = "check"


class CoverageReason(enum.StrEnum):
    NO_COVERAGE = "no_coverage"
    NOT_SOLD_HERE = "not_sold_here"
    NOT_BUILT_YET = "not_built_yet"
    TECHNOLOGY = "technology_not_possible"
    NO_CAPACITY = "no_capacity"
    TOO_FAR = "too_far"


class BuildingStatus(enum.StrEnum):
    ASKED = "asked"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"


def _choice(values: type[enum.StrEnum]) -> sa.Enum:
    """Kept as text in the database."""
    return sa.Enum(
        values,
        native_enum=False,
        length=32,
        values_callable=lambda cls: [member.value for member in cls],
    )


def _tenant_column() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


class CoverageArea(Base, TimestampMixin):
    __tablename__ = "coverage_areas"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_coverage_areas_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_coverage_areas_tenant_code"),
        ForeignKeyConstraint(
            ["tenant_id", "place_id"],
            [Place.__table__.c.tenant_id, Place.__table__.c.id],
            name="fk_coverage_areas_place_id",
            ondelete="RESTRICT",
        ),
        Index(
            "uq_coverage_areas_active_name",
            "tenant_id",
            "name",
            unique=True,
            postgresql_where=sa.text("is_active"),
            sqlite_where=sa.text("is_active"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    code: Mapped[str | None] = mapped_column(String(60))
    #: A place from the application's places: this place and all under it.
    place_id: Mapped[UUID | None] = link_outside(
        "kernel", "place", "Place", prerequisite="places.v1"
    )
    zone: Mapped[str | None] = mapped_column(String(60))
    #: Pieces of [latitude, longitude] points.
    border: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    serviceable: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False)
    network: Mapped[str] = mapped_column(_choice(NetworkState), nullable=False)
    expected_installation: Mapped[str | None] = mapped_column(String(160))
    #: Comma-separated; empty means all.
    technologies: Mapped[str | None] = mapped_column(String(500))
    has_room: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, default=True)
    max_km: Mapped[Decimal | None] = mapped_column(sa.Numeric(9, 3))
    priority: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    notes: Mapped[str | None] = mapped_column(Text)
    is_active: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False, default=True)


def _area_key(name: str) -> ForeignKeyConstraint:
    return ForeignKeyConstraint(
        ["tenant_id", "area_id"],
        [f"{SCHEMA}.coverage_areas.tenant_id", f"{SCHEMA}.coverage_areas.id"],
        ondelete="RESTRICT",
        name=name,
    )


class CoverageCheck(Base, TimestampMixin):
    """Never changed: a new one is made."""

    __tablename__ = "coverage_checks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_coverage_checks_tenant_id_id"),
        _area_key("fk_coverage_checks_area"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    latitude: Mapped[Decimal] = mapped_column(sa.Numeric(9, 6), nullable=False)
    longitude: Mapped[Decimal] = mapped_column(sa.Numeric(9, 6), nullable=False)
    technology: Mapped[str | None] = mapped_column(String(80))
    area_id: Mapped[UUID | None] = mapped_column(Uuid())
    answer: Mapped[str] = mapped_column(_choice(CoverageAnswer), nullable=False)
    reason: Mapped[str | None] = mapped_column(_choice(CoverageReason))
    expected_installation: Mapped[str | None] = mapped_column(String(160))
    address_id: Mapped[UUID | None] = mapped_column(Uuid())
    #: The second check, kept beside the area's answer; empty when not asked.
    fibre_distance_m: Mapped[int | None] = mapped_column(sa.Integer())
    fibre_reachable: Mapped[bool | None] = mapped_column(sa.Boolean())
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class BuildingRequest(Base, TimestampMixin):
    __tablename__ = "building_requests"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_building_requests_tenant_id_id"),
        _area_key("fk_building_requests_area"),
        ForeignKeyConstraint(
            ["tenant_id", "check_id"],
            [f"{SCHEMA}.coverage_checks.tenant_id", f"{SCHEMA}.coverage_checks.id"],
            ondelete="RESTRICT",
            name="fk_building_requests_check",
        ),
        Index(
            "uq_building_requests_open",
            "tenant_id",
            "area_id",
            "address_id",
            unique=True,
            postgresql_where=sa.text("status IN ('asked', 'approved')"),
            sqlite_where=sa.text("status IN ('asked', 'approved')"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = _tenant_column()
    check_id: Mapped[UUID | None] = mapped_column(Uuid())
    area_id: Mapped[UUID | None] = mapped_column(Uuid())
    address_id: Mapped[UUID | None] = mapped_column(Uuid())
    asked_by: Mapped[str] = mapped_column(String(200), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(
        _choice(BuildingStatus), nullable=False, default=BuildingStatus.ASKED
    )


TENANT_TABLES = (
    "qualification_cases",
    "qualification_evidence",
    "qualification_decisions",
    "coverage_areas",
    "coverage_checks",
    "building_requests",
)
_TABLES: dict[str, sa.Table] = {
    model.__tablename__: cast(sa.Table, model.__table__)
    for model in (
        QualificationCase,
        QualificationEvidence,
        QualificationDecision,
        CoverageArea,
        CoverageCheck,
        BuildingRequest,
    )
}


def metadata_table(name: str) -> sa.Table:
    return _TABLES[name]


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    QualificationDecision,
    written_by=("dotmac_qualification.service:record_decision",),
    shown=False,
)

table_words.say(
    QualificationEvidence,
    written_by=("dotmac_qualification.service:record_evidence",),
    shown=False,
)

__all__ = [
    "SCHEMA",
    "BuildingRequest",
    "BuildingStatus",
    "CoverageAnswer",
    "CoverageArea",
    "CoverageCheck",
    "CoverageReason",
    "NetworkState",
    "TENANT_TABLES",
    "QualificationCase",
    "QualificationDecision",
    "QualificationEvidence",
    "metadata_table",
]


# what a merge and a retiring do with each column that may name a person
says(
    QualificationCase.subject_reference,
    ignored("history, kept in the name it was made in"),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        CoverageCheck,
        "address_id",
        reference(
            "Address",
            why="The address asked about, where one was chosen; no database key.",
        ),
    ),
    (
        BuildingRequest,
        "address_id",
        reference(
            "Address",
            why="The address asked about, where one was chosen; no database key.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
