"""Tenant-only declared-record persistence in ``mod_records``."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.namespaces import module_schema
from dotmac_kernel.party_held import ignored, moves, says
from sqlalchemy import (
    JSON,
    BigInteger,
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
)
from sqlalchemy.orm import Mapped, MappedColumn, mapped_column

SCHEMA = module_schema("records")


def _tenant_id() -> MappedColumn[uuid.UUID]:
    return mapped_column(
        ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


class RetentionScheduleVersion(Base):
    __tablename__ = "retention_schedule_versions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_retention_schedule_versions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "schedule_code",
            "version",
            name="uq_retention_schedule_versions_code_version",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    schedule_code: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer(), nullable=False)
    trigger_event_type: Mapped[str] = mapped_column(String(160), nullable=False)
    duration_days: Mapped[int | None] = mapped_column(Integer())
    permanent: Mapped[bool] = mapped_column(Boolean(), nullable=False)
    cutoff_rule: Mapped[str] = mapped_column(String(40), nullable=False)
    final_action: Mapped[str] = mapped_column(String(40), nullable=False)
    disposition_approval_policy: Mapped[str] = mapped_column(
        String(160), nullable=False
    )
    review_cadence_days: Mapped[int] = mapped_column(Integer(), nullable=False)
    authority: Mapped[str] = mapped_column(Text(), nullable=False)
    accountable_owner: Mapped[str] = mapped_column(String(160), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class RecordSeriesVersion(Base):
    __tablename__ = "record_series_versions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_record_series_versions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "series_code",
            "version",
            name="uq_record_series_versions_code_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "default_schedule_code", "default_schedule_version"],
            [
                f"{SCHEMA}.retention_schedule_versions.tenant_id",
                f"{SCHEMA}.retention_schedule_versions.schedule_code",
                f"{SCHEMA}.retention_schedule_versions.version",
            ],
            ondelete="RESTRICT",
            name="fk_record_series_versions_default_schedule",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_series_code", "parent_series_version"],
            [
                f"{SCHEMA}.record_series_versions.tenant_id",
                f"{SCHEMA}.record_series_versions.series_code",
                f"{SCHEMA}.record_series_versions.version",
            ],
            ondelete="RESTRICT",
            name="fk_record_series_versions_parent",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    series_code: Mapped[str] = mapped_column(String(120), nullable=False)
    version: Mapped[int] = mapped_column(Integer(), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    parent_series_code: Mapped[str | None] = mapped_column(String(120))
    parent_series_version: Mapped[int | None] = mapped_column(Integer())
    responsible_owner: Mapped[str] = mapped_column(String(160), nullable=False)
    custodian: Mapped[str] = mapped_column(String(160), nullable=False)
    jurisdiction: Mapped[str] = mapped_column(String(80), nullable=False)
    regulatory_basis: Mapped[str] = mapped_column(Text(), nullable=False)
    default_schedule_code: Mapped[str] = mapped_column(String(120), nullable=False)
    default_schedule_version: Mapped[int] = mapped_column(Integer(), nullable=False)
    vital_record: Mapped[bool] = mapped_column(Boolean(), nullable=False)
    confidentiality: Mapped[str] = mapped_column(String(80), nullable=False)
    transfer_destination: Mapped[str] = mapped_column(String(255), nullable=False)
    required_fields: Mapped[list[str]] = mapped_column(JSON(), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class Record(Base):
    __tablename__ = "records"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_records_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_type",
            "source_id",
            "source_version",
            name="uq_records_exact_source_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "series_code", "series_version"],
            [
                f"{SCHEMA}.record_series_versions.tenant_id",
                f"{SCHEMA}.record_series_versions.series_code",
                f"{SCHEMA}.record_series_versions.version",
            ],
            ondelete="RESTRICT",
            name="fk_records_series_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "schedule_code", "schedule_version"],
            [
                f"{SCHEMA}.retention_schedule_versions.tenant_id",
                f"{SCHEMA}.retention_schedule_versions.schedule_code",
                f"{SCHEMA}.retention_schedule_versions.version",
            ],
            ondelete="RESTRICT",
            name="fk_records_schedule_version",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "supersedes_record_id"],
            [f"{SCHEMA}.records.tenant_id", f"{SCHEMA}.records.id"],
            ondelete="RESTRICT",
            name="fk_records_supersedes",
        ),
        Index("ix_records_tenant_state", "tenant_id", "state"),
        Index("ix_records_retention_due", "tenant_id", "retention_due_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    source_owner: Mapped[str] = mapped_column(String(160), nullable=False)
    source_type: Mapped[str] = mapped_column(String(160), nullable=False)
    source_id: Mapped[str] = mapped_column(String(500), nullable=False)
    source_version: Mapped[str] = mapped_column(String(255), nullable=False)
    source_authority: Mapped[str] = mapped_column(String(255), nullable=False)
    source_provenance: Mapped[dict[str, object]] = mapped_column(JSON(), nullable=False)
    file_id: Mapped[uuid.UUID | None] = mapped_column(info={"file_reference": True})
    checksum_sha256: Mapped[str | None] = mapped_column(String(71))
    media_type: Mapped[str | None] = mapped_column(String(200))
    byte_length: Mapped[int | None] = mapped_column(BigInteger())
    series_code: Mapped[str] = mapped_column(String(120), nullable=False)
    series_version: Mapped[int] = mapped_column(Integer(), nullable=False)
    schedule_code: Mapped[str] = mapped_column(String(120), nullable=False)
    schedule_version: Mapped[int] = mapped_column(Integer(), nullable=False)
    record_metadata: Mapped[dict[str, object]] = mapped_column(
        "metadata", JSON(), nullable=False
    )
    sensitivity: Mapped[str] = mapped_column(String(80), nullable=False)
    access_restrictions: Mapped[list[str]] = mapped_column(JSON(), nullable=False)
    declaration_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    declared_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    declared_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    supersedes_record_id: Mapped[uuid.UUID | None] = mapped_column()
    state: Mapped[str] = mapped_column(String(40), nullable=False)
    retention_triggered_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    retention_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    final_evidence_ref: Mapped[str | None] = mapped_column(String(500))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class RecordTriggerObservation(Base):
    __tablename__ = "record_trigger_observations"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_record_trigger_observations_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id",
            "source_owner",
            "source_event_id",
            name="uq_record_trigger_observations_source_event",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "record_id"],
            [f"{SCHEMA}.records.tenant_id", f"{SCHEMA}.records.id"],
            ondelete="RESTRICT",
            name="fk_record_trigger_observations_record",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_owner: Mapped[str] = mapped_column(String(160), nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(500), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(160), nullable=False)
    source_version: Mapped[str] = mapped_column(String(160), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    observed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    provenance: Mapped[dict[str, object]] = mapped_column(JSON(), nullable=False)


class LegalHoldCase(Base):
    __tablename__ = "legal_hold_cases"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_legal_hold_cases_tenant_id_id"),
        UniqueConstraint("tenant_id", "case_code", name="uq_legal_hold_cases_code"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    case_code: Mapped[str] = mapped_column(String(120), nullable=False)
    authority: Mapped[str] = mapped_column(Text(), nullable=False)
    reason: Mapped[str] = mapped_column(Text(), nullable=False)
    responsible_officer: Mapped[uuid.UUID] = mapped_column(nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    ongoing_capture_rule: Mapped[dict[str, object] | None] = mapped_column(JSON())
    opened_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    review_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_by: Mapped[uuid.UUID | None] = mapped_column()
    release_reason: Mapped[str | None] = mapped_column(Text())


class LegalHoldTarget(Base):
    __tablename__ = "legal_hold_targets"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_legal_hold_targets_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "case_id"],
            [f"{SCHEMA}.legal_hold_cases.tenant_id", f"{SCHEMA}.legal_hold_cases.id"],
            ondelete="RESTRICT",
            name="fk_legal_hold_targets_case",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "record_id"],
            [f"{SCHEMA}.records.tenant_id", f"{SCHEMA}.records.id"],
            ondelete="RESTRICT",
            name="fk_legal_hold_targets_record",
        ),
        Index("ix_legal_hold_targets_record", "tenant_id", "record_id", "released_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    case_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    target_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    record_id: Mapped[uuid.UUID | None] = mapped_column()
    series_code: Mapped[str | None] = mapped_column(String(120))
    series_version: Mapped[int | None] = mapped_column(Integer())
    cohort_fingerprint: Mapped[str | None] = mapped_column(String(64))
    # None is SQL NULL: the table's check refuses a JSON ``null`` here.
    cohort_snapshot: Mapped[dict[str, object] | None] = mapped_column(
        JSON(none_as_null=True)
    )
    placed_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    placed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_by: Mapped[uuid.UUID | None] = mapped_column()
    release_reason: Mapped[str | None] = mapped_column(Text())


class DispositionBatch(Base):
    __tablename__ = "disposition_batches"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_disposition_batches_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "content_digest", name="uq_disposition_batches_digest"
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    content_digest: Mapped[str] = mapped_column(String(71), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    created_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    approval_request_id: Mapped[uuid.UUID | None] = mapped_column()
    approval_digest: Mapped[str | None] = mapped_column(String(71))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column()


class DispositionItem(Base):
    __tablename__ = "disposition_items"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_disposition_items_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "batch_id",
            "record_id",
            name="uq_disposition_items_batch_record",
        ),
        UniqueConstraint(
            "tenant_id", "authorization_id", name="uq_disposition_items_authorization"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "batch_id"],
            [
                f"{SCHEMA}.disposition_batches.tenant_id",
                f"{SCHEMA}.disposition_batches.id",
            ],
            ondelete="RESTRICT",
            name="fk_disposition_items_batch",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "record_id"],
            [f"{SCHEMA}.records.tenant_id", f"{SCHEMA}.records.id"],
            ondelete="RESTRICT",
            name="fk_disposition_items_record",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    batch_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    record_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    eligibility_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    eligibility_snapshot: Mapped[dict[str, object]] = mapped_column(
        JSON(), nullable=False
    )
    final_action: Mapped[str] = mapped_column(String(40), nullable=False)
    status: Mapped[str] = mapped_column(String(40), nullable=False)
    outcome: Mapped[str | None] = mapped_column(String(40))
    authorization_id: Mapped[uuid.UUID | None] = mapped_column()
    authorized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    physical_state: Mapped[str | None] = mapped_column(String(80))
    provider_evidence_ref: Mapped[str | None] = mapped_column(String(500))


class CustodyTransfer(Base):
    __tablename__ = "custody_transfers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_custody_transfers_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "record_id"],
            [f"{SCHEMA}.records.tenant_id", f"{SCHEMA}.records.id"],
            ondelete="RESTRICT",
            name="fk_custody_transfers_record",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    from_custodian: Mapped[str] = mapped_column(String(255), nullable=False)
    to_custodian: Mapped[str] = mapped_column(String(255), nullable=False)
    manifest_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    manifest_file_id: Mapped[uuid.UUID | None] = mapped_column(
        info={"file_reference": True}
    )
    manifest_checksum_sha256: Mapped[str | None] = mapped_column(String(71))
    transferred_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    transferred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_evidence: Mapped[dict[str, object] | None] = mapped_column(JSON())


class PreservationCheck(Base):
    __tablename__ = "preservation_checks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_preservation_checks_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "record_id",
            "source_owner",
            "source_observation_id",
            name="uq_preservation_checks_observation",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "record_id"],
            [f"{SCHEMA}.records.tenant_id", f"{SCHEMA}.records.id"],
            ondelete="RESTRICT",
            name="fk_preservation_checks_record",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_owner: Mapped[str] = mapped_column(String(160), nullable=False)
    source_observation_id: Mapped[str] = mapped_column(String(500), nullable=False)
    expected_checksum_sha256: Mapped[str] = mapped_column(String(71), nullable=False)
    observed_checksum_sha256: Mapped[str | None] = mapped_column(String(71))
    physical_state: Mapped[str] = mapped_column(String(80), nullable=False)
    storage_location_observation: Mapped[str | None] = mapped_column(String(500))
    checked_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    evidence: Mapped[dict[str, object]] = mapped_column(JSON(), nullable=False)


class RecordEvent(Base):
    __tablename__ = "record_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_record_events_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "record_id"],
            [f"{SCHEMA}.records.tenant_id", f"{SCHEMA}.records.id"],
            ondelete="RESTRICT",
            name="fk_record_events_record",
        ),
        Index("ix_record_events_timeline", "tenant_id", "record_id", "occurred_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    event_type: Mapped[str] = mapped_column(String(160), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = mapped_column()
    payload: Mapped[dict[str, object]] = mapped_column(JSON(), nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class BinEntry(Base):
    """One delete waiting in the recycle bin. Ids and dates, never names."""

    __tablename__ = "bin_entries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bin_entries_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "record_type", "record_id", name="uq_bin_entries_record"
        ),
        Index("ix_bin_entries_due", "tenant_id", "remove_after"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_type: Mapped[str] = mapped_column(String(120), nullable=False)
    record_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    item_count: Mapped[int] = mapped_column(Integer(), nullable=False)
    deleted_by: Mapped[uuid.UUID] = mapped_column(nullable=False)
    deleted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    remove_after: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: Who asked for removal before the date; written by the database.
    remove_now_by: Mapped[uuid.UUID | None] = mapped_column(nullable=True)


class BinTypeSetting(Base):
    """A tenant's choice for one record type; no row means the declared default."""

    __tablename__ = "bin_type_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bin_type_settings_tenant_id_id"),
        UniqueConstraint("tenant_id", "record_type", name="uq_bin_type_settings_type"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_type: Mapped[str] = mapped_column(String(120), nullable=False)
    can_delete: Mapped[bool] = mapped_column(Boolean(), nullable=False)
    days: Mapped[int] = mapped_column(Integer(), nullable=False)


class BinSetting(Base):
    """A tenant's choices for the bin itself; no row means the defaults."""

    __tablename__ = "bin_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_bin_settings_tenant_id_id"),
        UniqueConstraint("tenant_id", name="uq_bin_settings_tenant"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    removal_limit: Mapped[int] = mapped_column(Integer(), nullable=False)


class RecordComment(Base):
    """What was said about one record; removed is marked, never deleted."""

    __tablename__ = "record_comments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_record_comments_tenant_id_id"),
        Index("ix_record_comments_record", "tenant_id", "record_type", "record_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_type: Mapped[str] = mapped_column(String(120), nullable=False)
    record_id: Mapped[uuid.UUID] = reference("Record", why="any kind of record")
    body: Mapped[str] = mapped_column(Text(), nullable=False)
    #: Audiences besides staff, space between; empty: staff only.
    shown_to: Mapped[str] = mapped_column(String(120), nullable=False)
    written_by: Mapped[uuid.UUID] = reference("Written by", why="history")
    written_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    removed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecordMention(Base):
    """A person was asked to look at a record. Waits until they open it."""

    __tablename__ = "record_mentions"
    __table_args__ = (
        Index("ix_record_mentions_person", "tenant_id", "person_id", "seen_at"),
        Index("ix_record_mentions_record", "tenant_id", "record_type", "record_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_type: Mapped[str] = mapped_column(String(120), nullable=False)
    record_id: Mapped[uuid.UUID] = reference("Record", why="any kind of record")
    person_id: Mapped[uuid.UUID] = reference("Mentioned", why="history")
    mentioned_by: Mapped[uuid.UUID] = reference("Mentioned by", why="history")
    mentioned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RecordCommentRevision(Base):
    __tablename__ = "record_comment_revisions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_record_comment_revisions_tenant_id_id"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "comment_id"],
            [f"{SCHEMA}.record_comments.tenant_id", f"{SCHEMA}.record_comments.id"],
            name="fk_record_comment_revisions_comment",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    comment_id: Mapped[uuid.UUID] = reference("Comment", why="history of a comment")
    body: Mapped[str] = mapped_column(Text(), nullable=False)
    replaced_by: Mapped[uuid.UUID] = reference("Replaced by", why="history")
    replaced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class PickList(Base):
    """A list an organisation makes itself."""

    __tablename__ = "pick_lists"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pick_lists_tenant_id_id"),
        UniqueConstraint("tenant_id", "name", name="uq_pick_lists_name"),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            [f"{SCHEMA}.pick_lists.tenant_id", f"{SCHEMA}.pick_lists.id"],
            name="fk_pick_lists_parent",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    #: The list this one depends on: each value belongs to one of its values.
    #: One level only.
    parent_id: Mapped[uuid.UUID | None] = mapped_column()
    #: The day it was retired: fields that use it keep it, no new one takes it.
    retired_on: Mapped[date | None] = mapped_column(Date)


class PickValue(Base):
    """One value of a list. Records hold its id: a new name shows everywhere,
    and a merged value shows its target while no record is rewritten."""

    __tablename__ = "pick_values"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_pick_values_tenant_id_id"),
        UniqueConstraint("tenant_id", "list_id", "name", name="uq_pick_values_name"),
        ForeignKeyConstraint(
            ["tenant_id", "list_id"],
            [f"{SCHEMA}.pick_lists.tenant_id", f"{SCHEMA}.pick_lists.id"],
            name="fk_pick_values_list",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_id"],
            [f"{SCHEMA}.pick_values.tenant_id", f"{SCHEMA}.pick_values.id"],
            name="fk_pick_values_parent",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    list_id: Mapped[uuid.UUID] = reference("List", why="a value of its list")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Former names, one a line: a file that names one still loads.
    former_names: Mapped[str] = mapped_column(Text(), nullable=False, default="")
    position: Mapped[int] = mapped_column(Integer(), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)
    #: The value shown for this one: its own id, or the value it is merged into.
    shown_id: Mapped[str] = mapped_column(String(36), nullable=False)
    #: The value of the parent list it belongs to.
    parent_id: Mapped[uuid.UUID | None] = mapped_column()


class RecordField(Base):
    """A field an organisation makes on one kind of record. Switched off,
    never removed: what was written stays."""

    __tablename__ = "record_fields"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_record_fields_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "record_type", "name", name="uq_record_fields_name"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "list_id"],
            [f"{SCHEMA}.pick_lists.tenant_id", f"{SCHEMA}.pick_lists.id"],
            name="fk_record_fields_list",
        ),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_type: Mapped[str] = mapped_column(String(120), nullable=False)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    label: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(10), nullable=False)
    list_id: Mapped[uuid.UUID | None] = mapped_column()
    required: Mapped[bool] = mapped_column(Boolean(), nullable=False)
    private: Mapped[bool] = mapped_column(Boolean(), nullable=False)
    section: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    position: Mapped[int] = mapped_column(Integer(), nullable=False)
    #: Audiences besides staff that are shown it, space between.
    audiences: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)


