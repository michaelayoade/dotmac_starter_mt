"""The application relay on real PostgreSQL (kernel 0038).

A reclaimed lease charges an attempt and a poisoned event is dead-lettered
without running; unhandled and timer-job events are never leased and are
counted; a failing handler does not repeat a completed one.
"""

from __future__ import annotations

import os
import threading
import uuid
from collections.abc import Generator
from types import SimpleNamespace

import pytest
from dotmac_kernel.messaging import relay_process
from dotmac_kernel.messaging.handlers import (
    EventHandler,
    EventHandlerRegistry,
    HandlerTransport,
)
from dotmac_kernel.messaging.relay import ClaimedEvent, RelayPolicy
from dotmac_kernel.messaging.relay_process import (
    RelayStartupError,
    count_parked,
    oldest_pending_age,
    purge_completions,
    report_backlog,
    verify_database_roles,
)
from dotmac_kernel.messaging.worker import run_once_by_type
from dotmac_kernel.monitoring import events
from dotmac_kernel.monitoring.metrics import render
from dotmac_kernel.session_runtime import DatabaseRuntime
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker


def _url_as(user: str) -> str:
    base = os.getenv("TEST_DATABASE_URL")
    if not base:
        pytest.skip("TEST_DATABASE_URL not set — these tests need Postgres")
    scheme_userhost, _, db = base.rpartition("/")
    scheme, _, userhost = scheme_userhost.partition("://")
    host = userhost.rpartition("@")[2]
    return f"{scheme}://{user}@{host}/{db}"


@pytest.fixture(scope="module")
def engines() -> Generator[tuple[Engine, Engine], None, None]:
    dispatcher = create_engine(_url_as("outbox_dispatcher"), future=True)
    tenant = create_engine(_url_as("app_user"), future=True)
    yield dispatcher, tenant
    dispatcher.dispose()
    tenant.dispose()


@pytest.fixture
def factories(engines):
    return sessionmaker(bind=engines[0]), sessionmaker(bind=engines[1])


@pytest.fixture
def runtime() -> Generator[DatabaseRuntime, None, None]:
    built = DatabaseRuntime.from_urls(database_url=_url_as("app_user"))
    yield built
    built.engine.dispose()
    built.platform_engine.dispose()


@pytest.fixture
def cleanup(admin_session: Session, tenant_a):
    yield
    admin_session.rollback()
    for table in ("outbox_events", "idempotency_records"):
        admin_session.execute(
            text(f"DELETE FROM {table} WHERE tenant_id = :t"),  # noqa: S608
            {"t": str(tenant_a.id)},
        )
    admin_session.commit()


def _seed(admin_session: Session, tenant_id, event_type: str, *, attempts=None):
    """A pending row, or (with `attempts`) a row whose worker died holding it."""
    eid = uuid.uuid4()
    stale = attempts is not None
    admin_session.execute(
        text(
            "INSERT INTO outbox_events (id, tenant_id, event_type, status, "
            "attempts, leased_by, leased_at) VALUES (:i, :t, :e, :s, :a, :w, "
            "CASE WHEN :stale THEN now() - interval '1 hour' END)"
        ),
        {
            "i": str(eid),
            "t": str(tenant_id),
            "e": event_type,
            "s": "claimed" if stale else "pending",
            "a": attempts or 0,
            "w": "crashed" if stale else None,
            "stale": stale,
        },
    )
    admin_session.commit()
    return eid


def _row(admin_session: Session, eid):
    admin_session.rollback()
    return admin_session.execute(
        text("SELECT status, attempts, last_error FROM outbox_events WHERE id = :i"),
        {"i": str(eid)},
    ).one()


def _run(factories, registry, *, max_attempts=3) -> int:
    dispatcher, tenant = factories
    with dispatcher() as db:
        return run_once_by_type(
            dispatcher_db=db,
            tenant_session_factory=tenant,
            transport=HandlerTransport(registry),
            worker_id="relay-test",
            event_types=registry.event_types,
            policy=RelayPolicy(
                batch_size=1, max_attempts=max_attempts, base_backoff_seconds=0
            ),
        )


