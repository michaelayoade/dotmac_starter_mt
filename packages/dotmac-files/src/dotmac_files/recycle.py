"""Files in the shared recycle bin: what goes, what keeps one, and removal.

The record type is declared here and contributed by `dotmac_files.bin`, the part
of this module composed where the recycle bin is. A file a record uses, a hold
keeps or a declared column remembers is never deleted. Removing a file from the bin
queues its bytes for the purge job in the same transaction.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.recycle_bin import (
    ChildTable,
    DeletePreview,
    ExportRows,
    PersonQuery,
    RecordHit,
    RecordTypeSpec,
    RemovalBlocked,
    mark_deleted,
    marked_rows,
    restore_marked,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_files.contracts import FileState
from dotmac_files.holds import list_holds
from dotmac_files.models import TenantRemovedObject, TenantStoredFile
from dotmac_files.references import referencing_tables
from dotmac_files.service import _audit_retained, _object_ref, active_link

FILE_RECORD_TYPE: Final = "files.file"


def kept_because(db: Session, *, tenant_id: UUID, file_id: UUID) -> str | None:
    """Why this file may not be deleted, naming what keeps it; None if it may."""
    scope = TenantScope(tenant_id)
    link = active_link(db, scope=scope, file_id=file_id)
    if link is not None:
        return f"In use by {link.record_type} {link.record_id}."
    reasons = [
        hold.reason
        for hold in list_holds(db, scope=scope, file_id=file_id)
        if hold.released_at is None
    ]
    if reasons:
        return f"On hold: {'; '.join(reasons)}."
    tables = referencing_tables(db, tenant_id=tenant_id, file_id=file_id)
    if tables:
        return f"Referenced by {', '.join(tables)}."
    return None


class FileHandler:
    """`RecordHandler` for one stored file. Runs inside the bin's transaction."""

    def find(
        self, db: Session, scope: TenantScope, query: PersonQuery
    ) -> Sequence[RecordHit]:
        if query.person_id is None:
            return ()
        rows = db.scalars(
            select(TenantStoredFile)
            .where(
                TenantStoredFile.tenant_id == scope.tenant_id,
                TenantStoredFile.uploaded_by == query.person_id,
            )
            .order_by(TenantStoredFile.created_at, TenantStoredFile.id)
        )
        return tuple(
            RecordHit(row.id, row.original_filename, query.person_id, "uploaded_by")
            for row in rows
        )

    def preview(
        self, db: Session, scope: TenantScope, record_id: UUID
    ) -> DeletePreview:
        row = db.scalar(
            select(TenantStoredFile).where(
                TenantStoredFile.tenant_id == scope.tenant_id,
                TenantStoredFile.id == record_id,
            )
        )
        if row is None:
            return DeletePreview(refused="That file does not exist.")
        if row.state not in (
            FileState.AVAILABLE,
            FileState.MISSING,
            FileState.DAMAGED,
        ):
            return DeletePreview(refused="This file is already being deleted.")
        return DeletePreview(
            refused=kept_because(db, tenant_id=scope.tenant_id, file_id=record_id)
        )

    def export(self, db: Session, scope: TenantScope, record_id: UUID) -> ExportRows:
        rows = db.scalars(
            select(TenantStoredFile).where(
                TenantStoredFile.tenant_id == scope.tenant_id,
                TenantStoredFile.id == record_id,
            )
        )
        return {
            "files": [
                {
                    "id": str(row.id),
                    "name": row.original_filename,
                    "type": row.detected_media_type,
                    "size": row.size_bytes,
                    "uploaded_at": row.created_at,
                }
                for row in rows
            ]
        }

    def delete(
        self,
        db: Session,
        scope: TenantScope,
        record_id: UUID,
        entry_id: UUID,
        now: datetime,
    ) -> None:
        mark_deleted(
            db,
            scope,
            TenantStoredFile,
            TenantStoredFile.id == record_id,
            entry_id=entry_id,
            now=now,
        )

    def restore(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        restore_marked(db, scope, entry_id, TenantStoredFile)

    def remove(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        for row in db.scalars(marked_rows(scope, TenantStoredFile, entry_id)).all():
            kept = kept_because(db, tenant_id=scope.tenant_id, file_id=row.id)
            if kept is not None:
                raise RemovalBlocked(kept)
            if row.taken_over_at is not None:
                # The application's own object is never deleted.
                _audit_retained(db, target=_object_ref(row, scope=scope))
            else:
                db.add(
                    TenantRemovedObject(
                        tenant_id=scope.tenant_id,
                        file_id=row.id,
                        provider_code=row.provider_code,
                        storage_key=row.storage_key,
                        use_code=row.use_code,
                    )
                )
        db.flush()

    def parts(self, db: Session, scope: TenantScope, record_id: UUID) -> Iterable[UUID]:
        return ()


FILE: Final = FileHandler()


def file_record_type() -> RecordTypeSpec:
    models = "dotmac_files.models"
    return RecordTypeSpec(
        FILE_RECORD_TYPE,
        "File",
        "dotmac_files.recycle:FILE",
        (f"{models}:TenantStoredFile",),
        children=(
            ChildTable(f"{models}:TenantFileLink", "file_id"),
            ChildTable(f"{models}:TenantFileHold", "file_id"),
        ),
    )


__all__ = [
    "FILE_RECORD_TYPE",
    "FILE",
    "FileHandler",
    "file_record_type",
    "kept_because",
]
