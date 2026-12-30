"""An outside system is connected and told of tickets: on the event and on the
hour, the telling stopped and started, one that failed seen in the list of
faults and tried again.

The outside system is the stand-in connector; no call leaves.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from types import SimpleNamespace
from uuid import UUID

import pytest
from dotmac_integration import (
    connections,
    flows,
    jobs,
    lifecycle,
    record_telling,
    tasks,
)
from dotmac_integration.conformance import FakePlugin, fake_manifest
from dotmac_integration.discovery import ConnectorRegistry
from dotmac_integration.models import (
    TenantOutsideFault,
    TenantRecordSend,
    TenantRecordSubscription,
)
from dotmac_integration.planes import bindings, deliveries
from dotmac_integration.retry import Outcome, OutcomeStatus
from dotmac_integration.task_args import SendArgs
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.journey import Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SUPPORT

RIGHTS = SUPPORT | {
    "integration.record_subscription.read",
    "integration.record_subscription.change",
    "integration.outside_fault.read",
    "integration.outside_fault.change",
}


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _outside(status: OutcomeStatus) -> ConnectorRegistry:
    manifest = fake_manifest(
        connector_key=record_telling.CONNECTOR_KEY, capabilities=(record_telling.TELL,)
    )
    plugin = FakePlugin(manifest_=manifest, outcome=Outcome(status=status))
    return ConnectorRegistry((plugin,))


def _scheduled_pass(cast: Cast, held: Held) -> None:
    """Gap 75. Code: integration/jobs.py clear_organisation_held_calls, the
    organisation's scheduled pass, which hands waiting sends to their target
    (record_telling.tell_waiting); scheduled reads are flows with an interval
    (integration/flows.py, tasks.tick)."""
    declared = flows.declared_flows()
    assert declared, "no module declares a flow"
    assert "interval_seconds" in flows.FLOW_SETTINGS
    cast.run_job("integration", "organisation_held_call_clearing")
    with cast.staff("administrator", frozenset()) as ctx:
        target = ctx.db.get(TenantRecordSubscription, UUID(held.ids["told"]))
        assert target.stopped_at is None, "the pass stopped the target"


@pytest.mark.journey("E84", "J79")
def test_an_outside_system_is_told_of_records(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    registry = _outside(OutcomeStatus.SUCCEEDED)
    failing = _outside(OutcomeStatus.TERMINAL)
    with cast.staff("administrator", RIGHTS) as ctx:
        me = ctx.actor.id
        connection = connections.save(
            ctx.db,
            tenant_id=ctx.tenant_id,
            registry=registry,
            connection_id=None,
            connector_key=record_telling.CONNECTOR_KEY,
            name=f"Made-up system {held.run[:8]}",
            given={},
            allowed_range="",
            passwords={},
            actor_party_id=me,
            reaches="real",
        )
        lifecycle.enable(ctx.db, connection, registry=registry, actor=ctx.actor_id)
        bound = bindings(ctx.tenant_id)
        for row in ctx.db.scalars(
            select(bound).where(bound.installation_id == connection.id)
        ):
            lifecycle.set_binding_enabled(
                ctx.db,
                connection,
                row,
                registry=registry,
                enabled=True,
                actor=ctx.actor_id,
            )
        for name, event, hours in (("told", "made", ""), ("hourly", "schedule", "1")):
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "record_subscription",
                given={
                    "to": str(connection.id),
                    "of": "ticket",
                    "on_event": event,
                    "every_hours": hours,
                    "to_state": "",
                },
            )
    for step in ("stop", "start"):
        with cast.staff("administrator", RIGHTS) as ctx:
            act(ctx, held, f"{key}:{step}", "told", "record_subscription", step)
    _scheduled_pass(cast, held)

    def session():  # type: ignore[no-untyped-def]
        return tenant_session(cast.engine, cast.organisation)

    def ticket(name: str) -> None:
        with cast.staff("agent", SUPPORT) as ctx:
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "ticket",
                given={"title": f"Made-up {name}", "description": "The line is down"},
            )

    def worker(outside: ConnectorRegistry, expected: int) -> None:
        """The minute job, then the worker's turn for what it queued."""

        def installed() -> ConnectorRegistry:
            return outside

        with (
            planted(jobs, "connector_registry", installed),
            planted(tasks, "connector_registry", installed),
        ):
            cast.run_job("integration", "organisation_held_call_clearing")
            with session() as db:
                held_ = deliveries(cast.organisation)
                waiting: list[UUID] = list(
                    db.scalars(
                        select(held_.id).where(
                            held_.tenant_id == cast.organisation,
                            held_.state.in_(("pending", "retryable")),
                        )
                    )
                )
            assert len(waiting) == expected, waiting
            sessions = SimpleNamespace(transaction=session)
            context = SimpleNamespace(tenant_id=cast.organisation)
            for delivery_id in waiting:
                tasks.send(sessions, SendArgs(delivery_id=delivery_id), context)
            # the next pass takes in how they ended
            cast.run_job("integration", "organisation_held_call_clearing")

    def sends() -> list[str]:
        with session() as db:
            return sorted(
                str(status)
                for status in db.scalars(
                    select(TenantRecordSend.status).where(
                        TenantRecordSend.tenant_id == cast.organisation
                    )
                )
            )

    # on the event, and the same ticket found on the hour
    ticket("first")
    worker(registry, 2)
    assert sends() == ["delivered", "delivered"], sends()

    # one the outside system turns down: seen, then tried again
    with cast.staff("administrator", RIGHTS) as ctx:
        act(ctx, held, f"{key}:stop-hourly", "hourly", "record_subscription", "stop")
    ticket("second")
    worker(failing, 1)
    assert "failed" in sends(), sends()
    with cast.staff("administrator", RIGHTS) as ctx:
        (fault,) = ctx.db.scalars(
            select(TenantOutsideFault.id).where(
                TenantOutsideFault.tenant_id == ctx.tenant_id,
                TenantOutsideFault.retry_id.is_not(None),
            )
        ).all()
        carry_out(ctx, TenantOutsideFault, "again", fault, key=f"{key}:again")
    worker(registry, 1)
    with session() as db:
        held_ = deliveries(cast.organisation)
        states = {
            str(state)
            for state in db.scalars(
                select(held_.state).where(held_.tenant_id == cast.organisation)
            )
        }
    assert states == {"delivered"}, states