def test_a_reclaimed_lease_charges_an_attempt_and_a_poisoned_event_stops(
    admin_session: Session, tenant_a, factories, cleanup
) -> None:
    ran: list[uuid.UUID] = []
    kind = f"relay.poison.{uuid.uuid4().hex}"
    registry = EventHandlerRegistry()
    charged: list[int] = []

    def handle(event, db) -> None:
        ran.append(event.id)
        charged.append(event.attempts)

    registry.register(kind, EventHandler("h", handle))

    survivor = _seed(admin_session, tenant_a.id, kind, attempts=0)
    assert _run(factories, registry) == 1
    assert ran == [survivor]
    assert charged == [1]  # the reclaim was charged; success then resets it
    assert _row(admin_session, survivor).status == "sent"

    poisoned = _seed(admin_session, tenant_a.id, kind, attempts=2)
    assert _run(factories, registry) == 1
    assert ran == [survivor]
    row = _row(admin_session, poisoned)
    assert (row.status, row.attempts) == ("dead", 3)


def test_unhandled_and_timer_events_stay_untouched_and_are_counted(
    admin_session: Session, tenant_a, factories, runtime, cleanup
) -> None:
    mine = f"relay.mine.{uuid.uuid4().hex}"
    orphan = f"relay.orphan.{uuid.uuid4().hex}"
    registry = EventHandlerRegistry()
    registry.register(mine, EventHandler("h", lambda e, d: None))
    handled = _seed(admin_session, tenant_a.id, mine)
    parked = _seed(admin_session, tenant_a.id, orphan)
    timer = _seed(admin_session, tenant_a.id, "durable_timers.job_due.v1")

    assert _run(factories, registry) == 1
    assert _run(factories, registry) == 0
    assert _row(admin_session, handled).status == "sent"
    for eid in (parked, timer):
        assert tuple(_row(admin_session, eid))[:2] == ("pending", 0)

    counts = count_parked(
        runtime,
        excluded=(mine, "durable_timers.job_due.v1"),
        stop=threading.Event(),
    )
    assert counts[orphan] == 1
    assert mine not in counts and "durable_timers.job_due.v1" not in counts


def test_a_claimed_family_is_not_counted_as_parked(
    admin_session: Session, tenant_a, runtime, cleanup
) -> None:
    family = f"fam_{uuid.uuid4().hex}."
    # "_" in the prefix is literal, not a LIKE wildcard.
    look_alike = family.replace("fam_", "famX", 1) + "x.v1"
    _seed(admin_session, tenant_a.id, family + "bulk.v1")
    _seed(admin_session, tenant_a.id, look_alike)

    counts = count_parked(
        runtime, excluded=(), excluded_prefixes=(family,), stop=threading.Event()
    )
    assert family + "bulk.v1" not in counts
    assert counts[look_alike] == 1


def test_retry_runs_only_the_handler_that_failed(
    admin_session: Session, tenant_a, factories, cleanup
) -> None:
    calls: list[str] = []

    def flaky(event, db) -> None:
        calls.append("flaky")
        if calls.count("flaky") == 1:
            raise RuntimeError("secret payload")

    kind = f"relay.two.{uuid.uuid4().hex}"
    registry = EventHandlerRegistry()
    registry.register(kind, EventHandler("flaky", flaky))
    registry.register(kind, EventHandler("steady", lambda e, d: calls.append("steady")))
    eid = _seed(admin_session, tenant_a.id, kind)

    assert _run(factories, registry) == 1
    row = _row(admin_session, eid)
    assert (row.status, row.attempts) == ("pending", 1)
    assert "secret payload" not in row.last_error
    assert _run(factories, registry) == 1
    assert _row(admin_session, eid).status == "sent"
    assert calls == ["flaky", "steady", "flaky"]


def test_the_two_database_roles_are_checked(factories) -> None:
    dispatcher, tenant = factories
    verify_database_roles(dispatcher_factory=dispatcher, tenant_factory=tenant)
    with pytest.raises(RelayStartupError):
        verify_database_roles(dispatcher_factory=tenant, tenant_factory=tenant)


def _complete(factories, registry, tenant_id, eid, kind: str) -> None:
    """The handlers commit, and the process dies before settling the row."""
    with factories[1]() as db:
        HandlerTransport(registry).deliver(
            ClaimedEvent(eid, tenant_id, kind, {}, 0, None), db
        )
        db.commit()


def test_an_event_delivered_on_its_last_attempt_is_settled_sent(
    admin_session: Session, tenant_a, factories, cleanup
) -> None:
    ran: list[uuid.UUID] = []
    kind = f"relay.done.{uuid.uuid4().hex}"
    registry = EventHandlerRegistry()
    registry.register(kind, EventHandler("h", lambda e, d: ran.append(e.id)))
    eid = _seed(admin_session, tenant_a.id, kind, attempts=0)
    _complete(factories, registry, tenant_a.id, eid, kind)

    assert _run(factories, registry, max_attempts=1) == 1
    assert _row(admin_session, eid).status == "sent"
    assert ran == [eid]


