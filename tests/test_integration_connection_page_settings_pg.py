# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""Each flow setting, saved through the connection page, changes what the runner
does. PostgreSQL as ``app_user``; the page, ``tasks.poll`` and the feed
connector are real, the other application is made up."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from dotmac_integration import CapabilityRegistry, flows, operations, tasks
from dotmac_integration.connector_source import connector_registry
from dotmac_integration.task_args import PollArgs
from dotmac_kernel.cache import MemoryCache
from dotmac_kernel.settings_cache import install_settings_cache, store_resolved

from tests.test_app_feed_postgres import CONTRACT
from tests.test_integration_connection_page_pg import (  # noqa: F401
    WRONG,
    Env,
    _add,
    _form,
    _OtherApp,
    _work,
    composed,
    env,
    other_app,
    urls,
)

SETTINGS = {
    "enabled": "on",
    "interval_seconds": "60",
    "batch_limit": "100",
    "max_retry_wait_seconds": "900",
    "max_lag_minutes": "15",
}


@pytest.fixture(autouse=True)
def _engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tasks, "connector_registry", connector_registry)
    monkeypatch.setattr(
        tasks, "capability_registry", lambda: CapabilityRegistry((CONTRACT,))
    )
    monkeypatch.setattr(_OtherApp, "asked", [])
    monkeypatch.setattr(_OtherApp, "status", 200)
    monkeypatch.setattr(_OtherApp, "during", None)
    monkeypatch.setattr(_OtherApp, "behind", timedelta())


def _save(env: Env, connection_id: uuid.UUID, **changes: str) -> None:
    values = {**SETTINGS, **changes}
    response = env.post(
        "admin",
        f"/connections/{connection_id}/flows/staff_status",
        {f"staff_status__{name}": value for name, value in values.items() if value},
    )
    assert response.status_code == 303, response.text


def _connected(env: Env) -> uuid.UUID:
    connection_id = _add(env)
    path = f"/connections/{connection_id}/test"
    assert env.post("admin", path, {"activate": "on"}).status_code == 303
    _work(env)
    _OtherApp.asked.clear()
    return connection_id


def _lists(env: Env) -> list:
    return env.rows(
        "SELECT id, version, paused_code, attempt_count, last_success_at, "
        "next_attempt_at, last_failure_at, success_due_by "
        "FROM mod_intg.tenant_polling_checkpoints WHERE tenant_id = :t",
        t=env.people["admin"][0],
    )


def _poll(env: Env) -> dict[str, object]:
    tenant = env.people["admin"][0]
    ((checkpoint_id, *_),) = _lists(env)
    return tasks.poll(
        SimpleNamespace(transaction=lambda: env.session(tenant)),
        PollArgs(checkpoint_id=checkpoint_id),
        SimpleNamespace(tenant_id=tenant),
    )


def _behind(env: Env, who: str = "admin") -> int:
    tenant = env.people[who][0]
    with env.session(tenant) as db:
        return operations.health_report(db, tenant_id=tenant).lists_behind


def test_on_and_off(env: Env) -> None:
    connection_id = _connected(env)
    assert _lists(env) == []  # a flow is off until a person turns it on
    _save(env, connection_id)
    assert _poll(env)["outcome"] == "read"
    assert len(_OtherApp.asked) == 1
    _save(env, connection_id, enabled="")
    assert _poll(env) == {"outcome": "not_run"}
    assert len(_OtherApp.asked) == 1
    assert _lists(env)[0].success_due_by is None


def test_the_interval_sets_the_next_read(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id, interval_seconds="3600")
    _poll(env)
    (row,) = _lists(env)
    assert row.next_attempt_at - row.last_success_at >= timedelta(seconds=3599)
    # A shorter one counts at once, not after the old hour.
    _save(env, connection_id, interval_seconds="60")
    (row,) = _lists(env)
    assert row.next_attempt_at <= datetime.now(UTC) + timedelta(seconds=60)


def test_records_per_run_is_what_is_asked_for(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id, batch_limit="7")
    _poll(env)
    assert "limit=7" in _OtherApp.asked[-1]


@pytest.mark.parametrize("fails", ["the read", "preparing"])
def test_the_longest_wait_after_a_failure(
    env: Env, monkeypatch: pytest.MonkeyPatch, fails: str
) -> None:
    connection_id = _connected(env)
    _save(env, connection_id, max_retry_wait_seconds="120")
    with env.admin.begin() as connection:
        connection.exec_driver_sql(
            "UPDATE mod_intg.tenant_polling_checkpoints SET attempt_count = 9"
        )
    if fails == "the read":
        monkeypatch.setattr(_OtherApp, "status", 500)
    else:

        def broken(*args, **kwargs):
            raise RuntimeError("made up")

        monkeypatch.setattr(tasks, "prepare_poll", broken)
    assert _poll(env)["outcome"] == "failed"
    (row,) = _lists(env)
    assert row.next_attempt_at - row.last_failure_at == timedelta(seconds=120)


