"""The durable import ledger, on the tenant plane only (ADR-0025 § 3, § 6).

Ported from Sub's `import_runs` / `import_run_rows` with three deliberate
differences, each of which is a defect the dossier recorded in the source:

* every row is tenant-scoped — Sub's tables have no tenant column at all;
* no column here is a foreign key into a domain table — Sub's shared row table
  carries `payment_id` and `record_created`, welding one domain's money
  concerns into the ledger every other domain would share;
* the input and its bounded partitions are `dotmac-files` ids plus checksums,
  rather than payloads inline in `Text` columns; and
* the partition table carries immutable ranges, integrity evidence and worker
  checkpoints, never a copied source row.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("imports")

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


@audited(record=False, private=("worker_token",))
class ImportRun(Base, TimestampMixin):
    """One operator-initiated import of one document, dry run or apply."""

    __tablename__ = "import_runs"
    __table_args__ = (
        # The composite identity every tenant-scoped FK into this table needs.
        UniqueConstraint("tenant_id", "id", name="uq_import_runs_tenant_id_id"),
        # One validated run promotes into at most one apply run. This is what
        # makes "applied exactly once" a database fact rather than a race the
        # orchestrator has to win.
        UniqueConstraint(
            "tenant_id", "source_run_id", name="uq_import_runs_tenant_source_run"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "source_run_id"],
            [f"{SCHEMA}.import_runs.tenant_id", f"{SCHEMA}.import_runs.id"],
            ondelete="RESTRICT",
            name="fk_import_runs_source_run",
        ),
        Index("ix_import_runs_tenant_id", "tenant_id"),
        Index("ix_import_runs_tenant_status", "tenant_id", "status"),
        Index("ix_import_runs_tenant_kind", "tenant_id", "kind"),
        # The claim on a file: one open apply run per content, kind,
        # destination and sheet.
        Index(
            "uq_import_runs_file_claim",
            "tenant_id",
            "kind",
            "destination",
            "sheet",
            "source_checksum_sha256",
            unique=True,
            postgresql_where=sa.text("file_claimed"),
            sqlite_where=sa.text("file_claimed"),
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    # WHAT is being imported, in the importing domain's own words ("payments",
    # "employees"). An opaque label to this module: it selects nothing here, and
    # the module ships no registry of permitted values.
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    status: Mapped[str] = mapped_column(String(30), nullable=False)
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False)

    # The dry run this apply run was promoted from. NULL for a dry run.
    source_run_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)

    # The stored document, owned by `dotmac-files`. Deliberately NOT a foreign
    # key: an app composes the two modules or it does not, and a hard FK would
    # make the files lineage a hard dependency of this one (ADR-0024).
    source_file_id: Mapped[UUID] = mapped_column(
        Uuid(), nullable=False, info={"file_reference": True}
    )
    source_checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    source_layout: Mapped[str] = mapped_column(String(20), nullable=False)
    source_delimiter: Mapped[str] = mapped_column(String(4), nullable=False)
    source_encoding: Mapped[str] = mapped_column(String(40), nullable=False)
    column_mapping: Mapped[list[list[str]] | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )

    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    ok_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    failed_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    skipped_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # Fixed when the trial is created; the database refuses a change.
    mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="all_or_nothing"
    )
    destination: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    sheet: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    file_name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    formats: Mapped[dict[str, str] | None] = mapped_column(_JSON_VARIANT, nullable=True)
    file_claimed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # The worker doing an all-or-nothing apply.
    worker_token: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    # The background job working on the run; set by the application.
    work_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    error_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Headings of the file that no field takes; NULL until the file was read.
    unused_columns: Mapped[list[str] | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    # The file as uploaded, when the run reads a copy made from it.
    original_file_id: Mapped[UUID | None] = mapped_column(
        Uuid(), nullable=True, info={"file_reference": True}
    )
    sent_checksum_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    original_checksum_sha256: Mapped[str | None] = mapped_column(
        String(64), nullable=True
    )
    # Whether to remove our export's protective apostrophe; NULL: not asked.
    protective_apostrophe: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    error_field: Mapped[str | None] = mapped_column(String(63), nullable=True)
    # Said once for the whole file; fixed with the run.
    choices: Mapped[dict[str, str] | None] = mapped_column(_JSON_VARIANT, nullable=True)
    # The row of the file that holds the headings.
    #: As whom the person who sent the file asked ("staff"): only the same may
    #: open the run, and its records are looked up as that.
    audience: Mapped[str] = mapped_column(String(40), nullable=False)
    #: Its columns still wait to be matched; an upload left so is ended.
    awaiting_match: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=sa.false()
    )
    heading_row: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    # For a file joined from records and lines: the sheet and row each of its
    # rows stood in, in order. None: the file is read as it is.
    row_places: Mapped[list[list[object]] | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    # When the run's stored files were let go; the run and its rows stay.
    files_released_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )

    # When records of the run were last taken back.
    undone_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    undone_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    taken_back: Mapped[int | None] = mapped_column(Integer, nullable=True)
    left_in_place: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Pressed, and not yet carried out: cleared when it is.
    undo_asked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    undo_asked_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # why the person asked, as typed; and why the worker dropped an asking
    undo_reason: Mapped[str | None] = mapped_column(String(500), nullable=True)
    undo_said: Mapped[str | None] = mapped_column(String(500), nullable=True)

    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(63), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ImportRunRow(Base, TimestampMixin):
    """The outcome of one input line, and nothing about what it meant."""

    __tablename__ = "import_run_rows"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_import_run_rows_tenant_id_id"),
        # Re-processing a run cannot double-record a line.
        UniqueConstraint(
            "tenant_id",
            "run_id",
            "row_number",
            name="uq_import_run_rows_tenant_run_line",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [f"{SCHEMA}.import_runs.tenant_id", f"{SCHEMA}.import_runs.id"],
            ondelete="CASCADE",
            name="fk_import_run_rows_run",
        ),
        Index("ix_import_run_rows_tenant_run", "tenant_id", "run_id"),
        Index("ix_import_run_rows_tenant_status", "tenant_id", "status"),
        Index(
            "ix_import_run_rows_tenant_record",
            "tenant_id",
            "run_id",
            "record_key_sha256",
        ),
        Index(
            "ix_import_run_rows_tenant_identity",
            "tenant_id",
            "run_id",
            "identity_sha256",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    row_number: Mapped[int] = mapped_column(Integer, nullable=False)
    # Stable identity for repair/idempotency without copying the imported row
    # into a second retention surface outside dotmac-files.
    row_fingerprint_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(63), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    error_field: Mapped[str | None] = mapped_column(String(63), nullable=True)
    # The row a spreadsheet shows: the heading is 1 and empty rows count.
    source_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # For a joined file, the row's own sheet ('' for a CSV) and row there.
    source_part: Mapped[str | None] = mapped_column(String(120), nullable=True)
    source_part_row: Mapped[int | None] = mapped_column(Integer, nullable=True)
    # Which record the row belongs to, for kinds that group rows.
    record_key_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # What makes the record the same record, as its kind declares it.
    identity_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    # Whatever the domain's writer returned, recorded and never interpreted.
    result: Mapped[dict[str, object] | None] = mapped_column(
        _JSON_VARIANT, nullable=True
    )
    # What became of the row's record when the run was taken back.
    taken_back: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    # the versions the person was shown when pressing: {record id: version}
    seen: Mapped[dict[str, str] | None] = mapped_column(_JSON_VARIANT, nullable=True)
    left_why: Mapped[str | None] = mapped_column(String(500), nullable=True)


@audited(record=False, private=("lease_token",))
class ImportPartition(Base, TimestampMixin):
    """One immutable stored-file partition plus its bounded worker lease."""

    __tablename__ = "import_partitions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_import_partitions_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "run_id",
            "ordinal",
            name="uq_import_partitions_tenant_run_ordinal",
        ),
        UniqueConstraint(
            "tenant_id",
            "run_id",
            "partition_file_id",
            name="uq_import_partitions_tenant_run_file",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [f"{SCHEMA}.import_runs.tenant_id", f"{SCHEMA}.import_runs.id"],
            ondelete="CASCADE",
            name="fk_import_partitions_run",
        ),
        Index("ix_import_partitions_tenant_run", "tenant_id", "run_id"),
        Index(
            "ix_import_partitions_tenant_claim",
            "tenant_id",
            "run_id",
            "status",
            "ordinal",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)

    # Immutable plan. The file is owned by dotmac-files and deliberately has
    # no cross-module FK; these fields are the integrity and range evidence.
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False)
    start_row: Mapped[int] = mapped_column(Integer, nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    partition_file_id: Mapped[UUID] = mapped_column(
        Uuid(), nullable=False, info={"file_reference": True}
    )
    partition_checksum_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(Integer, nullable=False)
    # The spreadsheet row of each of the part's rows; NULL when not known.
    source_rows: Mapped[list[int] | None] = mapped_column(_JSON_VARIANT, nullable=True)

    # Mutable execution checkpoint. A claim token is opaque and replaced on
    # expiry; the token must still match when outcomes and completion settle.
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    processed_rows: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    lease_token: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    leased_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class ImportCancelRequest(Base, TimestampMixin):
    """A request to stop a run, kept apart from the run so that asking never
    waits for the worker's lock on it."""

    __tablename__ = "import_cancel_requests"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_import_cancel_requests_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "run_id", name="uq_import_cancel_requests_tenant_run"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "run_id"],
            [f"{SCHEMA}.import_runs.tenant_id", f"{SCHEMA}.import_runs.id"],
            ondelete="CASCADE",
            name="fk_import_cancel_requests_run",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    run_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    requested_by: Mapped[str] = mapped_column(String(120), nullable=False)


