"""A notice to one department: its people read it and are told, others don't
see it, and who posted it takes it down. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.hired_staff import employed, own_address
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, seen, sees

__all__ = ["own_address"]

# the HR officer reads notices; the HR manager writes them
_HR = ("hr officer", "hr_officer")
_WRITER = ("hr manager", "hr_manager")
NOTICE = "learning_announcement"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J11")
@pytest.mark.journey("J59")
@pytest.mark.journey("E77")
def test_a_department_is_told_and_the_notice_taken_down(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    cast.hired("second outsider", "staff")

    with cast.acting(*_HR) as ctx:
        make(
            ctx,
            held,
            f"{key}:department",
            "department",
            "staff_department",
            given={"code": held.run[:8], "name": f"Field team {held.run[:8]}"},
        )
    member = employed(
        cast,
        held,
        key,
        "employee",
        who="second reader",
        in_department=held.ids["department"],
    )
    with cast.acting(*_WRITER) as ctx:
        make(
            ctx,
            held,
            f"{key}:notice",
            "notice",
            NOTICE,
            given={
                "title": "The office closes early",
                "body_md": "We close at three on Friday.",
                "cohort_id": "",
                "department": held.ids["department"],
            },
        )
    post = held.ids["notice"]

    def found(who: str) -> bool:
        with cast.acting(who, "staff") as ctx:
            return seen(ctx, NOTICE, post) is not None

    def told() -> list[NoticeMessage]:
        with cast.acting(*_WRITER) as ctx:
            rows = ctx.db.scalars(
                select(NoticeMessage).where(
                    NoticeMessage.tenant_id == ctx.tenant_id,
                    NoticeMessage.notice_code == "learning.announcement",
                )
            ).all()
            ctx.db.expunge_all()
            return list(rows)

    with cast.acting("second reader", "staff") as ctx:
        sees(ctx, NOTICE, post)
    assert not found("second outsider"), "read outside the department"
    assert {row.party_id for row in told()} == {member}

    with cast.acting(*_WRITER) as ctx:
        act(ctx, held, f"{key}:down", "notice", NOTICE, "take_down")
    assert not found("second reader"), "taken down and still listed"
    with cast.acting(*_WRITER) as ctx:
        # the writer still finds it, marked as taken down
        row = seen(ctx, NOTICE, post)
        assert row is not None, "the writer no longer finds it"
        assert row["withdrawn_at"], "nothing says it was taken down"


@pytest.mark.journey("E77")
def test_staff_are_told(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    cast.hired("second reader", "staff")
    with cast.acting(*_WRITER) as ctx:
        make(
            ctx,
            held,
            f"{key}:notice",
            "notice",
            "learning_announcement",
            given={
                "title": "The office closes early",
                "body_md": "We close at three on Friday.",
                "cohort_id": "",
            },
        )
    with cast.acting("second reader", "staff") as ctx:
        sees(ctx, "learning_announcement", held.ids["notice"])
    with cast.acting(*_WRITER) as ctx:
        assert _told(ctx, held.ids["notice"]), "nobody's message is queued"


def _told(ctx: ListContext, notice_id: str) -> set[UUID]:
    """Whom a message is queued for about this announcement."""
    return set(
        ctx.db.scalars(
            select(NoticeMessage.party_id).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == "learning.announcement",
                NoticeMessage.dedupe_key.contains(notice_id),
            )
        )
    )


@pytest.mark.journey("E77")
def test_a_moved_person_is_told_with_their_department(
    cast: Cast, own_address: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker = employed(cast, held, key, "employee")
    other = cast.hired("third worker", "staff")
    with cast.acting(*_HR) as ctx:
        day = ctx.now.date().isoformat()
        make(
            ctx,
            held,
            f"{key}:department",
            "department",
            "staff_department",
            given={"code": f"D{held.run[:6]}", "name": f"Field {held.run[:6]}"},
        )
    with cast.acting(*_WRITER) as ctx:
        make(
            ctx,
            held,
            f"{key}:move",
            "move",
            "staff_change",
            given={
                "employee_id": held.ids["employee"],
                "from_day": day,
                "designation_id": "",
                "department_id": held.ids["department"],
                "grade_id": "",
                "note": "",
            },
        )
    cast.run_job("people", "people_leavers")

    with cast.acting(*_WRITER) as ctx:
        make(
            ctx,
            held,
            f"{key}:notice",
            "notice",
            "learning_announcement",
            given={
                "title": "Vans are serviced on Friday",
                "body_md": "Bring yours in.",
                "cohort_id": "",
                "department": held.ids["department"],
            },
        )
        told = _told(ctx, held.ids["notice"])
        assert worker in told and other not in told, "not the department's alone"
    with cast.acting(*_WRITER) as ctx:
        act(
            ctx,
            held,
            f"{key}:down",
            "notice",
            "learning_announcement",
            "take_down",
        )
    with cast.acting(*_WRITER) as ctx:
        row = ctx.db.get(
            kind("learning_announcement").model,
            UUID(held.ids["notice"]),
            populate_existing=True,
        )
        assert row is None or row.withdrawn_at is not None, "still listed"
