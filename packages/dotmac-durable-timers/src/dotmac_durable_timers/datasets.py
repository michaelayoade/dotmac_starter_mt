"""Task and job runs as a dataset: what ran and how it ended. Arguments and
results are left out; they can hold personal data."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, tzinfo
from typing import Any, Final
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
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from dotmac_durable_timers.models import TaskRun
from dotmac_durable_timers.tasks import (
    CANCELLED,
    EXPIRED,
    FAILED,
    QUEUED,
    REFUSED,
    RUNNING,
    SUCCEEDED,
    WAITING,
)

READ: Final = "durable_timers.jobs.read"
_STATUSES: Final = (
    QUEUED,
    RUNNING,
    WAITING,
    SUCCEEDED,
    FAILED,
    CANCELLED,
    EXPIRED,
    REFUSED,
)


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
    """Every run of the tenant, for a holder of ``durable_timers.jobs.read``."""

    def _where(
        self, statement: Select[Any], scope: TenantScope, query: DatasetQuery
    ) -> Select[Any]:
        statement = statement.where(TaskRun.tenant_id == scope.tenant_id)
        if not query.viewer.holds(READ):
            return statement.where(TaskRun.id.is_(None))
        for name, column in (("lane", TaskRun.lane), ("status", TaskRun.status)):
            if name in query.filters:
                statement = statement.where(column == query.filters[name])
        # Days of the query's zone; each end stands on its own.
        if query.period_start is not None:
            statement = statement.where(
                TaskRun.queued_at >= _start(query.period_start, query.zone)
            )
        if query.period_end is not None:
            after = query.period_end + timedelta(days=1)
            statement = statement.where(TaskRun.queued_at < _start(after, query.zone))
        if query.ids:
            statement = statement.where(TaskRun.id.in_(_ids(query.ids)))
        return statement

    def count(self, db: Session, scope: TenantScope, query: DatasetQuery) -> int:
        statement = select(func.count()).select_from(TaskRun)
        return db.scalar(self._where(statement, scope, query)) or 0

    def page(self, db: Session, scope: TenantScope, query: DatasetQuery) -> DatasetPage:
        statement = self._where(select(TaskRun), scope, query)
        if query.after is not None:
            statement = statement.where(TaskRun.id > UUID(query.after))
        rows = db.scalars(statement.order_by(TaskRun.id).limit(query.limit + 1)).all()
        more = len(rows) > query.limit
        rows = rows[: query.limit]
        values = [
            {
                "id": str(row.id),
                "task": f"{row.module_code}:{row.task_code}",
                "lane": row.lane,
                "status": row.status,
                "attempts": row.attempt,
                "queued_at": row.queued_at,
                "started_at": row.started_at,
                "finished_at": row.finished_at,
                "error": row.last_error_type,
            }
            for row in rows
        ]
        return DatasetPage(
            [{key: item[key] for key in query.columns} for item in values],
            str(rows[-1].id) if more else None,
        )


RUNS: Final = Dataset(
    "durable_timers.runs",
    "Task runs",
    (
        SourceColumn("id"),
        SourceColumn("task", label="Task"),
        SourceColumn("lane", label="Lane"),
        SourceColumn(
            "status",
            ColumnType.CHOICE,
            "Status",
            choices=tuple(
                (
                    status,
                    LocalizedText(
                        f"durable_timers.status.{status}", status.capitalize()
                    ),
                )
                for status in _STATUSES
            ),
        ),
        SourceColumn("attempts", ColumnType.INTEGER, "Attempts"),
        SourceColumn("queued_at", ColumnType.DATETIME, "Queued"),
        SourceColumn("started_at", ColumnType.DATETIME, "Started"),
        SourceColumn("finished_at", ColumnType.DATETIME, "Finished"),
        SourceColumn("error", label="Error"),
    ),
    READ,
    _Reader(),
    (SourceFilter("lane", reads=()), SourceFilter("status", reads=())),
    dated=True,
    sees_all=READ,
    key="id",
)

__all__ = ["RUNS"]
