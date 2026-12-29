"""An administrator switches a scheduled job off and on, runs it now and changes
how often it runs, by the services the jobs page calls. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_durable_timers import admin
from dotmac_durable_timers.jobs import JobCatalogue
from dotmac_kernel.testing.kind_conformance import World

from app.example.main import app as web
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast

MANAGE = "durable_timers.jobs.manage"


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E78", "J71")
def test_a_job_is_paused_run_and_rescheduled(cast: Cast) -> None:
    held = Held()
    catalogue = JobCatalogue.from_registry(
        web.state.module_registry,
        frozenset(web.state.assembly_spec.disabled_modules),
    )
    entry = next(
        e
        for e in catalogue.on(platform=False)
        if e.spec.switchable and e.spec.pausable and e.spec.interval_seconds
    )

    def view(ctx):  # type: ignore[no-untyped-def]
        jobs = admin.list_jobs(ctx.db, tenant_id=ctx.tenant_id, catalogue=catalogue)
        return next(
            j
            for j in jobs
            if (j.module_code, j.job_code) == (entry.module_code, entry.spec.code)
        )

    with cast.acting("desk", "agent") as ctx:
        assert not ctx.can(MANAGE), "an agent may manage jobs"
    with cast.acting("administrator", "admin") as ctx:
        assert ctx.can(MANAGE), "the administrator may not manage jobs"
    with cast.staff("administrator", frozenset()) as ctx:
        who = {"tenant_id": ctx.tenant_id, "entry": entry, "now": ctx.now}
        assert admin.pause(ctx.db, actor=ctx.actor_id, **who)
        assert not admin.pause(ctx.db, actor=ctx.actor_id, **who), "paused twice"
    with cast.staff("administrator", frozenset()) as ctx:
        assert view(ctx).paused
        who = {"tenant_id": ctx.tenant_id, "entry": entry, "now": ctx.now}
        assert admin.resume(ctx.db, **who)
    with cast.staff("administrator", frozenset()) as ctx:
        assert not view(ctx).paused
        admin.run_now(
            ctx.db,
            tenant_id=ctx.tenant_id,
            entry=entry,
            now=ctx.now,
            reason=f"walk {held.run[:8]}",
        )
        before, after = admin.set_schedule(
            ctx.db,
            tenant_id=ctx.tenant_id,
            entry=entry,
            now=ctx.now,
            interval_seconds=entry.spec.interval_seconds // 2,
        )
        assert before != after
