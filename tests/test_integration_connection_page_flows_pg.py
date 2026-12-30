# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""When a list is due, when it is behind, and which waiting records a flow that
is on may apply. Saved through the page, as ``app_user`` on PostgreSQL."""

from __future__ import annotations

import threading
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_connector_app_feed import CAPABILITY
from dotmac_integration import (
    connections,
    failed,
    local,
    operations,
    poll_schedule,
    tasks,
)
from dotmac_integration.flows import RecordRefused
from dotmac_integration.polling import PollBatch
from dotmac_integration.spi import InboundEvent
from dotmac_integration.tasks import PollArgs
from dotmac_kernel import contributions as contribution_state
from dotmac_kernel.config import settings
from dotmac_kernel.contributions import (
    Contribution,
    ContributionRegistry,
    install_contributions,
)
from dotmac_kernel.modules import ModuleManifest
from sqlalchemy import text

from tests.test_integration_connection_page_pg import (  # noqa: F401
    FLOW,
    MODULES,
    Env,
    _add,
    _form,
    _OtherApp,
    _state,
    _work,
    composed,
    env,
    other_app,
    urls,
)
from tests.test_integration_connection_page_settings_pg import (  # noqa: F401
    _connected,
    _engine,
    _lists,
    _poll,
    _save,
)


def _health(env: Env, later: timedelta = timedelta()):
    tenant = env.people["admin"][0]
    with env.session(tenant) as db:
        now = datetime.now(UTC) + later
        return operations.health_report(db, tenant_id=tenant, now=now)


def _page(monkeypatch: pytest.MonkeyPatch, *ids: str) -> None:
    events = tuple(
        InboundEvent(
            provider_event_id=f"staff_status:{one}:1",
            event_type="app.feed.record",
            payload={
                "source_application": "other_app",
                "resource": "staff_status",
                "id": one,
                "version": 1,
                "updated_at": "2026-01-01T00:00:00+00:00",
                "deleted": False,
                "record": {},
            },
        )
        for one in ids
    )
    batch = PollBatch(events=events, next_cursor='{"after":"x"}', has_more=False)
    monkeypatch.setattr(tasks, "invoke_poll", lambda prepared, registry: batch)


def _declare(monkeypatch: pytest.MonkeyPatch, *specs) -> None:
    others = [module for module in MODULES if module.code != "probe_flows"]
    declaring = ModuleManifest(
        code="probe_flows",
        version="1.0.0",
        dependencies=("integration",),
        contributions=tuple(Contribution("integration.flows", spec) for spec in specs),
    )
    monkeypatch.setattr(contribution_state, "_active", None)
    install_contributions(ContributionRegistry([*others, declaring]))


def _handled(monkeypatch: pytest.MonkeyPatch, *names: str) -> dict[str, list[str]]:
    """Declare a flow per name on the one capability; what each was given."""
    from dataclasses import replace

    given: dict[str, list[str]] = {name: [] for name in names}

    def into(name: str):
        return lambda db, record: given[name].append(record.payload["id"])

    _declare(
        monkeypatch,
        *(replace(FLOW, code=name, resource=name, apply=into(name)) for name in names),
    )
    return given


def _apply_later(env: Env) -> tuple[int, int]:
    tenant = env.people["admin"][0]
    with env.session(tenant) as db:
        later = datetime.now(UTC) + timedelta(hours=1)
        return local.apply_waiting(db, tenant_id=tenant, now=later)


def test_a_list_read_every_minute_is_due_at_the_next_tick(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    _poll(env)
    (row,) = _lists(env)
    tenant = env.people["admin"][0]
    # The tick that follows the read by a little less than the whole minute.
    at = row.last_success_at + timedelta(seconds=58)
    with env.session(tenant) as db:
        assert not poll_schedule.due_polling_jobs(
            db, tenant_id=tenant, now=at, limit=10
        )
    tasks.tick(_sessions(env), object(), _tick_context(env))
    assert _queued(env) == 0  # just read
    with env.admin.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE mod_intg.tenant_polling_checkpoints "
            "SET next_attempt_at = now() + interval '20 seconds'"
        )
    tasks.tick(_sessions(env), object(), _tick_context(env))
    assert _queued(env) == 1


def _sessions(env: Env):
    tenant = env.people["admin"][0]
    return SimpleNamespace(transaction=lambda: env.session(tenant))


def _tick_context(env: Env):
    return SimpleNamespace(tenant_id=env.people["admin"][0])


def _queued(env: Env) -> int:
    ((count,),) = env.rows(
        "SELECT count(*) FROM mod_timers.task_runs "
        "WHERE tenant_id = :t AND dedupe_key LIKE 'intg.poll:%'",
        t=env.people["admin"][0],
    )
    return count


def test_an_hourly_list_is_not_behind_between_reads(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id, interval_seconds="3600")
    _poll(env)
    assert [
        _health(env, timedelta(minutes=m)).lists_behind for m in (20, 59, 74, 76)
    ] == [0, 0, 0, 1]
    _save(env, connection_id, interval_seconds="3600", max_lag_minutes="30")
    assert _health(env, timedelta(minutes=89)).lists_behind == 0


def test_switching_off_waits_for_the_save_under_way(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    real = tasks._Run.still_on
    switching = threading.Thread(
        target=_save, args=(env, connection_id), kwargs={"enabled": ""}
    )
    waited: list[bool] = []

    def while_it_is_switched_off(run, db):
        answer = real(run, db)
        switching.start()
        switching.join(2)
        waited.append(switching.is_alive())
        return answer

    monkeypatch.setattr(tasks._Run, "still_on", while_it_is_switched_off)
    assert _poll(env)["outcome"] == "read"
    switching.join(30)
    assert waited == [True]
    assert _lists(env)[0].success_due_by is None
    assert _health(env, timedelta(days=1)).lists_behind == 0


def test_a_flow_no_longer_carried_is_not_behind(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    _poll(env)
    path = f"/connections/{connection_id}"
    changed = _form(c_source_application="third_app")
    assert env.post("admin", path, changed).status_code == 303
    with env.admin.begin() as connection:  # as if tested and turned on again
        for table in ("tenant_connector_installations", "tenant_capability_bindings"):
            connection.exec_driver_sql(
                f"UPDATE mod_intg.{table} SET state = 'enabled'"  # noqa: S608
            )
    assert _poll(env) == {"outcome": "not_run"}
    assert _lists(env)[0].success_due_by is None
    assert _health(env, timedelta(days=1)).lists_behind == 0


def test_waiting_records_of_a_flow_that_is_off_wait_for_it(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    given: list[str] = []
    broken = [True]

    def apply(db, record):
        if broken[0]:
            raise RuntimeError("made up")
        given.append(record.payload["id"])

    from dataclasses import replace

    _declare(monkeypatch, replace(FLOW, apply=apply))
    connection_id = _connected(env)
    _save(env, connection_id)
    _page(monkeypatch, "leaver")
    assert _poll(env)["outcome"] == "read"
    broken[0] = False
    _save(env, connection_id, enabled="")
    assert _apply_later(env) == (0, 0) and given == []
    assert _health(env).records_failing == 1
    _save(env, connection_id)
    assert _apply_later(env) == (1, 0) and given == ["leaver"]


@pytest.mark.parametrize("names", [True, False])
def test_what_is_tried_again_is_named_with_its_owners_sentence(
    env: Env, monkeypatch: pytest.MonkeyPatch, names: bool
) -> None:
    """D-2492: from the first refusal, not after it is given up. An owner's sentence
    is shown; the text of any other error can hold the record, so it is not."""
    from dataclasses import replace

    taken: list[str] = []
    broken = [True]

    def apply(db, record):
        if broken[0] and record.payload["id"] == "refused":
            raise RecordRefused("its two sides differ")
        if broken[0]:
            raise ValueError("invalid number: 'made-up content'")
        taken.append(record.payload["id"])

    named = (lambda payload: f"paper {payload['id']}") if names else None
    _declare(monkeypatch, replace(FLOW, apply=apply, names=named))
    connection_id = _connected(env)
    _save(env, connection_id)
    _page(monkeypatch, "refused", "broken")
    assert _poll(env)["set_aside"] == 2

    page = env.client("admin").get(f"/connections/{connection_id}").text
    assert "Failed messages" in page and page.count("Tried again") == 2
    assert page.count("its two sides differ") == 1
    assert "made-up content" not in page and "ValueError" not in page
    assert ("paper refused" in page and "paper broken" in page) is names
    tenant = env.people["admin"][0]
    with env.session(tenant) as db:
        rows = failed.listed(db, connections.get(db, tenant, UUID(connection_id)))
    assert all(row.again and row.kind == "received" for row in rows)
    called = {row.name for row in rows}
    assert called == ({"paper refused", "paper broken"} if names else {"Staff status"})

    # put right: a person needn't wait for the next try
    broken[0] = False
    for row in rows:
        path = f"/connections/{connection_id}/failed/received/{row.id}"
        assert env.post("admin", path, {}).status_code == 303
    with env.session(tenant) as db:
        assert local.apply_waiting(db, tenant_id=tenant) == (2, 0)
    assert sorted(taken) == ["broken", "refused"]
    page = env.client("admin").get(f"/connections/{connection_id}").text
    assert "Failed messages" not in page


def test_two_lists_on_one_capability_each_reach_their_own_handler(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    given = _handled(monkeypatch, "staff_status", "staff_leave")
    connection_id = _connected(env)
    for name in given:
        values = {
            f"{name}__{key}": value
            for key, value in {
                "enabled": "on",
                "interval_seconds": "60",
                "batch_limit": "100",
                "max_retry_wait_seconds": "900",
                "max_lag_minutes": "15",
            }.items()
        }
        path = f"/connections/{connection_id}/flows/{name}"
        assert env.post("admin", path, values).status_code == 303
    lists = env.rows(
        "SELECT id, job_key FROM mod_intg.tenant_polling_checkpoints "
        "WHERE tenant_id = :t",
        t=env.people["admin"][0],
    )
    assert sorted(name for _, name in lists) == sorted(given)
    from dotmac_integration.task_args import PollArgs

    for checkpoint_id, name in lists:
        _page(monkeypatch, f"{name}-one")
        found = tasks.poll(
            _sessions(env),
            PollArgs(checkpoint_id=checkpoint_id),
            _tick_context(env),
        )
        assert found["outcome"] == "read", (name, found)
    assert given == {
        "staff_status": ["staff_status-one"],
        "staff_leave": ["staff_leave-one"],
    }
    assert CAPABILITY == FLOW.capability_id


def test_a_held_connection_does_not_stop_the_others(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    given: list[str] = []
    broken = [True]

    def apply(db, record) -> None:
        if broken:
            raise RuntimeError("made up")
        given.append(record.payload["id"])

    _declare(monkeypatch, replace(FLOW, apply=apply))
    first = _connected(env)
    second = _add(env, name="Second")
    path = f"/connections/{second}/test"
    assert env.post("admin", path, {"activate": "on"}).status_code == 303
    _work(env)
    tenant = env.people["admin"][0]
    for connection_id, record in ((first, "from-first"), (second, "from-second")):
        _save(env, connection_id)
        _page(monkeypatch, record)
        ((checkpoint_id,),) = env.rows(
            "SELECT c.id FROM mod_intg.tenant_polling_checkpoints c "
            "JOIN mod_intg.tenant_capability_bindings b "
            "ON b.id = c.capability_binding_id WHERE b.installation_id = :i",
            i=connection_id,
        )
        tasks.poll(
            _sessions(env),
            PollArgs(checkpoint_id=checkpoint_id),
            SimpleNamespace(tenant_id=tenant),
        )
    broken.clear()

    with env.admin.connect() as other:
        held = other.begin()
        other.execute(
            text(
                "SELECT 1 FROM mod_intg.tenant_connector_installations "
                "WHERE id = :i FOR UPDATE"
            ),
            {"i": second},
        )
        assert _apply_later(env) == (1, 0)
        assert given == ["from-first"]
        held.rollback()
    assert _apply_later(env) == (1, 0)
    assert given == ["from-first", "from-second"]


def test_only_a_developers_engine_reads_without_encryption(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    monkeypatch.setattr(settings, "environment", "production")
    assert _poll(env)["outcome"] == "failed"
    path = f"/connections/{connection_id}/test"
    assert env.post("admin", path, {}).status_code == 303
    _work(env)
    assert _state(env, connection_id)[2] == ["target_refused"]
    assert _OtherApp.asked == []