class ImportMatching(Base, TimestampMixin):
    """How a person matched one set of headings, remembered for the next file
    with the same headings. Holds headings and field names, never a value."""

    __tablename__ = "import_matchings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_import_matchings_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "kind",
            "headings_sha256",
            name="uq_import_matchings_tenant_kind_headings",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(60), nullable=False)
    headings_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    heading_row: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    column_mapping: Mapped[list[list[str]]] = mapped_column(
        _JSON_VARIANT, nullable=False
    )
    formats: Mapped[dict[str, str] | None] = mapped_column(_JSON_VARIANT, nullable=True)
    updated_by: Mapped[str] = mapped_column(String(120), nullable=False)


TENANT_TABLES: tuple[str, ...] = (
    "import_runs",
    "import_run_rows",
    "import_partitions",
    "import_cancel_requests",
    "import_matchings",
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ImportPartition,
        "partition_file_id",
        reference(
            "File",
            why="The stored file holding this part of the import.",
        ),
    ),
    (
        ImportPartition,
        "lease_token",
        reference(
            "Claim",
            why=(
                "The mark of the worker that holds this part now; no record of its "
                "own."
            ),
        ),
    ),
    (
        ImportRun,
        "source_file_id",
        reference(
            "File",
            why="The stored document that is imported.",
        ),
    ),
    (
        ImportRun,
        "worker_token",
        reference(
            "Claim",
            why=(
                "The mark of the worker doing an all-or-nothing apply; no record of"
                " its own."
            ),
        ),
    ),
    (
        ImportRun,
        "work_id",
        reference(
            "Background job",
            why="The background job working on the run, as the application set it.",
        ),
    ),
    (
        ImportRun,
        "original_file_id",
        reference(
            "Uploaded file",
            why="The file as uploaded, when the run reads a copy made from it.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "SCHEMA",
    "TENANT_TABLES",
    "ImportCancelRequest",
    "ImportMatching",
    "ImportPartition",
    "ImportRun",
    "ImportRunRow",
]


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    ImportRunRow,
    read=(table_words.entry_right("imports.kinds"),),
    written_by=(
        "dotmac_imports.records:record_outcome",
        "dotmac_imports.partitioning:_refuse_repeats",
    ),
    sees="a person their own runs; all of them with imports.runs.see_all",
)
table_words.say(
    ImportPartition,
    read=(table_words.entry_right("imports.kinds"),),
    written_by=(
        "dotmac_imports.partitioning:register_partition_plan",
        "dotmac_imports.partitioning:clone_partition_plan",
        "dotmac_imports.partitioning:claim_partition",
        "dotmac_imports.partitioning:_process_claimed_partition",
    ),
    sees="a person their own runs; all of them with imports.runs.see_all",
)
table_words.say(
    ImportCancelRequest,
    read=(table_words.entry_right("imports.kinds"),),
    written_by=("dotmac_imports.service:_ask_to_cancel",),
    sees="a person their own runs; all of them with imports.runs.see_all",
)
