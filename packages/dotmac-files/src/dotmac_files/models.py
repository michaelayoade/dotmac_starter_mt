"""Stored-byte metadata on explicit tenant and platform planes (ADR-0023)."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_kernel import doctype, table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.recycle_bin import BinMarked
from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    UniqueConstraint,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("files")


class _StoredFileColumns:
    """Plane-independent physical metadata, declared once for both tables.

    The tables exist: they are described, never drafted."""

    provider_code: Mapped[str] = mapped_column(String(32), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    original_filename: Mapped[str] = doctype.text("File name", 255)
    # Who uploaded it; NULL for files stored before fi_0004. No foreign key:
    # a tenant file names a party, a platform file a platform actor.
    uploaded_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    declared_media_type: Mapped[str] = mapped_column(String(200), nullable=False)
    detected_media_type: Mapped[str] = doctype.text("Type", 200)
    checksum_sha256: Mapped[str] = mapped_column(String(71), nullable=False)
    state: Mapped[str] = mapped_column(String(32), nullable=False)
    missing_observed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    deletion_requested_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    purged_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # The declared file use (``module.purpose``); NULL when none was named.
    use_code: Mapped[str | None] = mapped_column(String(128), nullable=True)
    # Set when files recorded an object the application already stored.
    taken_over_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


@doctype.described()
class TenantStoredFile(Base, _StoredFileColumns, BinMarked, TimestampMixin):
    """Physical identity and observations for one tenant-owned object."""

    __tablename__ = "stored_files"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_stored_files_tenant_id_id"),
        UniqueConstraint(
            "tenant_id",
            "provider_code",
            "storage_key",
            name="uq_stored_files_tenant_provider_key",
        ),
        Index("ix_stored_files_tenant_id", "tenant_id"),
        Index("ix_stored_files_tenant_state", "tenant_id", "state"),
        Index("ix_stored_files_tenant_created", "tenant_id", "created_at"),
        Index("ix_stored_files_tenant_use", "tenant_id", "use_code"),
        Index("ix_stored_files_tenant_tried", "tenant_id", "tried_at"),
        CheckConstraint(
            "(lost_at IS NULL) = (lost_by IS NULL) "
            "AND (lost_at IS NULL) = (lost_reason IS NULL)",
            name="ck_stored_files_lost_together",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    # Is it still in the storage (E76). Organisation files only.
    #: The last time the storage said something about this file.
    checked_at: Mapped[datetime | None] = doctype.moment("Checked")
    #: The last attempt, answered or not: the order of the daily round.
    tried_at: Mapped[datetime | None] = doctype.moment("Last tried")
    lost_at: Mapped[datetime | None] = doctype.moment("Said lost")
    lost_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    lost_reason: Mapped[str | None] = doctype.text("Why it is lost", 500)


@doctype.described(tenant_rows=False)
class PlatformStoredFile(Base, _StoredFileColumns, TimestampMixin):
    """Physical identity for a control-plane object; tenant-free by design."""

    __tablename__ = "platform_stored_files"
    __table_args__ = (
        UniqueConstraint(
            "provider_code",
            "storage_key",
            name="uq_platform_stored_files_provider_key",
        ),
        Index("ix_platform_stored_files_state", "state"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class _FileLinkColumns:
    """Which record uses which file; released links are kept as history."""

    file_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    record_type: Mapped[str] = doctype.text("Record type", 128)
    record_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    linked_at: Mapped[datetime] = doctype.moment("Attached")
    released_at: Mapped[datetime | None] = doctype.moment("Let go")
    # This record's own name for the file and who attached it; NULL means the
    # file's own.
    name: Mapped[str | None] = doctype.text("Name on the record", 255)
    linked_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    # A replaced file stays linked, so it is kept, and is no longer current.
    superseded_at: Mapped[datetime | None] = doctype.moment("Replaced")
    replaces_link_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)


_ACTIVE = text("released_at IS NULL")
#: One current link per file and record; earlier versions are not counted.
_CURRENT = text("released_at IS NULL AND superseded_at IS NULL")


@doctype.described()
class TenantFileLink(Base, _FileLinkColumns, TimestampMixin):
    """A tenant record's use of one tenant file."""

    __tablename__ = "file_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            [f"{SCHEMA}.stored_files.tenant_id", f"{SCHEMA}.stored_files.id"],
            name="fk_file_links_file",
        ),
        Index(
            "uq_file_links_current_record",
            "tenant_id",
            "file_id",
            "record_type",
            "record_id",
            unique=True,
            postgresql_where=_CURRENT,
            sqlite_where=_CURRENT,
        ),
        Index(
            "ix_file_links_held",
            "tenant_id",
            "file_id",
            postgresql_where=_ACTIVE,
            sqlite_where=_ACTIVE,
        ),
        Index("ix_file_links_record", "tenant_id", "record_type", "record_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    #: The audiences besides staff that may also see this file through the
    #: record, space separated. Empty: staff only.
    marked_for: Mapped[str | None] = doctype.text("Also shown to", 64)


@doctype.described(tenant_rows=False)
class PlatformFileLink(Base, _FileLinkColumns, TimestampMixin):
    """A control-plane record's use of one platform file."""

    __tablename__ = "platform_file_links"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id"],
            [f"{SCHEMA}.platform_stored_files.id"],
            name="fk_platform_file_links_file",
        ),
        Index(
            "uq_platform_file_links_current_record",
            "file_id",
            "record_type",
            "record_id",
            unique=True,
            postgresql_where=_CURRENT,
            sqlite_where=_CURRENT,
        ),
        Index(
            "ix_platform_file_links_held",
            "file_id",
            postgresql_where=_ACTIVE,
            sqlite_where=_ACTIVE,
        ),
        Index("ix_platform_file_links_record", "record_type", "record_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class _FileHoldColumns:
    """Why a file is kept; released holds remain as history."""

    file_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    reason: Mapped[str] = doctype.text("Reason", 500)
    placed_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    placed_at: Mapped[datetime] = doctype.moment("Held from")
    released_by: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    released_at: Mapped[datetime | None] = doctype.moment("Held until")


@doctype.described()
class TenantFileHold(Base, _FileHoldColumns, TimestampMixin):
    """A hold on one tenant file."""

    __tablename__ = "file_holds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "file_id"],
            [f"{SCHEMA}.stored_files.tenant_id", f"{SCHEMA}.stored_files.id"],
            name="fk_file_holds_file",
        ),
        Index("ix_file_holds_file", "tenant_id", "file_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )


@doctype.described(tenant_rows=False)
class PlatformFileHold(Base, _FileHoldColumns, TimestampMixin):
    """A hold on one platform file."""

    __tablename__ = "platform_file_holds"
    __table_args__ = (
        ForeignKeyConstraint(
            ["file_id"],
            [f"{SCHEMA}.platform_stored_files.id"],
            name="fk_platform_file_holds_file",
        ),
        Index("ix_platform_file_holds_file", "file_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class TenantRemovedObject(Base, TimestampMixin):
    """The bytes of a file removed from the recycle bin, waiting to be deleted.

    A system queue, not a kind: written in the transaction that removes the
    record, so a removal that fails leaves the bytes and one that succeeds never
    forgets them."""

    __tablename__ = "removed_objects"
    __table_args__ = (
        Index("ix_removed_objects_tenant_id", "tenant_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    file_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    provider_code: Mapped[str] = mapped_column(String(32), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    # The switch that lets these bytes go is the use's.
    use_code: Mapped[str | None] = mapped_column(String(128), nullable=True)


class TenantFilePlace(Base):
    """Which connection holds the bytes at one key of a connected bucket: they
    are read and deleted there, whatever bucket is chosen now."""

    __tablename__ = "file_places"
    __table_args__ = (
        UniqueConstraint("tenant_id", "storage_key", name="uq_file_places_key"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    storage_key: Mapped[str] = mapped_column(String(500), nullable=False)
    connection_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)


class TenantStorageCheck(Base, TimestampMixin):
    """What the check of one storage found, for the health page, which may not
    read a storage itself. Not a kind: the daily check writes it."""

    __tablename__ = "storage_checks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "provider_code", name="uq_storage_checks_code"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    provider_code: Mapped[str] = mapped_column(String(32), nullable=False)
    #: "", "unanswered" or "none_there".
    trouble: Mapped[str] = mapped_column(String(16), nullable=False, default="")
    trouble_since: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: A person said the storage is right; ends when a known file is found good.
    confirmed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


TENANT_TABLES: tuple[str, ...] = (
    "stored_files",
    "file_links",
    "file_holds",
    "removed_objects",
    "file_places",
    "storage_checks",
)
PLATFORM_TABLES: tuple[str, ...] = (
    "platform_stored_files",
    "platform_file_links",
    "platform_file_holds",
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        TenantFileHold,
        "placed_by",
        reference(
            "Placed by",
            why="Who placed the hold, or the id the placing module gave.",
        ),
    ),
    (
        TenantFileHold,
        "released_by",
        reference(
            "Released by",
            why="Who released the hold, or the id the releasing module gave.",
        ),
    ),
    (
        TenantFileLink,
        "record_id",
        reference(
            "Record",
            why="The record the file is attached to, of the kind the row names.",
        ),
    ),
    (
        TenantFileLink,
        "replaces_link_id",
        reference(
            "Replaces",
            why="The earlier attachment this one took the place of.",
        ),
    ),
    (
        TenantRemovedObject,
        "file_id",
        reference(
            "File",
            why="The file whose record is gone and whose bytes wait to be deleted.",
        ),
    ),
    (
        TenantStoredFile,
        "lost_by",
        reference(
            "Marked lost by",
            why="Who marked the file as lost; emptied when it is found again.",
        ),
    ),
    (
        TenantStoredFile,
        "bin_entry_id",
        reference(
            "Recycle bin entry",
            why="The delete in the recycle bin this file waits under.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "PLATFORM_TABLES",
    "SCHEMA",
    "TENANT_TABLES",
    "PlatformFileHold",
    "PlatformFileLink",
    "PlatformStoredFile",
    "TenantFileHold",
    "TenantFileLink",
    "TenantRemovedObject",
    "TenantStorageCheck",
    "TenantStoredFile",
]


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    TenantFileLink,
    read=(
        "files.files.read",
        table_words.OF_THE_RECORD,
    ),
    written_by=(
        "dotmac_files.links:attach_file",
        "dotmac_files.links:replace_file",
        "dotmac_files.links:release_file_link",
        "dotmac_files.access:mark_file_for",
    ),
    sees="a person the files of records they may see",
)
# the recycle bin's list shows only that an item is held; the reason is told to
# whoever tries to remove it for good
table_words.say(
    TenantFileHold,
    read=("records.bin.read", "records.bin.remove_now"),
    written_by=("dotmac_files.holds:place_hold", "dotmac_files.holds:release_hold"),
    sees="that it is held, whoever reads the bin; why, whoever may remove it",
)
# one row for each storage a check has read, overwritten by the next: no row
# per check, so there is nothing old to remove
table_words.say(
    TenantStorageCheck,
    read=("staff_workspace.health",),
    written_by=(
        "dotmac_files.kept:Round.finish",
        "dotmac_files.kept:storage_is_right",
        "dotmac_files.kept:_pass_empty",
    ),
    sees=table_words.STAFF,
    goes="with the organisation; one row for each storage, overwritten, until then",
)
