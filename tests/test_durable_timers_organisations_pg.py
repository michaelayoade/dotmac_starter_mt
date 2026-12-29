"""An application that may not read ``tenants`` supplies the ids itself."""

# ruff: noqa: F811 - pytest fixtures imported by name

from __future__ import annotations

from datetime import UTC, datetime

from dotmac_durable_timers import admin, tasks
from dotmac_durable_timers.organisations import Organisations
from sqlalchemy import text

from tests.test_durable_timers_isolation import (  # noqa: F401
    _make_tenant,
    scratch,
)
from tests.test_durable_timers_supervisor_pg import (  # noqa: F401
    World,
    _runner,
    _vocabulary,
    world,
)


def _closed_table(world: World) -> None:
    world.sql("REVOKE ALL ON public.tenants FROM app_user")
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        allowed = db.execute(
            text("SELECT has_table_privilege('public.tenants', 'SELECT')")
        ).scalar_one()
    assert allowed is False


def test_each_supplied_organisation_is_served_without_the_table(
    world: World,
) -> None:
    other = _make_tenant(world.urls["admin"])
    unlisted = _make_tenant(world.urls["admin"])
    _closed_table(world)
    orgs = Organisations(world.tenant_runtime, lambda: [world.tenant, other])
    ids = {}
    for tenant in (world.tenant, other, unlisted):
        with world.tenant_runtime.tenant_session(tenant) as db:
            ids[tenant] = tasks.enqueue_task(
                db, tenant_id=tenant, task="tests_tasks:free", args={}
            )

    def status(tenant) -> str:
        with world.tenant_runtime.tenant_session(tenant) as db:
            view = tasks.get_run(db, tenant_id=tenant, run_id=ids[tenant])
        assert view is not None
        return view.status

    supervisor = world.supervisor(organisations=orgs)
    world.drive(
        lambda: {status(world.tenant), status(other)} == {"succeeded"}, supervisor
    )
    assert status(unlisted) == "queued"


def test_a_scheduled_job_runs_from_the_supplied_ids(world: World) -> None:
    _closed_table(world)
    orgs = Organisations(world.tenant_runtime, lambda: [world.tenant])
    supervisor = world.supervisor(organisations=orgs)
    runner = _runner(world, supervisor, lambda: datetime.now(UTC), orgs)
    assert runner.reconcile() > 0
    entry = world.catalogue.get("tests_tasks", "ok")
    assert entry is not None
    with world.tenant_runtime.tenant_session(world.tenant) as db:
        admin.run_now(db, tenant_id=world.tenant, entry=entry, now=datetime.now(UTC))

    def done() -> bool:
        runner.drain_once()
        with world.tenant_runtime.tenant_session(world.tenant) as db:
            views = tasks.list_runs(db, tenant_id=world.tenant)
        return any(v.status == "succeeded" for v in views)

    world.drive(done, supervisor)
