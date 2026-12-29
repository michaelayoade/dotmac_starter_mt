"""The files of tasks, kept by ``dotmac-files``. Installed only where both are."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from dotmac_files import RECORD_FILES_POINT, RecordFiles, list_file_links
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.modules import Contribution, ModuleManifest
from sqlalchemy.orm import Session

from dotmac_projects.contracts import (
    TASK_DOCUMENTS_POINT,
    TASK_FILE_READERS_POINT,
    TaskDocuments,
    TaskFileReaders,
)

_TASK_FILES = "projects.task"


def _held(db: Session, tenant_id: UUID, task_id: UUID) -> bool:
    return bool(
        list_file_links(
            db,
            scope=TenantScope(tenant_id),
            record_type=_TASK_FILES,
            record_id=task_id,
        )
    )


def _listed(
    db: Session, tenant_id: UUID, task_id: UUID
) -> list[tuple[str, UUID, str, datetime]]:
    return [
        (_TASK_FILES, f.file_id, f.original_filename, f.linked_at)
        for f in list_file_links(
            db,
            scope=TenantScope(tenant_id),
            record_type=_TASK_FILES,
            record_id=task_id,
        )
    ]


def _may_see(
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID,
    holds,
    record_id: UUID,
) -> bool:
    mine = [
        (one, people)
        for one in active_contributions(TASK_FILE_READERS_POINT)
        if isinstance(one, TaskFileReaders)
        and (people := one.about(db, scope.tenant_id, record_id)) is not None
    ]
    if mine:
        return all(person_id in people or holds(one.right) for one, people in mine)
    return bool(holds("projects.task.read"))


module = ModuleManifest(
    code="project_files",
    version="0.1.0",
    dependencies=("projects", "files"),
    contributions=(
        Contribution(TASK_DOCUMENTS_POINT, TaskDocuments("files", _held, _listed)),
        Contribution(RECORD_FILES_POINT, RecordFiles(_TASK_FILES, _may_see)),
    ),
)

__all__ = ["module"]
