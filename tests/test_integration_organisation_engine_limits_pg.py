# ruff: noqa: F811 - pytest fixtures imported from the sibling modules
"""The engine's limits on PostgreSQL as ``app_user``: giving up after a time,
switched-off connections, records that can never be accepted, and one stuck
record or send not holding the others."""

from __future__ import annotations

import time
import uuid
from contextlib import contextmanager

import pytest
from dotmac_durable_timers.models import SCHEMA as TIMERS_SCHEMA
from dotmac_integration import (
    CapabilityContract,
    CapabilityRegistry,
    ConnectorRegistry,
    NetworkTarget,
    local,
    mapping,
    operations,
    payload_digest,
    polling,
    put_connector_secret,
    tasks,
)
from dotmac_integration.conformance import FAKE_CAPABILITY, fake_contract
from dotmac_integration.engine_context import OutsideTask, running_in_task
from dotmac_integration.planes import (
    bindings,
    checkpoints,
    installations,
    revisions,
)
from dotmac_integration.retry import Outcome, OutcomeStatus
from dotmac_integration.spi import InboundEvent
from sqlalchemy import text

from tests.test_integration_organisation_pg import (  # noqa: F401
    _audit_wiring,
    app,
    keys,
    organisations,
)
from tests.test_integration_organisation_polling_pg import _job
from tests.test_integration_organisation_tasks_pg import (  # noqa: F401
    _link,
    _list,
    _Pages,
    _poll,
    _Said,
    _send,
    _sending,
    _Sends,
    _Sessions,
    _tick,
    _use,
    _wired,
    migrated_scratch,
)


def _sql(app, tenant_id, statement: str, **values) -> list:
    with app(tenant_id) as db:
        result = db.execute(text(statement), values)
        found = list(result) if result.returns_rows else []
        db.commit()
    return found


def _binding(app, tenant_id, job) -> uuid.UUID:
    return _sql(
        app,
        tenant_id,
        "SELECT capability_binding_id FROM mod_intg.tenant_polling_checkpoints"
        " WHERE id = :c",
        c=job,
    )[0][0]


def _switch_off(app, tenant_id, job, what: str) -> None:
    table = "tenant_capability_bindings"
    ident = _binding(app, tenant_id, job)
    if what == "connection":
        ident = _sql(
            app,
            tenant_id,
            f"SELECT installation_id FROM mod_intg.{table} WHERE id = :i",
            i=ident,
        )[0][0]
        table = "tenant_connector_installations"
    _sql(
        app,
        tenant_id,
        f"UPDATE mod_intg.{table} SET state = 'disabled' WHERE id = :i",
        i=ident,
    )


def _refuse(db, record) -> None:
    raise ValueError("made up")


def _again(app, tenant_id, job, **options) -> tuple[int, int]:
    """Apply this list's waiting records now, ignoring their waiting time."""
    binding = _binding(app, tenant_id, job)
    _sql(
        app,
        tenant_id,
        "UPDATE mod_intg.tenant_inbox_receipts SET next_attempt_at = NULL"
        " WHERE capability_binding_id = :b",
        b=binding,
    )
    ids = [
        row[0]
        for row in _sql(
            app,
            tenant_id,
            "SELECT id FROM mod_intg.tenant_inbox_receipts"
            " WHERE capability_binding_id = :b",
            b=binding,
        )
    ]
    with app(tenant_id) as db:
        found = local.apply_waiting(
            db,
            tenant_id=tenant_id,
            receipt_ids=ids,
            policy=tasks._policy(_Sessions(app, tenant_id), tenant_id),
            **options,
        )
        db.commit()
    return found


def _states(app, tenant_id, job) -> list[tuple[str, int]]:
    return [
        tuple(row)
        for row in _sql(
            app,
            tenant_id,
            "SELECT state, attempt_count FROM mod_intg.tenant_inbox_receipts"
            " WHERE capability_binding_id = :b ORDER BY provider_event_id",
            b=_binding(app, tenant_id, job),
        )
    ]


