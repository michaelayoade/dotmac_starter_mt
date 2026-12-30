"""The issued-document register: what was issued, and where its bytes are."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, Tenant, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.private_records import keeps_files
from sqlalchemy import (
    JSON,
    BigInteger,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
    select,
)
from sqlalchemy.orm import Mapped, mapped_column

SCHEMA = module_schema("docrender")
TENANT_TABLES = ("issued_documents",)


class IssuedDocument(Base):
    """One issued document. Add-only: never updated, never deleted."""

    __tablename__ = "issued_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_issued_documents_tenant_id"),
        UniqueConstraint(
            "tenant_id", "request_key", name="uq_issued_documents_request"
        ),
        Index("ix_issued_documents_record", "tenant_id", "record_type", "record_id"),
        # One correction of one document; many empty values are allowed.
        UniqueConstraint("tenant_id", "replaces", name="uq_issued_documents_replaces"),
        ForeignKeyConstraint(
            ["tenant_id", "replaces"],
            [f"{SCHEMA}.issued_documents.tenant_id", f"{SCHEMA}.issued_documents.id"],
            name="fk_issued_documents_replaces",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    request_key: Mapped[str] = mapped_column(String(200), nullable=False)
    record_type: Mapped[str] = mapped_column(String(128), nullable=False)
    record_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    template_code: Mapped[str] = mapped_column(String(128), nullable=False)
    template_version: Mapped[str] = mapped_column(String(64), nullable=False)
    #: Which version of the record it was made from, and the approval it was
    #: issued under. Empty: its owner did not say.
    source_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approval_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    #: Which published layout it was drawn with (or "built-in"), and what drew
    #: it. Empty: issued before this was kept.
    layout_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    renderer: Mapped[str | None] = mapped_column(String(64), nullable=True)
    fingerprint: Mapped[str] = mapped_column(String(71), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    pages: Mapped[int] = mapped_column(Integer, nullable=False)
    file_id: Mapped[UUID] = mapped_column(
        Uuid(), nullable=False, info={"file_reference": True}
    )
    omitted_assets: Mapped[list[Any]] = mapped_column(JSON, nullable=False)
    replaces: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    issued_by: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )


# an issued paper is held, not linked: this says which record it is about
keeps_files(
    "docrender",
    lambda tenant_id: select(
        IssuedDocument.file_id, IssuedDocument.record_type, IssuedDocument.record_id
    ).where(IssuedDocument.tenant_id == tenant_id),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        IssuedDocument,
        "record_id",
        reference(
            "Record",
            why="The record the document was issued for, of the kind the row names.",
        ),
    ),
    (
        IssuedDocument,
        "file_id",
        reference(
            "File",
            why="The stored file of the issued document.",
        ),
    ),
    (
        IssuedDocument,
        "issued_by",
        reference(
            "Issued by",
            why=(
                "Who issued the document; the hold on its file is placed in their "
                "name."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = ["SCHEMA", "TENANT_TABLES", "IssuedDocument"]
