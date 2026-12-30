"""Something that should have followed a save did not: the health page shows the
line, the figure an outside monitor warns by counts it, and the administrator
marks it done by hand. It then shows no more.

The warning of a person is the monitor's, outside the application. Written new,
not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from dotmac_kernel.app_health import NOT_WORKING, read_sections
from dotmac_kernel.app_health_figures import counts
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_follow_ups import follow_up, outstanding
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.health_routes import HEALTH, app_health_mark

from app.example.main import app
from tests.scenarios.people import Cast

SECTION = "kernel.follow_ups"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _fails() -> None:
    raise RuntimeError("made up")


@pytest.mark.journey("J84")
@pytest.mark.journey("E85")
def test_a_line_is_marked_done(cast: Cast) -> None:
    record = uuid4()
    with cast.acting("clerk", "staff") as ctx:
        assert not ctx.can(HEALTH), "a clerk opens the health page"
    with cast.acting("administrator", "admin") as ctx:
        follow_up(ctx.db, ctx.tenant_id, "tell the customer", _fails, record_id=record)

    def waiting() -> int:
        read = read_sections(app, cast.organisation)
        return counts(read).get((SECTION, NOT_WORKING, "workday"), 0)

    assert waiting() == 1, "nothing for the monitor to warn by"
    with cast.acting("administrator", "admin") as ctx:
        (line,) = outstanding(ctx.db, ctx.tenant_id)
        assert line[2] == str(record)
        party = ctx.db.get(Party, UUID(ctx.actor_id))
        app_health_mark(
            SimpleNamespace(app=app, url=SimpleNamespace(path="/app-health")),
            section=SECTION,
            ref=line[0],
            db=ctx.db,
            platform_db=ctx.db,
            tenant=ctx.db.get(Tenant, ctx.tenant_id),
            party=party,
        )
    assert waiting() == 0, "marked done, and still shown"