@pytest.mark.parametrize(("attempts", "status"), [(0, "pending"), (2, "claimed")])
def test_a_handler_still_running_elsewhere_is_neither_rerun_nor_dead(
    admin_session: Session, tenant_a, factories, cleanup, attempts, status
) -> None:
    ran: list[uuid.UUID] = []
    kind = f"relay.busy.{uuid.uuid4().hex}"
    registry = EventHandlerRegistry()
    registry.register(kind, EventHandler("h", lambda e, d: ran.append(e.id)))
    eid = _seed(
        admin_session, tenant_a.id, kind, attempts=attempts if attempts else None
    )
    with factories[1]() as other:
        other.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"outbox:h:{eid}"},
        )
        assert _run(factories, registry) == 1
        row = _row(admin_session, eid)
        assert (row.status, ran) == (status, [])
        assert row.attempts == (3 if attempts else 0)
        other.rollback()


def test_the_purge_keeps_records_of_events_that_can_still_be_delivered(
    admin_session: Session, tenant_a, factories, runtime, cleanup
) -> None:
    kind = f"relay.purge.{uuid.uuid4().hex}"
    registry = EventHandlerRegistry()
    registry.register(kind, EventHandler("h", lambda e, d: None))
    waiting = _seed(admin_session, tenant_a.id, kind)
    finished = _seed(admin_session, tenant_a.id, kind)
    also_finished = _seed(admin_session, tenant_a.id, kind)
    given_up = _seed(admin_session, tenant_a.id, kind)
    for eid in (waiting, finished, also_finished, given_up):
        _complete(factories, registry, tenant_a.id, eid, kind)
    for eid in (finished, also_finished):
        admin_session.execute(
            text("UPDATE outbox_events SET status = 'sent' WHERE id = :i"),
            {"i": str(eid)},
        )
    admin_session.execute(
        text("UPDATE outbox_events SET status = 'dead' WHERE id = :i"),
        {"i": str(given_up)},
    )
    admin_session.execute(
        text(
            "UPDATE idempotency_records SET expires_at = now() - interval '1 day' "
            "WHERE tenant_id = :t AND scope = 'outbox:h'"
        ),
        {"t": str(tenant_a.id)},
    )
    admin_session.commit()

    purge_completions(runtime, registry, stop=threading.Event(), batch_size=1)

    admin_session.rollback()
    keys = set(
        admin_session.execute(
            text("SELECT key FROM idempotency_records WHERE tenant_id = :t"),
            {"t": str(tenant_a.id)},
        ).scalars()
    )
    assert {str(waiting), str(given_up)} <= keys
    assert not {str(finished), str(also_finished)} & keys


@pytest.mark.parametrize(
    ("setup", "refusal"),
    [
        (
            (
                "CREATE TABLE public.{role}_t (id int)",
                "ALTER TABLE public.{role}_t OWNER TO {role}",
            ),
            "owns 1",
        ),
        (("CREATE SCHEMA {role}_s AUTHORIZATION {role}",), "owns 1"),
        (
            (
                "CREATE ROLE {role}_owner NOLOGIN",
                "CREATE SCHEMA {role}_s AUTHORIZATION {role}_owner",
                "GRANT {role}_owner TO {role}",
            ),
            "owns 1",
        ),
        (("GRANT app_admin TO {role}",), "member of app_admin"),
        (("GRANT outbox_dispatcher TO {role}",), "member of outbox_dispatcher"),
    ],
    ids=["table", "schema", "through-a-role", "admin", "dispatcher"],
)
def test_an_owning_or_privileged_login_is_not_a_tenant_role(
    admin_session: Session, factories, setup, refusal
) -> None:
    """The application's own login is neither superuser nor BYPASSRLS, but it
    owns tables and schemas, which row security does not bind."""
    role = f"relay_login_{uuid.uuid4().hex[:10]}"
    admin_session.execute(text(f"CREATE ROLE {role} LOGIN NOBYPASSRLS NOSUPERUSER"))
    for statement in setup:
        admin_session.execute(text(statement.format(role=role)))
    admin_session.commit()
    engine = create_engine(_url_as(role), future=True)
    try:
        with pytest.raises(RelayStartupError, match=refusal):
            verify_database_roles(
                dispatcher_factory=factories[0],
                tenant_factory=sessionmaker(bind=engine),
            )
    finally:
        engine.dispose()
        for statement in (
            f"DROP SCHEMA IF EXISTS {role}_s",
            f"DROP TABLE IF EXISTS public.{role}_t",
            f"DROP ROLE {role}",
            f"DROP ROLE IF EXISTS {role}_owner",
        ):
            admin_session.execute(text(statement))
        admin_session.commit()


