"""What removing a lesson refuses, and what the recycle bin is told of it.
Written new, not run. Hiding, restore and removal for good need PostgreSQL:
tests/scenarios/test_lesson_bin.py."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest
from dotmac_kernel.doctype import BIN, kind_of
from dotmac_kernel.doctype_resource import resource_of
from dotmac_kernel.lists import rights_of
from dotmac_learning import curriculum
from dotmac_learning import records as _records  # noqa: F401  serves the lesson
from dotmac_learning.bin import CHILDREN, lesson_record_type, module
from dotmac_learning.curriculum_models import Chapter
from dotmac_staff_workspace.packs import standard_pack
from sqlalchemy.dialects import postgresql


def test_a_lesson_is_binned_and_its_number_is_unique_among_live_ones() -> None:
    assert kind_of(Chapter.__table__).ends == BIN
    (index,) = [
        one
        for one in Chapter.__table__.indexes
        if one.name == "uq_chapters_live_course_number"
    ]
    where = index.dialect_options["postgresql"]["where"]
    assert index.unique
    assert str(where.compile(dialect=postgresql.dialect())) == "deleted_at IS NULL"


def test_the_record_type_follows_the_lesson() -> None:
    spec = lesson_record_type()
    assert spec.code == "learning.lesson"
    assert {child.column for child in spec.children} == {"chapter_id"}
    assert len(spec.children) == len(CHILDREN) == 4
    assert set(module.joins) == {"files", "learning", "records"}


def test_removing_a_lesson_asks_learning_s_own_right_only() -> None:
    lesson = resource_of("learning.lesson")
    assert lesson is not None
    remove = lesson.kind.declared.spec.action("remove")
    assert rights_of(remove.permission) == ("learning.lesson.change",)
    assert lesson.asks_rights is None


@pytest.mark.parametrize("role", ["hr_officer", "hr_manager"])
def test_no_hr_role_is_given_the_recycle_bin(role: str) -> None:
    rights = next(x for x in standard_pack().roles if x.slug == role).rights
    assert not {"records.bin.delete", "records.bin.restore"} & set(rights)


def _db(*answers: object) -> SimpleNamespace:
    """One answer for each question `lesson_kept_because` asks, in its order."""
    found = iter(answers)
    return SimpleNamespace(scalar=lambda statement: next(found, None))


def _chapter() -> Chapter:
    return Chapter(id=uuid4(), tenant_id=uuid4(), course_id=uuid4(), number=1)


# the order: four reading tables, events, submissions, attempts, live activity
@pytest.mark.parametrize(
    ("asked", "said"),
    [
        (0, "read or marked"),
        (3, "read or marked"),
        (4, "has opened"),
        (5, "handed in work"),
        (6, "handed in work"),
        (7, "An activity belongs"),
    ],
)
def test_a_used_lesson_stays_and_says_why(asked: int, said: str) -> None:
    why = curriculum.lesson_kept_because(_db(*[None] * asked, uuid4()), _chapter())
    assert why is not None and said in why


def test_an_unused_lesson_may_go() -> None:
    assert curriculum.lesson_kept_because(_db(), _chapter()) is None


def test_with_no_recycle_bin_there_is_no_removal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(curriculum, "active_contributions", lambda point: ())
    assert curriculum._lesson_removal() is None
