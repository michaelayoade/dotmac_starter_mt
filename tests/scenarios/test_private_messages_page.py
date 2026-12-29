"""The message list shows the message about a discipline case to who may know
the case, and to nobody else (D-1457). Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_people.staff_dates import CASE_TO_ANSWER
from dotmac_template_studio.lists import ALL_LIST
from dotmac_template_studio.models import NoticeMessage

from tests.scenarios.hired_staff import HR_MANAGER, employed, own_address
from tests.scenarios.journey import Held, act, make
from tests.scenarios.live_page import as_page
from tests.scenarios.people import Cast

__all__ = ["own_address"]


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _opened_case(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    employed(cast, held, key, "employee")
    with cast.acting(*HR_MANAGER) as ctx:
        make(
            ctx,
            held,
            f"{key}:case",
            "case",
            "discipline_case",
            given={
                "employee_id": held.ids["employee"],
                "title": "Late three times",
                "details": "Made up.",
            },
        )
    with cast.acting(*HR_MANAGER) as ctx:
        act(ctx, held, f"{key}:open", "case", "discipline_case", "open")


def _shown(ctx: ListContext) -> bool:
    ids = [
        str(found)
        for found in ctx.db.scalars(
            sa.select(NoticeMessage.id).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == CASE_TO_ANSWER.code,
            )
        )
    ]
    assert ids, "opening the case told nobody"
    return bool(ALL_LIST.reader.records(as_page(ctx, ALL_LIST), ids))


def test_who_may_know_the_case_sees_its_message(cast: Cast, own_address: None) -> None:
    _opened_case(cast)
    with cast.acting("boss", "admin") as ctx:
        assert _shown(ctx)


def test_who_may_not_know_the_case_does_not(cast: Cast, own_address: None) -> None:
    _opened_case(cast)
    with cast.staff("second reader", frozenset({ALL_LIST.read})) as ctx:
        assert not _shown(ctx)