def test_a_failing_record_is_given_up_after_a_time_not_a_number_of_tries(
    app, organisations, monkeypatch
):
    mine, _ = organisations
    registry, job = _job(app, mine, _Pages("a"))
    _use(monkeypatch, registry, _refuse)
    before = _health(app, mine)
    _poll(app, mine, job)
    for _ in range(25):
        _again(app, mine, job)
    assert _states(app, mine, job) == [("retryable", 26)]
    assert _health(app, mine)["records_failing"] == before["records_failing"] + 1
    _sql(
        app,
        mine,
        "UPDATE mod_intg.tenant_inbox_receipts"
        " SET first_failed_at = now() - interval '73 hours'"
        " WHERE capability_binding_id = :b",
        b=_binding(app, mine, job),
    )
    _again(app, mine, job)
    assert _states(app, mine, job) == [("dead_letter", 27)]
    after = _health(app, mine)
    assert after["records_given_up"] == before["records_given_up"] + 1
    assert after["records_failing"] == before["records_failing"]


def _health(app, tenant_id) -> dict[str, int]:
    with app(tenant_id) as db:
        report = operations.health_report(db, tenant_id=tenant_id)
    return {
        name: getattr(report, name)
        for name in (
            "records_failing",
            "records_given_up",
            "lists_paused",
            "lists_failing",
        )
    }


def test_how_long_it_is_tried_is_a_setting(app, organisations, monkeypatch):
    mine, _ = organisations
    monkeypatch.setattr(tasks, "resolve", lambda db, spec, **_: 1)
    registry, job = _job(app, mine, _Pages("a"))
    _use(monkeypatch, registry, _refuse)
    _poll(app, mine, job)
    _sql(
        app,
        mine,
        "UPDATE mod_intg.tenant_inbox_receipts"
        " SET first_failed_at = now() - interval '2 hours'"
        " WHERE capability_binding_id = :b",
        b=_binding(app, mine, job),
    )
    _again(app, mine, job)
    assert _states(app, mine, job)[0][0] == "dead_letter"


def test_a_failing_send_is_given_up_after_a_time(app, organisations, monkeypatch):
    mine, _ = organisations

    class _No(_Sends):
        def __call__(self, request):
            self.calls += 1
            return Outcome(status=OutcomeStatus.RETRYABLE, error_code="made_up")

    handler = _No()
    registry, delivery = _sending(app, mine, handler)
    _use(monkeypatch, registry)

    def due(**values) -> None:
        _sql(
            app,
            mine,
            "UPDATE mod_intg.tenant_delivery_attempts SET next_attempt_at = NULL,"
            " attempt_count = greatest(attempt_count, :n) WHERE id = :i",
            i=delivery,
            **values,
        )

    assert _send(app, mine, delivery) == {"outcome": "retryable"}
    due(n=40)
    assert _send(app, mine, delivery) == {"outcome": "retryable"}
    due(n=40)
    _sql(
        app,
        mine,
        "UPDATE mod_intg.tenant_delivery_attempts"
        " SET first_failed_at = now() - interval '73 hours' WHERE id = :i",
        i=delivery,
    )
    assert _send(app, mine, delivery) == {"outcome": "dead_letter"}


def test_health_counts_paused_and_failing_lists(app, organisations, monkeypatch):
    mine, _ = organisations
    handler = _Pages("a")
    registry, job = _job(app, mine, handler)
    _use(monkeypatch, registry)
    before = _health(app, mine)
    handler.fail = _Said("stop", "refused")
    _poll(app, mine, job)
    after = _health(app, mine)
    assert after["lists_paused"] == before["lists_paused"] + 1
    assert after["lists_failing"] == before["lists_failing"] + 1


@pytest.mark.parametrize("what", ["connection", "capability"])
def test_a_switched_off_connection_reads_and_applies_nothing(
    app, organisations, monkeypatch, what
):
    mine, _ = organisations
    handler = _Pages("a")
    registry, job = _job(app, mine, handler)
    _use(monkeypatch, registry, _refuse)
    _poll(app, mine, job)
    _switch_off(app, mine, job, what)
    _use(monkeypatch, registry)
    assert _again(app, mine, job) == (0, 0)
    assert _poll(app, mine, job) == {"outcome": "not_run"}
    assert handler.calls == 1
    assert _list(app, mine, job)["last_failure_code"] is None


def _connection(db, tenant_id, job):
    bound = db.get(
        bindings(tenant_id),
        db.get(checkpoints(tenant_id), job).capability_binding_id,
    )
    return db.get(installations(tenant_id), bound.installation_id)


def _put_password(app, tenant_id, job, value: str) -> None:
    with app(tenant_id) as db:
        put_connector_secret(
            db,
            _connection(db, tenant_id, job),
            "key",
            value,
            network_targets=(NetworkTarget("192.0.2.0/24", "tcp", 443, 443),),
        )
        db.commit()


