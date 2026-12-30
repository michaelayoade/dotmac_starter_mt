"""The module's tables."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference as unguarded
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("reporting")
Json = JSON().with_variant(JSONB(), "postgresql")


def tenant_id_column() -> Mapped[UUID]:
    return mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


def tenant_fk(name: str, column: str, target: str, *, ondelete: str = "RESTRICT"):
    return ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{SCHEMA}.{target}.tenant_id", f"{SCHEMA}.{target}.id"],
        ondelete=ondelete,
        name=name,
    )


class ExportRecord(Base, TimestampMixin):
    """One export somebody asked for. The bytes are a files row."""

    __tablename__ = "export_records"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_export_records_tenant_id_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    dataset_code: Mapped[str] = mapped_column(String(120), nullable=False)
    file_format: Mapped[str] = mapped_column(String(8), nullable=False)
    columns: Mapped[list[Any]] = mapped_column(Json, nullable=False)
    filters: Mapped[dict[str, Any]] = mapped_column(Json, nullable=False)
    requested_by: Mapped[UUID] = unguarded(
        "Requested by", why="a person, kept as it was"
    )
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    state: Mapped[str] = mapped_column(String(10), nullable=False)
    row_count: Mapped[int] = mapped_column(Integer, nullable=False)
    file_ref: Mapped[UUID | None] = mapped_column(
        Uuid(),
        nullable=True,
        info={
            "file_reference": True,
            **unguarded("File", why="a stored file of files").column.info,
        },
    )
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    #: The published layout and version fixed when it was asked for.
    layout_code: Mapped[str | None] = mapped_column(String(120), nullable=True)
    layout_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    #: Further data in the same file: data, fields, filters and layout of each.
    parts: Mapped[list[Any] | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"),
        nullable=True,
    )
    file_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: The "sees all" rights the file was made with.
    saw_all: Mapped[list[str] | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"),
        nullable=True,
    )
    #: Who asked for it: only staff can, so far.
    audience: Mapped[str] = mapped_column(
        String(20), nullable=False, default="staff", server_default="staff"
    )
    #: Why the export failed, or what to check in the file. Never a value.
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: Keys of the records chosen for this export; cleared when it expires.
    chosen_ids: Mapped[list[str] | None] = mapped_column(
        JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql"),
        nullable=True,
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class SavedView(Base, TimestampMixin):
    """A person's saved report over one dataset."""

    __tablename__ = "saved_views"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_saved_views_tenant_id_id"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    owner_id: Mapped[UUID] = unguarded("Owner", why="a person, kept as it was")
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    shared: Mapped[bool] = mapped_column(Boolean, nullable=False)
    shape: Mapped[dict[str, Any]] = mapped_column(Json, nullable=False)
    shared_roles: Mapped[list[str]] = mapped_column(
        Json, nullable=False, default=list, server_default="[]"
    )
    dashboard: Mapped[str | None] = mapped_column(String(80))


class ReadyReportChoice(Base, TimestampMixin):
    """An organisation's choice over a ready-made report: hidden, or its own
    version. No row: as the module declares it."""

    __tablename__ = "ready_report_choices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "code", name="uq_ready_report_choices_code"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    hidden: Mapped[bool] = mapped_column(Boolean, nullable=False)
    name: Mapped[str | None] = mapped_column(String(120))
    shape: Mapped[dict[str, Any] | None] = mapped_column(Json)
    dashboard: Mapped[str | None] = mapped_column(String(80))
    changed_by_id: Mapped[UUID] = unguarded("Changed by", why="a person")


