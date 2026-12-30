"""An unused lesson goes to the recycle bin and comes back; its number, given to
another lesson meanwhile, is why it can't. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel import point_calls
from dotmac_kernel.recycle_bin import RestoreConflict
from dotmac_kernel.testing.kind_conformance import World
from dotmac_learning.bin import LESSON_RECORD_TYPE
from dotmac_learning.curriculum_models import Chapter
from dotmac_learning.models import Course
from dotmac_records import bin as recycle
from dotmac_records.models import BinEntry
from sqlalchemy import select

from tests.scenarios.hired_staff import own_address
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast

__all__ = ["own_address"]

_BOSS = ("first administrator", "staff")
_HR = ("hr manager", "hr_manager")


@pytest.fixture(autouse=True)
def _bin_words_hold() -> Iterator[None]:
    """No handler did what the words of `records.record_type` don't say."""
    yield
    assert not [x for x in point_calls.listed() if x[0] == recycle.RECORD_TYPE_POINT]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E53")
def test_a_removed_lesson_comes_back(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.acting(*_HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:course",
            "course",
            "learning_course",
            given={
                "slug": f"bins-{held.run[:8]}",
                "title": "Bins",
                "discipline": "safety",
                "listed": "false",
            },
        )
    lesson = {
        "course_id": held.ids["course"],
        "number": "1",
        "title": "First",
        "body_md": "Text.",
    }

    def new(name: str, **given: str) -> None:
        with cast.acting(*_HR) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "learning_lesson",
                given=lesson | given,
            )

    def remove(name: str, step: str) -> UUID:
        with cast.acting(*_HR) as ctx:
            act(ctx, held, f"{key}:{step}", name, "learning_lesson", "remove")
        with cast.acting(*_BOSS) as ctx:
            found = ctx.db.scalar(
                select(BinEntry.id).where(
                    BinEntry.record_type == LESSON_RECORD_TYPE,
                    BinEntry.record_id == UUID(held.ids[name]),
                )
            )
            assert found is not None
            return found

    def seen(name: str) -> tuple[bool, int]:
        with cast.acting(*_BOSS) as ctx:
            row = ctx.db.scalar(
                select(Chapter.id).where(Chapter.id == UUID(held.ids[name]))
            )
            version = ctx.db.scalar(
                select(Course.version).where(Course.id == UUID(held.ids["course"]))
            )
            return row is not None, version

    def restore(entry: UUID) -> None:
        with cast.acting(*_BOSS) as ctx:
            recycle.restore_entry(
                ctx.db,
                tenant_id=ctx.tenant_id,
                entry_id=entry,
                actor_id=UUID(ctx.actor_id),
            )

    new("lesson")
    _, made = seen("lesson")
    entry = remove("lesson", "remove")
    assert seen("lesson") == (False, made + 1)
    restore(entry)
    assert seen("lesson") == (True, made + 2)

    entry = remove("lesson", "remove again")
    new("other", title="Instead")
    with pytest.raises(RestoreConflict, match="another lesson of that number"):
        restore(entry)
    assert seen("lesson")[0] is False
    assert seen("other")[0] is True