class CompanyNeed(Base):
    """A need an organisation adds to a kind of record. Switched off, never
    removed."""

    __tablename__ = "company_needs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_company_needs_tenant_id_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    record_type: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Field names, space between: at least one of them.
    names: Mapped[str] = mapped_column(String(300), nullable=False)
    at_step: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    when_field: Mapped[str] = mapped_column(String(60), nullable=False, default="")
    when_test: Mapped[str] = mapped_column(String(12), nullable=False, default="")
    when_value: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    least: Mapped[int] = mapped_column(Integer(), nullable=False, default=1)
    active: Mapped[bool] = mapped_column(Boolean(), nullable=False, default=True)


class RecordFieldValue(Base):
    """One record's value of one field; nothing written is no row."""

    __tablename__ = "record_field_values"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_record_field_values_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "field_id", "record_id", name="uq_record_field_values_one"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "field_id"],
            [f"{SCHEMA}.record_fields.tenant_id", f"{SCHEMA}.record_fields.id"],
            name="fk_record_field_values_field",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "value_id"],
            [f"{SCHEMA}.pick_values.tenant_id", f"{SCHEMA}.pick_values.id"],
            name="fk_record_field_values_value",
        ),
        CheckConstraint(
            "(CASE WHEN value_text IS NULL THEN 0 ELSE 1 END"
            " + CASE WHEN value_number IS NULL THEN 0 ELSE 1 END"
            " + CASE WHEN value_date IS NULL THEN 0 ELSE 1 END"
            " + CASE WHEN value_bool IS NULL THEN 0 ELSE 1 END"
            " + CASE WHEN value_id IS NULL THEN 0 ELSE 1 END) = 1",
            name="ck_record_field_values_one_kind",
        ),
        Index("ix_record_field_values_choice", "tenant_id", "field_id", "value_id"),
        Index("ix_record_field_values_record", "tenant_id", "record_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = _tenant_id()
    field_id: Mapped[uuid.UUID] = reference("Field", why="a value of its field")
    record_id: Mapped[uuid.UUID] = reference("Record", why="any kind of record")
    value_text: Mapped[str | None] = mapped_column(String(1000))
    value_number: Mapped[Decimal | None] = mapped_column(Numeric(20, 4))
    value_date: Mapped[date | None] = mapped_column(Date())
    value_bool: Mapped[bool | None] = mapped_column(Boolean())
    value_id: Mapped[uuid.UUID | None] = mapped_column()


ALL_MODELS = (
    RetentionScheduleVersion,
    RecordSeriesVersion,
    Record,
    RecordTriggerObservation,
    LegalHoldCase,
    LegalHoldTarget,
    DispositionBatch,
    DispositionItem,
    CustodyTransfer,
    PreservationCheck,
    RecordEvent,
    BinEntry,
    BinTypeSetting,
    BinSetting,
    RecordComment,
    RecordMention,
    RecordCommentRevision,
    PickList,
    PickValue,
    RecordField,
    CompanyNeed,
    RecordFieldValue,
)
TABLES = tuple(model.__tablename__ for model in ALL_MODELS)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    RecordFieldValue,
    read=(table_words.OF_THE_RECORD,),
    written_by=(
        "dotmac_records.own_fields:_save",
        "dotmac_records.own_fields:forget_fields",
    ),
    sees="staff; also an audience the field itself is shown to, on its own records",
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        BinEntry,
        "record_id",
        reference(
            "Record",
            why="The deleted record, of the kind the entry names.",
        ),
    ),
    (
        BinEntry,
        "deleted_by",
        reference(
            "Deleted by",
            why=(
                "Who deleted it, all noughts when no person did; shown in the "
                "recycle bin."
            ),
        ),
    ),
    (
        BinEntry,
        "remove_now_by",
        reference(
            "Removal asked by",
            why="Who asked for removal before the date.",
        ),
    ),
    (
        DispositionBatch,
        "created_by",
        reference(
            "Made by",
            why=(
                "Who made the batch; where a rule asks two people, they may not "
                "approve it."
            ),
        ),
    ),
    (
        DispositionBatch,
        "approval_request_id",
        reference(
            "Approval",
            why="The approval request the batch was decided under.",
        ),
    ),
    (
        DispositionBatch,
        "approved_by",
        reference(
            "Approved by",
            why="Who approved the batch.",
        ),
    ),
    (
        DispositionItem,
        "authorization_id",
        reference(
            "Permission to remove",
            why="The number made when removing this item was permitted.",
        ),
    ),
    (
        LegalHoldCase,
        "released_by",
        reference(
            "Released by",
            why="Who released the case.",
        ),
    ),
    (
        LegalHoldTarget,
        "placed_by",
        reference(
            "Placed by",
            why="Who placed the hold.",
        ),
    ),
    (
        LegalHoldTarget,
        "released_by",
        reference(
            "Released by",
            why="Who released the hold.",
        ),
    ),
    (
        RecordEvent,
        "actor_id",
        reference(
            "Done by",
            why="Who did it; empty when no person did.",
        ),
    ),
    (
        RecordSeriesVersion,
        "created_by",
        reference(
            "Made by",
            why="Who made this version.",
        ),
    ),
    (
        Record,
        "file_id",
        reference(
            "File",
            why="The stored file that holds the record's content, where it has one.",
        ),
    ),
    (
        Record,
        "declared_by",
        reference(
            "Declared by",
            why="Who declared the record, or the id a module declaring it passed.",
        ),
    ),
    (
        RetentionScheduleVersion,
        "created_by",
        reference(
            "Made by",
            why="Who made this version.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "ALL_MODELS",
    "TABLES",
    "BinEntry",
    "BinSetting",
    "BinTypeSetting",
    "CustodyTransfer",
    "DispositionBatch",
    "DispositionItem",
    "LegalHoldCase",
    "LegalHoldTarget",
    "PreservationCheck",
    "Record",
    "RecordComment",
    "RecordCommentRevision",
    "RecordMention",
    "RecordEvent",
    "RecordSeriesVersion",
    "RecordTriggerObservation",
    "RetentionScheduleVersion",
    "SCHEMA",
]


# who these name when two are put together or one is retired (party_held)
says(RecordMention.person_id, ignored("who was named then"))


# what a merge and a retiring do with each column that may name a person
says(RecordSeriesVersion.custodian, ignored("history, kept in the name it was made in"))
says(
    LegalHoldCase.responsible_officer,
    moves("legal hold they answer for", "status = 'open'", in_merge="status = 'open'"),
)

for _kept in (CustodyTransfer, PreservationCheck):
    table_words.say(_kept, written_by=(table_words.NOTHING,), shown=False)
