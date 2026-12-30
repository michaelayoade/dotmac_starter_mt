"""Files that another module remembers by their id alone, without a link.

A column that holds a file's id (or a text containing it) says so where it is
declared::

    mapped_column(Uuid(), info={"file_reference": True})

Every such column of the loaded models is asked before a removal that did not
come from the column's own module. No module is named here, and a module that
declares one needs no newer kernel for it.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.models import Base
from dotmac_kernel.recycle_bin import any_row_including_deleted
from sqlalchemy import String, Uuid, cast, func, inspect, literal, or_, select
from sqlalchemy.orm import Session

from dotmac_files.contracts import Scope
from dotmac_files.service import active_link, has_active_hold, request_deletion

FILE_REFERENCE: Final = "file_reference"


def is_referenced(db: Session, *, tenant_id: UUID | None, file_id: UUID) -> bool:
    """Whether a declared column holds this file. A tenant asks the tables that
    carry `tenant_id`; the platform (None) asks those that do not. Deleted rows
    count: a restored record must still find its file."""
    found = _referencing(db, tenant_id=tenant_id, file_id=file_id)
    return next(found, None) is not None


def referencing_tables(
    db: Session, *, tenant_id: UUID | None, file_id: UUID
) -> tuple[str, ...]:
    """The names of the tables whose declared columns hold this file."""
    return tuple(sorted(_referencing(db, tenant_id=tenant_id, file_id=file_id)))


def _referencing(
    db: Session, *, tenant_id: UUID | None, file_id: UUID
) -> Iterator[str]:
    patterns = [f"%{file_id}%", f"%{file_id.hex}%"]
    for table in list(Base.metadata.tables.values()):
        columns = [c for c in table.columns if c.info.get(FILE_REFERENCE)]
        if not columns or ("tenant_id" in table.columns) == (tenant_id is None):
            continue
        # A module whose tables this database lacks stores nothing here.
        if not inspect(db.connection()).has_table(table.name, schema=table.schema):
            continue
        matches = []
        for column in columns:
            if isinstance(column.type, Uuid):
                matches.append(column == file_id)
            else:
                text = func.lower(cast(column, String))
                matches.extend(text.like(pattern) for pattern in patterns)
        statement = select(literal(1)).select_from(table).where(or_(*matches))
        if tenant_id is not None:
            statement = statement.where(table.c.tenant_id == tenant_id)
        if any_row_including_deleted(db, statement):
            yield table.name


def request_deletion_if_unreferenced(
    db: Session, *, scope: Scope, file_id: UUID, now: datetime
) -> bool:
    """For removing a file on behalf of one record: ask for deletion unless a
    module still remembers the file by id, another record is linked to it or a
    hold keeps it. False means it was kept."""
    tenant_id = getattr(scope, "tenant_id", None)
    if (
        is_referenced(db, tenant_id=tenant_id, file_id=file_id)
        or active_link(db, scope=scope, file_id=file_id) is not None
        or has_active_hold(db, scope=scope, file_id=file_id)
    ):
        return False
    request_deletion(db, scope=scope, file_id=file_id, now=now)
    return True


__all__ = [
    "FILE_REFERENCE",
    "is_referenced",
    "request_deletion_if_unreferenced",
]
