"""The walks' answer to "may this person run this command" (`Cast`, people.py):
a context that names no rights is asked of the person's own grant, as live.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from dotmac_kernel import commands
from dotmac_kernel.audit_record import job_run
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.web_surfaces import STAFF

from tests.scenarios.people import Cast
from tests.test_every_kind import database, world  # noqa: F401  (fixtures)

#: A right the head of finance holds and Staff alone does not.
_ASKED = SimpleNamespace(permission="banking.booking_rule.change")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:  # noqa: F811
    made = Cast(world, database)
    yield made
    made.close()


def _answer(ctx: ListContext, actor_type: str = "user") -> bool:
    return commands._permitted(ctx, _ASKED, actor_type)  # type: ignore[arg-type]


def test_a_person_without_the_grant_is_refused(cast: Cast) -> None:
    cast.hired("plain", "staff")
    with cast.staff("plain", frozenset()) as ctx:
        assert not _answer(ctx)


def test_a_person_with_the_grant_is_allowed(cast: Cast) -> None:
    cast.hired("finance", "head_of_finance")
    with cast.staff("finance", frozenset()) as ctx:
        assert _answer(ctx)


def test_a_context_that_names_rights_is_answered_by_them(cast: Cast) -> None:
    cast.hired("finance", "head_of_finance")
    cast.hired("plain", "staff")
    with cast.staff("finance", frozenset({"banking.match.read"})) as ctx:
        assert not _answer(ctx)
    with cast.staff("plain", frozenset({_ASKED.permission})) as ctx:
        assert _answer(ctx)


def test_a_job_needs_the_commands_own_right(cast: Cast) -> None:
    cast.hired("finance", "head_of_finance")
    with cast.staff("finance", frozenset()) as ctx, job_run("walk.nothing"):
        # inside a job the person's grant is not asked
        assert not _answer(ctx)
        job = ListContext(
            ctx.db,
            ctx.tenant_id,
            None,
            "walk.nothing",
            datetime.now(UTC),
            audience=STAFF,
        )
        assert not _answer(job, "system")