def test_the_allowed_lag_is_what_the_connector_and_health_go_by(env: Env) -> None:
    connection_id = _connected(env)
    _OtherApp.behind = timedelta(minutes=30)
    _save(env, connection_id)  # 15 minutes
    assert _poll(env)["outcome"] == "failed"
    _save(env, connection_id, max_lag_minutes="60")
    assert _poll(env)["outcome"] == "read"
    (row,) = _lists(env)
    assert row.success_due_by - row.last_success_at >= timedelta(minutes=59)


def test_a_connection_paused_during_a_run_saves_nothing(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    before = _lists(env)
    path = f"/connections/{connection_id}/pause"
    _OtherApp.during = staticmethod(lambda: env.post("admin", path))
    assert _poll(env) == {"outcome": "changed"}
    assert _lists(env) == before


def test_a_flow_switched_off_during_a_run_saves_nothing(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    _OtherApp.during = staticmethod(lambda: _save(env, connection_id, enabled=""))
    assert _poll(env) == {"outcome": "changed"}
    (row,) = _lists(env)
    assert (row.version, row.last_success_at) == (1, None)


@pytest.mark.parametrize("switched_off", ["this flow", "another connection's"])
def test_a_read_that_fails_after_its_flow_was_switched_off_does_not_count(
    env: Env, monkeypatch: pytest.MonkeyPatch, switched_off: str
) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    before = _lists(env)
    other = connection_id
    if switched_off != "this flow":
        other = _add(env, name="Second")
    (checkpoint,) = before
    monkeypatch.setattr(_OtherApp, "status", 500)
    _OtherApp.during = staticmethod(lambda: _save(env, other, enabled=""))
    outcome = _poll(env)["outcome"]
    after = [row for row in _lists(env) if row.id == checkpoint.id]
    if switched_off == "this flow":
        assert outcome == "changed"
        (row,) = after
        assert (row.attempt_count, row.last_failure_at) == (0, None)
        assert row.next_attempt_at == checkpoint.next_attempt_at
    else:
        assert outcome == "failed"
        assert after[0].attempt_count == 1 and after[0].last_failure_at


def test_a_list_that_stands_still_shows_as_behind(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    _poll(env)
    assert _behind(env) == 0
    with env.admin.begin() as connection:  # the worker stopped a while ago
        connection.exec_driver_sql(
            "UPDATE mod_intg.tenant_polling_checkpoints "
            "SET success_due_by = now() - interval '1 minute'"
        )
    assert (_behind(env), _behind(env, "admin_b")) == (1, 0)
    path = f"/connections/{connection_id}"
    assert "Behind" in env.client("viewer").get(path).text
    assert env.post("admin", f"{path}/pause").status_code == 303
    assert _behind(env) == 0  # switched off is not behind


def test_a_paused_list_resumes_by_hand_or_with_a_new_password(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)
    path = f"/connections/{connection_id}"
    resume = f"{path}/flows/staff_status/resume"
    _OtherApp.status = 401
    assert _poll(env)["outcome"] == "failed"
    assert _lists(env)[0].paused_code == "access_refused"
    assert "Paused: access refused" in env.client("admin").get(path).text
    assert "Resume" not in env.client("viewer").get(path).text
    assert env.post("viewer", resume).status_code == 403
    assert env.post("admin_b", resume).status_code == 404
    assert _lists(env)[0].paused_code == "access_refused"
    assert env.post("admin", resume).status_code == 303
    assert _lists(env)[0].paused_code is None

    assert _poll(env)["outcome"] == "failed"
    assert _lists(env)[0].paused_code == "access_refused"
    assert env.post("admin", path, _form(p_app_feed_key=WRONG)).status_code == 303
    assert _lists(env)[0].paused_code is None


def test_switching_off_works_when_a_cache_holds_the_old_value(env: Env) -> None:
    connection_id = _connected(env)
    _save(env, connection_id)  # stored: on
    tenant = env.people["admin"][0]
    scope = flows.flow_scope(tenant, connection_id, "staff_status")
    spec = flows.FLOW_SETTINGS["enabled"]
    install_settings_cache(MemoryCache())
    try:
        # A read between a save and its commit leaves the old value behind.
        store_resolved(
            spec.domain,
            spec.key,
            scope=scope,
            value=False,
            source="default",
            is_secret=False,
        )
        _save(env, connection_id, enabled="")
    finally:
        install_settings_cache(None)
    with env.session(tenant) as db:
        held = flows.flow_settings(db, tenant, connection_id, "staff_status")
    assert held["enabled"] is False
    assert env.rows(
        "SELECT change_reason FROM domain_setting_history "
        "WHERE tenant_id = :t AND key = :k ORDER BY changed_at DESC LIMIT 1",
        t=tenant,
        k=spec.key,
    )[0][0]