class ViewSchedule(Base, TimestampMixin):
    """When people are told a saved report is due to be read."""

    __tablename__ = "view_schedules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_view_schedules_tenant_id_id"),
        UniqueConstraint("tenant_id", "view_id", name="uq_view_schedules_view"),
        ForeignKeyConstraint(
            ["tenant_id", "view_id"],
            [f"{SCHEMA}.saved_views.tenant_id", f"{SCHEMA}.saved_views.id"],
            ondelete="CASCADE",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    view_id: Mapped[UUID] = unguarded(
        "View",
        why="guarded by the database key to saved_views, which is no record kind",
    )
    cadence: Mapped[str] = mapped_column(String(10), nullable=False)
    #: Weekday 0 to 6 for weekly, day 1 to 28 for monthly, 0 for daily.
    day: Mapped[int] = mapped_column(Integer, nullable=False)
    people: Mapped[list[str]] = mapped_column(Json, nullable=False)
    roles: Mapped[list[str]] = mapped_column(Json, nullable=False)
    next_on: Mapped[date] = mapped_column(Date, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False)


class PeriodClose(Base, TimestampMixin):
    """The figures of one closed period. Never updated or deleted."""

    __tablename__ = "period_closes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_period_closes_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "report_ref",
            "period_start",
            "period_end",
            "number",
            name="uq_period_closes_period",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    report_ref: Mapped[str] = mapped_column(String(160), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    dataset_code: Mapped[str] = mapped_column(String(120), nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    shape: Mapped[dict[str, Any]] = mapped_column(Json, nullable=False)
    figures: Mapped[dict[str, Any]] = mapped_column(Json, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    closed_by: Mapped[UUID] = unguarded("Closed by", why="a person, kept as it was")
    closed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: 1 for the first copy of a period; a copy made again is the next.
    number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    #: A fingerprint of what was asked for: columns, filters, groups, totals.
    declared_as: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    zone: Mapped[str] = mapped_column(String(64), nullable=False, default="")


class PeriodCloseSignature(Base, TimestampMixin):
    """Who signed a copy off. Once, and never changed."""

    __tablename__ = "period_close_signatures"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_period_close_signatures_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "close_id", name="uq_period_close_signatures_close"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "close_id"],
            [f"{SCHEMA}.period_closes.tenant_id", f"{SCHEMA}.period_closes.id"],
            ondelete="CASCADE",
            name="fk_period_close_signatures_close",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    close_id: Mapped[UUID] = unguarded("Copy", why="guarded by the database key")
    signed_by: Mapped[UUID] = unguarded("Signed by", why="a person, kept as it was")
    signed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class FileLayout(Base, TimestampMixin):
    """A file layout and its draft. What a file is made with is a version."""

    __tablename__ = "file_layouts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_file_layouts_tenant_id_id"),
        UniqueConstraint("tenant_id", "code", name="uq_file_layouts_code"),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    code: Mapped[str] = mapped_column(String(120), nullable=False)
    #: The published name, one per organisation (``lower``); ``None`` before
    #: the first version. A draft's name is in ``draft``.
    name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    data: Mapped[str] = mapped_column(String(120), nullable=False)
    draft: Mapped[dict[str, Any]] = mapped_column(Json, nullable=False)
    previewed_sha: Mapped[str | None] = mapped_column(String(64), nullable=True)
    #: The day it was retired: no new file is made with it.
    retired_on: Mapped[date | None] = mapped_column(Date, nullable=True)


class FileLayoutVersion(Base, TimestampMixin):
    """One published version. Never updated or deleted."""

    __tablename__ = "file_layout_versions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "id", name="uq_file_layout_versions_tenant_id_id"
        ),
        UniqueConstraint(
            "tenant_id", "layout_id", "version", name="uq_file_layout_versions_number"
        ),
        tenant_fk(
            "fk_file_layout_versions_layout",
            "layout_id",
            "file_layouts",
            ondelete="NO ACTION",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    layout_id: Mapped[UUID] = unguarded(
        "Layout",
        why="guarded by the database key to file_layouts, which is no record kind",
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    spec: Mapped[dict[str, Any]] = mapped_column(Json, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    published_by: Mapped[UUID] = unguarded(
        "Published by", why="a person, kept as it was"
    )
    published_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: Put in by an import tool, not on the page.
    loaded: Mapped[bool] = mapped_column(Boolean, nullable=False)


class FileLayoutSeen(Base, TimestampMixin):
    """A person confirmed they saw a version."""

    __tablename__ = "file_layout_seen"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_file_layout_seen_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "layout_id",
            "version",
            "person_id",
            name="uq_file_layout_seen_once",
        ),
        tenant_fk(
            "fk_file_layout_seen_layout",
            "layout_id",
            "file_layouts",
            ondelete="NO ACTION",
        ),
        schema_table_args(SCHEMA),
    )
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = tenant_id_column()
    layout_id: Mapped[UUID] = unguarded(
        "Layout",
        why="guarded by the database key to file_layouts, which is no record kind",
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    person_id: Mapped[UUID] = unguarded("Person", why="a person, kept as it was")
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


TENANT_MODELS = (
    ExportRecord,
    SavedView,
    ReadyReportChoice,
    ViewSchedule,
    PeriodClose,
    PeriodCloseSignature,
    FileLayout,
    FileLayoutVersion,
    FileLayoutSeen,
)
TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)
__all__ = [
    "SCHEMA",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "ExportRecord",
    "FileLayout",
    "FileLayoutSeen",
    "FileLayoutVersion",
    "Json",
    "PeriodClose",
    "PeriodCloseSignature",
    "SavedView",
    "ViewSchedule",
    "tenant_fk",
    "tenant_id_column",
]


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    FileLayoutVersion,
    read=("reporting.reports.read", "reporting.layouts.manage"),
    written_by=("dotmac_reporting.layouts:publish",),
    sees="those the layout is offered to, and whoever manages layouts",
)
table_words.say(
    FileLayoutSeen,
    read=("reporting.reports.read",),
    written_by=("dotmac_reporting.layouts:confirm_seen",),
    sees="a person their own mark",
)
table_words.say(
    PeriodCloseSignature,
    read=("reporting.reports.read",),
    written_by=("dotmac_reporting.figures:sign_period",),
    sees="those who may read that kept copy",
)
table_words.say(
    ViewSchedule,
    written_by=(
        "dotmac_reporting.sending:schedule_view",
        "dotmac_reporting.sending:send_due",
    ),
    shown=False,
)


# what a merge and a retiring do with each column that may name a person
says(FileLayoutSeen.person_id, ignored("history, kept in the name it was made in"))

# who these name when two are put together or one is retired (party_held)
says(SavedView.owner_id, ignored("their own view of a report"))