def _with_password(app, tenant_id, job) -> None:
    """Give the connection a revision that reads a sealed password."""
    _put_password(app, tenant_id, job, "made-up-old")
    with app(tenant_id) as db:
        held = _connection(db, tenant_id, job)
        old = db.get(revisions(tenant_id), held.current_config_revision_id)
        refs = {"key": "key"}
        new = revisions(tenant_id)(
            id=uuid.uuid4(),
            tenant_id=tenant_id,
            installation_id=held.id,
            revision=old.revision + 1,
            schema_version=old.schema_version,
            config_json={},
            secret_refs=refs,
            network_targets_json=old.network_targets_json,
            config_digest=payload_digest(
                {
                    "config": {},
                    "secret_refs": refs,
                    "schema_version": old.schema_version,
                    "network_targets": old.network_targets_json,
                }
            ),
        )
        db.add(new)
        db.flush()
        held.current_config_revision_id = new.id
        db.commit()


@pytest.mark.parametrize("what", ["connection", "capability", "settings"])
@pytest.mark.parametrize("answer", ["page", "refused"])
def test_a_page_read_across_a_change_is_not_saved(
    app, organisations, keys, monkeypatch, what, answer
):
    mine, _ = organisations

    class _Meanwhile(_Pages):
        def poll(self, cursor, *, config, secrets):
            if what == "settings":
                _put_password(app, mine, job, "made-up-new")
            else:
                _switch_off(app, mine, job, what)
            if answer == "refused":
                raise _Said("stop", "access_refused")
            return super().poll(cursor, config=config, secrets=secrets)

    registry, job = _job(app, mine, _Meanwhile("a"))
    _use(monkeypatch, registry)
    if what == "settings":
        _with_password(app, mine, job)
    assert _poll(app, mine, job) == {"outcome": "changed"}
    state = _list(app, mine, job)
    assert (state["version"], state["kept"], state["paused_as"]) == (1, 0, None)
    assert state["last_failure_code"] is None


@pytest.mark.parametrize("wrong", ["shape", "same_id"])
def test_a_record_that_can_never_be_accepted_pauses_the_list_with_a_reason(
    app, organisations, monkeypatch, wrong
):
    mine, _ = organisations

    class _Bad(_Pages):
        second = False

        def poll(self, cursor, *, config, secrets):
            payload = {"id": "a", "n": 2 if self.second else 1}
            event = InboundEvent(
                provider_event_id="a", event_type="made.up", payload=payload
            )
            return (event,), "on" if self.second else "first"

    handler = _Bad()
    registry, job = _job(app, mine, handler)
    _use(monkeypatch, registry)
    if wrong == "shape":
        schema = {"type": "object", "required": ["name"]}
        contract = CapabilityContract(
            capability_id=FAKE_CAPABILITY,
            owner=fake_contract().owner,
            summary="made up",
            observation_schema=schema,
        )
        strict = CapabilityRegistry.from_declarations((contract,))
        monkeypatch.setattr(tasks, "capability_registry", lambda: strict)
    else:
        assert _poll(app, mine, job)["outcome"] == "read"
        handler.second = True
    assert _poll(app, mine, job) == {"outcome": "failed", "code": "contract_violated"}
    state = _list(app, mine, job)
    assert (state["paused_as"], state["paused_code"]) == ("stop", "contract_violated")


def test_sends_of_a_switched_off_connection_block_nothing(
    app, organisations, monkeypatch
):
    mine, _ = organisations
    registry, off = _sending(app, mine, _Sends())
    _sql(
        app,
        mine,
        "UPDATE mod_intg.tenant_capability_bindings SET state = 'disabled'"
        " WHERE id = (SELECT capability_binding_id FROM"
        " mod_intg.tenant_delivery_attempts WHERE id = :i)",
        i=off,
    )
    _use(monkeypatch, registry)
    with app(mine) as db:
        assert off not in tasks._due_deliveries(db, mine)


def test_a_send_refused_for_another_reason_waits_its_turn(
    app, organisations, monkeypatch
):
    mine, _ = organisations
    _, delivery = _sending(app, mine, _Sends())

    _use(monkeypatch, ConnectorRegistry(()))  # the connector is not installed
    assert _send(app, mine, delivery) == {"outcome": "refused"}
    with app(mine) as db:
        assert delivery not in tasks._due_deliveries(db, mine)


