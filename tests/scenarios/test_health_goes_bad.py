"""Platform health says when a channel and a background program stop working,
and when they work again: an e-mail waits with no connection on, then one is
connected; the job runner's sign goes old. The mail server is made up and only
the health page is told it is later. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from uuid import UUID

import pytest
from dotmac_durable_timers import jobs, signs
from dotmac_kernel.app_health import NOT_WORKING, WORKING, ReadSection, read_sections
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_staff_workspace.access import people

from app.example.main import app
from tests.scenarios.outgoing_mail import mail_server
from tests.scenarios.people import Cast
from tests.scenarios.portal_open import opens_the_customer_portal


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _section(cast: Cast, code: str) -> ReadSection:
    for item in read_sections(app, cast.organisation):
        if item.section.code == code:
            return item
    raise AssertionError(f"{code} is not composed")


@pytest.mark.journey("J84")
@pytest.mark.journey("E85")
def test_a_channel_and_a_program_stop_and_recover(
    cast: Cast, database: dict[str, str]
) -> None:
    opens_the_customer_portal(cast)
    # a channel: something to send, and nothing connected to send it
    with cast.acting("administrator", "admin") as ctx:
        tenant = ctx.db.get(Tenant, ctx.tenant_id)
        actor = ctx.db.get(Party, UUID(ctx.actor_id))
        people.invite_to_portal(
            ctx.db,
            tenant,
            actor,
            audience="customer",
            email="waiting@example.com",
            sign_in_url="https://walk.example.org/portal/login",
        )
    waiting = _section(cast, "integration.waiting").lines
    assert [line.state for line in waiting] == [NOT_WORKING], waiting
    with mail_server(cast, database) as mail:
        assert "waiting@example.com" in [one.address for one in mail.deliver()]
    assert not _section(cast, "integration.waiting").lines

    # a background program: the job runner leaves its sign, then goes quiet
    catalogue = jobs.JobCatalogue.from_registry(
        app.state.module_registry,
        frozenset(app.state.assembly_spec.disabled_modules),
    )
    (entry,) = [
        one
        for one in catalogue.on(platform=False)
        if one.key == ("durable_timers", "process_sign")
    ]
    cast.run_job("durable_timers", "process_sign")
    with cast.staff("administrator", frozenset()) as ctx:
        jobs.record_run(
            ctx.db,
            tenant_id=ctx.tenant_id,
            entry=entry,
            now=ctx.now,
            generation=1,
            outcome=jobs.OUTCOME_OK,
            detail="walk",
        )

    def runner() -> str:
        lines = _section(cast, "durable_timers.programs").lines
        return {line.name: line.state for line in lines}["job runner"]

    assert runner() == WORKING

    class Later(datetime):
        @classmethod
        def now(cls, tz=None):  # type: ignore[no-untyped-def, override]
            return datetime.now(tz) + timedelta(hours=25)

    with planted(signs, "datetime", Later):
        assert runner() == NOT_WORKING, "silent, and shown as working"
