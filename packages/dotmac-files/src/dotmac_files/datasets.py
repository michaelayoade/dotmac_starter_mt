"""Stored files as a dataset: names, uses and sizes, never the bytes or keys."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, tzinfo
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import (
    ColumnType,
    Dataset,
    DatasetPage,
    DatasetQuery,
    SourceColumn,
    SourceFilter,
)
from dotmac_kernel.private_records import file_known
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from dotmac_files.access import PRIVATE_NAME, private_names
from dotmac_files.contracts import FileState
from dotmac_files.links import linked_files
from dotmac_files.models import TenantStoredFile

READ: Final = "files.files.read"


def _start(day: date, zone: tzinfo) -> datetime:
    return datetime.combine(day, time.min, zone)


def _ids(values: tuple[str, ...]) -> list[UUID]:
    found = []
    for value in values:
        try:
            found.append(UUID(value))
        except ValueError:
            continue
    return found


class _Reader:
    """Every file of the tenant, for a holder of ``files.files.read``."""

    def _where(
        self, statement: Select, scope: TenantScope, query: DatasetQuery
    ) -> Select:
        statement = statement.where(TenantStoredFile.tenant_id == scope.tenant_id)
        if not query.viewer.holds(READ):
            return statement.where(TenantStoredFile.id.is_(None))
        statement = statement.where(
            file_known(scope.tenant_id, query.viewer, TenantStoredFile.id, linked_files)
        )
        for name, column in (
            ("use", TenantStoredFile.use_code),
            ("state", TenantStoredFile.state),
        ):
            if name in query.filters:
                statement = statement.where(column == query.filters[name])
        # Days of the query's zone; each end stands on its own.
        if query.period_start is not None:
            statement = statement.where(
                TenantStoredFile.created_at >= _start(query.period_start, query.zone)
            )
        if query.period_end is not None:
            after = query.period_end + timedelta(days=1)
            statement = statement.where(
                TenantStoredFile.created_at < _start(after, query.zone)
            )
        if query.ids:
            statement = statement.where(TenantStoredFile.id.in_(_ids(query.ids)))
        return statement

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        statement = select(func.count()).select_from(TenantStoredFile)
        return db.scalar(self._where(statement, scope, query)) or 0

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        statement = self._where(select(TenantStoredFile), scope, query)
        if query.after is not None:
            statement = statement.where(TenantStoredFile.id > UUID(query.after))
        rows = db.scalars(
            statement.order_by(TenantStoredFile.id).limit(query.limit + 1)
        ).all()
        more = len(rows) > query.limit
        rows = rows[: query.limit]
        hidden = private_names(db, scope, [row.id for row in rows], query.viewer)
        values = [
            {
                "id": str(row.id),
                "name": PRIVATE_NAME if row.id in hidden else row.original_filename,
                "use": row.use_code,
                "type": row.detected_media_type,
                "size": row.size_bytes,
                "state": row.state,
                "uploaded_at": row.created_at,
            }
            for row in rows
        ]
        return DatasetPage(
            [{key: item[key] for key in query.columns} for item in values],
            str(rows[-1].id) if more else None,
        )


FILES: Final = Dataset(
    "files.stored",
    "Files",
    (
        SourceColumn("id"),
        SourceColumn("name", label="Name"),
        SourceColumn("use", label="Use"),
        SourceColumn("type", label="Type"),
        SourceColumn("size", ColumnType.INTEGER, "Size in bytes"),
        SourceColumn(
            "state",
            ColumnType.CHOICE,
            "State",
            choices=tuple(
                (
                    str(state),
                    LocalizedText(
                        f"files.state.{state}",
                        str(state).replace("_", " ").capitalize(),
                    ),
                )
                for state in FileState
            ),
        ),
        SourceColumn("uploaded_at", ColumnType.DATETIME, "Uploaded"),
    ),
    READ,
    _Reader(),
    (SourceFilter("use", reads=()), SourceFilter("state", reads=())),
    dated=True,
    sees_all=READ,
    key="id",
)

__all__ = ["FILES", "READ"]