def test_applying_stops_after_its_time_and_the_rest_waits(
    app, organisations, monkeypatch
):
    mine, _ = organisations
    registry, job = _job(app, mine, _Pages("a", "b", "c"))
    _use(monkeypatch, registry, _refuse)
    _poll(app, mine, job)

    def slow(db, record):
        time.sleep(0.3)
        _link(db, record)

    _use(monkeypatch, registry, slow)
    assert _again(app, mine, job, seconds=0.2) == (1, 0)
    assert sorted(state for state, _ in _states(app, mine, job)) == [
        "processed",
        "retryable",
        "retryable",
    ]


def test_the_tick_queues_before_it_applies(app, organisations, monkeypatch):
    mine, _ = organisations
    registry, job = _job(app, mine, _Pages("a"))
    _use(monkeypatch, registry)

    def stuck(*args, **kwargs):
        raise TimeoutError("applying never came back")

    monkeypatch.setattr(tasks, "apply_waiting", stuck)
    with pytest.raises(TimeoutError):
        _tick(app, mine)
    assert (
        _sql(
            app,
            mine,
            f"SELECT count(*) FROM {TIMERS_SCHEMA}.task_runs WHERE dedupe_key = :k",
            k=f"intg.poll:{job}",
        )[0][0]
        == 1
    )


def test_an_organisations_list_is_read_only_in_a_task(app, organisations):
    mine, _ = organisations
    registry, job = _job(app, mine, _Pages("a"))
    with app(mine) as db:
        prepared = polling.prepare_poll(
            db, checkpoint_id=job, registry=registry, tenant_id=mine
        )
        db.commit()
    with pytest.raises(OutsideTask):
        polling.invoke_poll(prepared, registry=registry)
    with running_in_task():
        polling.invoke_poll(prepared, registry=registry)


@contextmanager
def _held(app, tenant_id, job, what: str):
    """Another session holds one of the locks a poll needs."""
    with app(tenant_id) as db:
        installation = _connection(db, tenant_id, job)
        if what == "list":
            mapping.lock_lists(db, tenant_id, [(installation.id, "person")])
        else:
            table, ident = (
                ("tenant_connector_installations", installation.id)
                if what == "connection"
                else ("tenant_capability_bindings", _binding(app, tenant_id, job))
            )
            db.execute(
                text(f"SELECT 1 FROM mod_intg.{table} WHERE id = :i FOR UPDATE"),
                {"i": ident},
            )
        try:
            yield
        finally:
            db.rollback()


def _untouched(app, tenant_id, job) -> list[tuple]:
    return [
        tuple(row)
        for row in _sql(
            app,
            tenant_id,
            "SELECT state, attempt_count, first_failed_at"
            " FROM mod_intg.tenant_inbox_receipts WHERE capability_binding_id = :b",
            b=_binding(app, tenant_id, job),
        )
    ]


def test_a_held_list_lock_leaves_the_records_waiting(app, organisations, monkeypatch):
    mine, _ = organisations
    registry, job = _job(app, mine, _Pages("a", "b"))
    _use(monkeypatch, registry)
    with _held(app, mine, job, "list"):
        start = time.monotonic()
        assert _poll(app, mine, job) == {
            "outcome": "read",
            "applied": 0,
            "set_aside": 0,
        }
        assert time.monotonic() - start < 20
    assert _untouched(app, mine, job) == [("verified", 0, None)] * 2
    assert _list(app, mine, job)["version"] == 2
    _tick(app, mine)
    assert _list(app, mine, job)["done"] == 2


@pytest.mark.parametrize("answer", ["page", "failure"])
@pytest.mark.parametrize("what", ["connection", "capability"])
def test_a_held_connection_or_capability_saves_and_counts_nothing(
    app, organisations, monkeypatch, what, answer
):
    mine, _ = organisations
    handler = _Pages("a")
    registry, job = _job(app, mine, handler)
    _use(monkeypatch, registry)
    if answer == "failure":
        handler.fail = _Said("stop", "refused")
    with _held(app, mine, job, what):
        start = time.monotonic()
        assert _poll(app, mine, job) == {"outcome": "busy"}
        assert time.monotonic() - start < 20
    state = _list(app, mine, job)
    assert (state["version"], state["kept"], state["paused_as"]) == (1, 0, None)
    assert state["last_failure_code"] is None
    handler.fail = None
    assert _poll(app, mine, job)["applied"] == 1