def _seed_old(admin_session: Session, tenant_id, event_type: str, *, days: int):
    eid = _seed(admin_session, tenant_id, event_type)
    admin_session.execute(
        text(
            "UPDATE outbox_events SET created_at = now() - make_interval(days => :d), "
            "available_at = now() - make_interval(days => :d) WHERE id = :id"
        ),
        {"d": days, "id": str(eid)},
    )
    admin_session.commit()
    return eid


def test_the_oldest_due_event_has_an_age(
    admin_session: Session, tenant_a, runtime, cleanup
) -> None:
    eid = _seed(admin_session, tenant_a.id, f"relay.age.{uuid.uuid4().hex}")
    admin_session.execute(
        text(
            # Written long ago and put off again just now, as a retry does.
            "UPDATE outbox_events SET created_at = now() - interval '90 seconds', "
            "available_at = now() + interval '1 hour', attempts = 1, "
            "last_error = 'OSError' WHERE id = :id"
        ),
        {"id": str(eid)},
    )
    admin_session.commit()

    assert oldest_pending_age(runtime, stop=threading.Event()) >= 89


def test_an_event_nobody_listens_to_has_no_age(
    admin_session: Session, tenant_a, runtime, cleanup, monkeypatch
) -> None:
    from dotmac_kernel import outbox_event_types

    unheard, heard = "relay.posted.made", "relay.cancelled.made"
    monkeypatch.setattr(
        outbox_event_types,
        "_active_registry",
        outbox_event_types.OutboxEventTypeRegistry(
            [("relay", unheard), ("relay", heard)]
        ),
    )
    _seed_old(admin_session, tenant_a.id, unheard, days=1)
    stop = threading.Event()

    assert oldest_pending_age(runtime, stop=stop, handled=(heard,)) == 0
    _seed_old(admin_session, tenant_a.id, heard, days=1)
    assert oldest_pending_age(runtime, stop=stop, handled=(heard,)) >= 86000


def test_the_tenant_login_closes_what_nobody_listens_to(
    admin_session: Session, tenant_a, runtime, cleanup, monkeypatch
) -> None:
    from dotmac_kernel import outbox_event_types

    unheard = "relay.posted.made"
    monkeypatch.setattr(
        outbox_event_types,
        "_active_registry",
        outbox_event_types.OutboxEventTypeRegistry([("relay", unheard)]),
    )
    monkeypatch.setattr(relay_process, "listener_types", lambda: frozenset({"a.b"}))
    eid = _seed_old(admin_session, tenant_a.id, unheard, days=2)

    closed = relay_process.close_unheard(
        runtime,
        SimpleNamespace(event_types=()),  # type: ignore[arg-type]
        stop=threading.Event(),
    )

    assert closed >= 1
    row = admin_session.execute(
        text("SELECT status, last_error FROM outbox_events WHERE id = :id"),
        {"id": str(eid)},
    ).one()
    assert tuple(row) == ("dead", "closed: nobody listens to this")


def test_a_job_worker_can_report_the_backlog(
    admin_session: Session, tenant_a, runtime, cleanup, monkeypatch
) -> None:
    # A declared test dependency: imported, so its absence fails and never skips.
    import prometheus_client  # noqa: F401

    # A worker installs the registry at start; no type is declared or claimed here.
    declared = SimpleNamespace(
        event_types=frozenset,
        claimed_event_types=frozenset,
        claimed_prefixes=frozenset,
    )
    monkeypatch.setattr(relay_process, "active_outbox_event_types", lambda: declared)
    events.enable_relay_metrics()
    eid = _seed(admin_session, tenant_a.id, f"relay.lost.{uuid.uuid4().hex}")
    admin_session.execute(
        text(
            "UPDATE outbox_events SET created_at = now() - interval '90 seconds' "
            "WHERE id = :id"
        ),
        {"id": str(eid)},
    )
    admin_session.commit()

    report_backlog(runtime, handled=("relay.other",))

    text_ = render()[0].decode()
    values = dict(
        line.rsplit(" ", 1) for line in text_.splitlines() if not line.startswith("#")
    )
    assert float(values['outbox_relay_parked_events{event_type="other"}']) >= 1
    assert float(values['outbox_relay_parked_total{event_type="other"}']) >= 1
    assert float(values["outbox_relay_oldest_pending_age_seconds"]) >= 89
