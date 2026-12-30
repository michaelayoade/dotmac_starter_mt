"""A handbook page is published. Who has not read it is listed, and they are
reminded once in the period. A member of staff says they have read it on their
own page, leaves the list, and the page is withdrawn.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from uuid import UUID

import pytest
from dotmac_kernel.datasets import OWN
from dotmac_kernel.doctype_resource import do_own
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people import planning
from dotmac_people.handbook import NOT_READ
from dotmac_people.own_details import _to_read_shown
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import select

from tests.scenarios.hired_staff import HR_OFFICER, employed, own_address
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, pressable

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _draft(cast: Cast, held: Held, key: str) -> UUID:
    with cast.acting(*HR_OFFICER) as ctx:
        make(
            ctx,
            held,
            f"{key}:page",
            "page",
            "handbook_document",
            given={"title": "Driving", "edition": "1", "body": "Made up."},
        )
    return UUID(held.ids["page"])


@pytest.mark.journey("E54")
def test_a_handbook_is_read(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker = employed(cast, held, key, "worker", who="second worker")
    page = _draft(cast, held, key)
    private = kind("employee_private")
    reads = kind("handbook_acknowledgement").model

    def say_read(shown: str) -> None:
        with cast.outside(OWN, worker) as ctx:
            do_own(ctx, private, "handbook_read", shown=shown)

    # a draft is not there to read, and a press for it records nothing
    with cast.outside(OWN, worker) as ctx:
        assert _to_read_shown(ctx) == "", "a draft is shown to be read"
    say_read(f"{page}.0")
    with cast.acting(*HR_OFFICER) as ctx:
        assert not ctx.db.scalars(select(reads)).all(), "a draft was read"
    with cast.acting(*HR_OFFICER) as ctx:
        act(ctx, held, f"{key}:publish", "page", "handbook_document", "publish")
    with cast.acting(*HR_OFFICER) as ctx:
        owed = NOT_READ.loader(ctx, held.ids["page"], limit=10, offset=0)
        assert len(owed) == 1, "who has not read it is not listed"
    for _ in range(2):  # once in the period, however often the job runs
        cast.run_job("people", "people_leavers")
    with cast.acting(*HR_OFFICER) as ctx:
        reminders = ctx.db.scalars(
            select(NoticeMessage).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == "people.handbook_unread",
            )
        ).all()
        assert len({row.dedupe_key for row in reminders}) == 1, "not reminded once"
    with cast.outside(OWN, worker) as ctx:
        shown = _to_read_shown(ctx)
        assert str(page) in shown, "not on their own page to read"
    for _ in range(2):  # saying it twice is once
        say_read(shown)
    with cast.acting(*HR_OFFICER) as ctx:
        assert len(ctx.db.scalars(select(reads)).all()) == 1
        assert not NOT_READ.loader(ctx, held.ids["page"], limit=10, offset=0)
        act(
            ctx,
            held,
            f"{key}:withdraw",
            "page",
            "handbook_document",
            "withdraw",
            values={"why": "Replaced"},
        )
    with cast.acting(*HR_OFFICER) as ctx:
        left = pressable(ctx, "handbook_document", held.ids["page"])
        assert "withdraw" not in left, "it is withdrawn twice"


# tied to no journey: no page can send this, so it is no step a person takes
def test_the_command_refuses_a_draft(cast: Cast, own_address: None) -> None:
    held = Held()
    key = f"walk:{held.run}"
    worker = employed(cast, held, key, "worker", who="second worker")
    page = _draft(cast, held, key)
    with (
        cast.outside(OWN, worker) as ctx,
        pytest.raises(ConflictError, match=r"There is nothing to read here\."),
    ):
        planning.acknowledge(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=worker,
            document_id=page,
            now=ctx.now,
        )
