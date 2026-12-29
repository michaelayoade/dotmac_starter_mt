"""Lessons in the shared recycle bin: the part of this module composed beside
`records` (and `files`, which `records` itself needs).

Only the lesson row is marked. Reading marks, bookmarks and notes follow it by
row policy (``lr_0018``); a lesson that has any is refused, so they stay empty
and nothing can be added to a binned lesson. Its files stay linked to it, and
are not handed out while it is hidden; removal for good lets them go. Its place
on the course is on its own row. Activities and question banks name a course
and a lesson number, not the lesson: they are not moved.

Never commits: the caller's save also holds the bin entry and its audit line.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any, Final
from uuid import UUID

from dotmac_files import list_file_links, release_file_link
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.recycle_bin import (
    ChildTable,
    DeletePreview,
    ExportRows,
    PersonQuery,
    PreviewLine,
    RecordHit,
    RecordTypeSpec,
    RestoreConflict,
    mark_deleted,
    marked_rows,
    restore_marked,
)
from dotmac_records import (
    RECORD_TYPE_POINT,
    BinError,
    BinSwitchedOff,
    delete_record,
)
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_learning.curriculum import (
    LESSON_REMOVAL_POINT,
    CurriculumConflict,
    LessonRemoval,
    lesson_kept_because,
)
from dotmac_learning.curriculum_models import (
    Chapter,
    ChapterBookmark,
    ChapterNote,
    ChapterRead,
    QuestionBank,
    SubtopicRead,
)
from dotmac_learning.models import Activity, Course

LESSON_RECORD_TYPE: Final = "learning.lesson"
#: What a lesson's files hang on: the kind's full name.
_FILES_ON: Final = "learning.lesson"
#: What follows a lesson.
CHILDREN: Final = (ChapterRead, SubtopicRead, ChapterBookmark, ChapterNote)


def _lesson(db: Session, scope: TenantScope, chapter_id: UUID) -> Chapter | None:
    return db.scalar(
        select(Chapter).where(
            Chapter.tenant_id == scope.tenant_id, Chapter.id == chapter_id
        )
    )


def _files(db: Session, scope: TenantScope, chapter_id: UUID) -> Sequence[Any]:
    return list_file_links(db, scope=scope, record_type=_FILES_ON, record_id=chapter_id)


def _course_changed(db: Session, scope: TenantScope, course_id: UUID) -> None:
    """What a course holds changed: its version moves."""
    course = db.scalar(
        select(Course).where(
            Course.tenant_id == scope.tenant_id, Course.id == course_id
        )
    )
    if course is not None:
        course.version += 1
        db.flush()


class LessonHandler:
    """`dotmac_kernel.recycle_bin.RecordHandler` for lessons."""

    def find(
        self, db: Session, scope: TenantScope, query: PersonQuery
    ) -> Sequence[RecordHit]:
        return ()  # a lesson is about nobody

    def preview(
        self, db: Session, scope: TenantScope, record_id: UUID
    ) -> DeletePreview:
        chapter = _lesson(db, scope, record_id)
        if chapter is None:
            return DeletePreview(refused="That lesson does not exist.")
        stays = [
            PreviewLine(
                label,
                db.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(
                        model.tenant_id == scope.tenant_id,
                        model.course_id == chapter.course_id,
                        model.chapter_number == chapter.number,
                    )
                )
                or 0,
            )
            for label, model in (
                ("Retired activities of this lesson number", Activity),
                ("Question banks of this lesson number", QuestionBank),
            )
        ]
        return DeletePreview(
            goes=(PreviewLine("Files", len(_files(db, scope, record_id))),),
            stays=tuple(line for line in stays if line.count),
            refused=lesson_kept_because(db, chapter),
        )

    def export(self, db: Session, scope: TenantScope, record_id: UUID) -> ExportRows:
        chapter = _lesson(db, scope, record_id)
        rows: list[Mapping[str, object]] = []
        if chapter is not None:
            rows.append(
                {
                    column.key: getattr(chapter, column.key)
                    for column in Chapter.__table__.columns
                }
            )
        return {
            "lesson": rows,
            "files": [
                {"id": str(link.file_id)} for link in _files(db, scope, record_id)
            ],
        }

    def delete(
        self,
        db: Session,
        scope: TenantScope,
        record_id: UUID,
        entry_id: UUID,
        now: datetime,
    ) -> None:
        chapter = _lesson(db, scope, record_id)
        assert chapter is not None  # the bin has locked it
        course_id = chapter.course_id
        mark_deleted(
            db, scope, Chapter, Chapter.id == record_id, entry_id=entry_id, now=now
        )
        _course_changed(db, scope, course_id)

    def restore(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        for chapter in db.scalars(marked_rows(scope, Chapter, entry_id)).all():
            course_id = chapter.course_id
            taken = db.scalar(
                select(Chapter.id).where(
                    Chapter.tenant_id == scope.tenant_id,
                    Chapter.course_id == course_id,
                    Chapter.number == chapter.number,
                    Chapter.deleted_at.is_(None),
                )
            )
            if taken is not None:
                raise RestoreConflict(
                    reason="the course has another lesson of that number now"
                )
            restore_marked(db, scope, entry_id, Chapter)
            _course_changed(db, scope, course_id)

    def parts(self, db: Session, scope: TenantScope, record_id: UUID) -> Sequence[UUID]:
        return [link.file_id for link in _files(db, scope, record_id)]

    def remove(self, db: Session, scope: TenantScope, entry_id: UUID) -> None:
        """Let go of the files before the rows are deleted."""
        for chapter in db.scalars(marked_rows(scope, Chapter, entry_id)).all():
            for link in _files(db, scope, chapter.id):
                release_file_link(
                    db,
                    scope=scope,
                    file_id=link.file_id,
                    record_type=_FILES_ON,
                    record_id=chapter.id,
                )


LESSON: Final = LessonHandler()


def lesson_record_type() -> RecordTypeSpec:
    models = "dotmac_learning.curriculum_models"
    return RecordTypeSpec(
        LESSON_RECORD_TYPE,
        "Lesson",
        "dotmac_learning.bin:LESSON",
        (f"{models}:Chapter",),
        children=tuple(
            ChildTable(f"{models}:{model.__name__}", "chapter_id") for model in CHILDREN
        ),
    )


def _remove(
    db: Session,
    tenant_id: UUID,
    chapter_id: UUID,
    actor_id: UUID | None,
    now: datetime,
) -> None:
    """The press has asked learning.lesson.change, which is enough to remove an
    unused lesson; bringing it back asks records.bin.restore."""
    try:
        delete_record(
            db,
            tenant_id=tenant_id,
            code=LESSON_RECORD_TYPE,
            record_id=chapter_id,
            actor_id=actor_id,
            now=now,
        )
    except BinSwitchedOff as exc:
        raise CurriculumConflict("Removing lessons is switched off.") from exc
    except BinError as exc:
        raise CurriculumConflict(str(exc)) from exc


module = ModuleManifest(
    code="learning_bin",
    version="0.1.0a1",
    core=False,
    joins=("files", "learning", "records"),
    effects=("none",),
    contributions=(
        Contribution(RECORD_TYPE_POINT, lesson_record_type()),
        Contribution(LESSON_REMOVAL_POINT, LessonRemoval(_remove)),
    ),
)

__all__ = ["CHILDREN", "LESSON", "LESSON_RECORD_TYPE", "lesson_record_type", "module"]
