"""A department is told of something; its member finds the message unread on
"My messages" and marks it read. Written new, not run.

Known stop: D-1387, no staff chat can be told.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel.testing.kind_conformance import World
from dotmac_template_studio import mine

from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast, reached_at

_OFFICER = ("officer", "hr_officer")
_MANAGER = ("hr manager", "hr_manager")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E77")
def test_a_message_is_read(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    member = cast.hired("member", "staff")
    with cast.acting(*_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:department",
            "department",
            "staff_department",
            given={"code": held.run[:8], "name": f"Field team {held.run[:8]}"},
        )
        make(
            ctx,
            held,
            f"{key}:employee",
            "employee",
            "employee",
            given={
                "contact": reached_at(ctx, member),
                "use_them": "on",
                "joined_on": ctx.now.date().isoformat(),
                "in_department": held.ids["department"],
            },
        )
    with cast.acting("member", "staff") as ctx:
        before = mine.unread_count(ctx.db, ctx.tenant_id, member)
    with cast.acting(*_MANAGER) as ctx:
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
                "department": held.ids["department"],
            },
        )
    with cast.acting("member", "staff") as ctx:
        assert mine.unread_count(ctx.db, ctx.tenant_id, member) == before + 1
        newest = mine.messages_of(ctx.db, ctx.tenant_id, member)[0]
        assert newest.read_at is None
        mine.mark_read(ctx.db, ctx.tenant_id, member, newest.id)
    with cast.acting("member", "staff") as ctx:
        assert mine.unread_count(ctx.db, ctx.tenant_id, member) == before
