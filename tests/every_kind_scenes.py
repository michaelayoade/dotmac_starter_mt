"""One example of each relationship only its module can show.

An action (a step that runs another module's command), an event and a flow from
another application. Every other one of these is a case that fails with "no
scene" until its module writes it. Written, not yet run.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, date, datetime
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import dotmac_accounting.totals_flow as totals_flow
import dotmac_durable_timers
import pytest
from dotmac_accounting.models import JournalEntry
from dotmac_compliance_reporting import calendar, service
from dotmac_compliance_reporting.models import DutyPeriod
from dotmac_inventory import store_request_port
from dotmac_kernel import asked_actions
from dotmac_kernel.contributions import ContributionRegistry, install_contributions
from dotmac_kernel.list_action import run_action
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.messaging.relay import ClaimedEvent
from dotmac_kernel.messaging.relay_process import handlers_of
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World, rights_of_kind
from dotmac_kernel.testing.relationship_conformance import Scene, add_scene
from dotmac_procurement.models import PurchaseRequisition
from sqlalchemy import func, select

from tests import scenes_subscriptions

_EVENT = "people.employee.hired.v1"


def _count(world: World, rights: frozenset[str], query: Any) -> int:
    with world.context(world.organisation, rights) as ctx:
        return ctx.db.scalar(select(func.count()).select_from(query.subquery()))


def _failing(*args: Any, **kwargs: Any) -> Any:
    raise ActionRefused("made to fail")


# -- an action ---------------------------------------------------------------
def _action(manifests: Sequence[Any]) -> Scene:
    """What a material request is short of becomes a purchase request."""

    def rights() -> frozenset[str]:
        return rights_of_kind(samples.resource_of_kind("material_request")) | (
            rights_of_kind(samples.resource_of_kind("purchase_request"))
        )

    def press(world: World, record_id: str, code: str, key: str) -> None:
        spec = samples.resource_of_kind("material_request").kind.declared.spec
        with world.context(world.organisation, rights()) as ctx:
            version = spec.version.read(ctx, record_id)
            run_action(ctx, spec, code, record_id, {}, version, key=key)

    def start(world: World) -> str:
        with world.context(world.organisation, rights()) as ctx:
            item = samples.resource_of_kind("material_request")
            record_id = samples.make_record(ctx, item)
        for code in ("submit", "approve"):
            press(world, record_id, code, f"kit:{uuid.uuid4().hex}")
        return record_id

    def happen(world: World, record_id: str, key: str) -> str:
        press(world, record_id, "ask_to_buy", key)
        return record_id

    def effects(world: World, record_id: str) -> int:
        found = select(PurchaseRequisition.id).where(
            PurchaseRequisition.material_request_id == UUID(record_id)
        )
        return _count(world, rights(), found)

    @contextmanager
    def breaks() -> Iterator[None]:
        with planted(asked_actions, "_make", _failing):
            yield

    @contextmanager
    def off() -> Iterator[None]:
        registry = ContributionRegistry(manifests)
        install_contributions(registry, frozenset({"procurement"}))
        try:
            yield
        finally:
            install_contributions(registry)

    return Scene(start, happen, effects, breaks, off=off)


# -- an event ----------------------------------------------------------------
def _event(manifests: Sequence[Any]) -> Scene:
    """A person hired starts the duties counted from that day. ``deliver`` is
    the relay's part: the handlers of the modules that are on, tried again
    until they succeed."""
    pending: list[ClaimedEvent] = []
    disabled: set[str] = set()
    rights: frozenset[str] = frozenset()

    def start(world: World) -> set[str]:
        pending.clear()
        with world.context(world.organisation, rights) as ctx:
            actor = UUID(ctx.actor_id)
            duty = service.create_obligation(
                ctx.db,
                tenant_id=ctx.tenant_id,
                code=f"kit-{uuid.uuid4().hex[:12]}",
                jurisdiction="Kit",
                title="Register the new person",
            )
            calendar.set_calendar(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor_id=actor,
                duty_id=duty.id,
                rhythm="event",
                starts_on=date(2026, 1, 1),
                responsible_party_id=None,
                event_word="employee_hired",
            )
            calendar.set_term(
                ctx.db,
                tenant_id=ctx.tenant_id,
                actor_id=actor,
                duty_id=duty.id,
                applies_from=date(2026, 1, 1),
                rate_basis_points=None,
                today=date(2026, 1, 1),
                event_days=5,
            )
        #: the people this run has said were hired
        return set()

    def happen(world: World, people: set[str], key: str) -> str:
        # the same key is the same event, told again
        person = str(uuid.uuid5(uuid.NAMESPACE_URL, key))
        people.add(person)
        pending.append(
            ClaimedEvent(
                id=uuid.uuid5(uuid.NAMESPACE_OID, key),
                tenant_id=world.organisation,
                event_type=_EVENT,
                payload={"employee_id": person, "start_date": "2026-03-02"},
                attempts=0,
                correlation_id=None,
            )
        )
        return person

    def deliver(world: World, people: set[str]) -> None:
        declared = ModuleRegistry(manifests).event_handlers(frozenset(disabled))
        registry = handlers_of(SimpleNamespace(), declared)
        for event in list(pending):
            try:
                with world.context(world.organisation, rights) as ctx:
                    for handler in registry.handlers_for(event.event_type):
                        handler.handle(event, ctx.db)
            except ActionRefused:
                continue  # it waits, as in the relay
            if registry.handlers_for(event.event_type):
                pending.remove(event)

    def effects(world: World, people: set[str]) -> int:
        found = select(DutyPeriod.id).where(DutyPeriod.subject.in_(people or {""}))
        return _count(world, rights, found)

    @contextmanager
    def breaks() -> Iterator[None]:
        with planted(calendar, "record_event", _failing):
            yield

    @contextmanager
    def off() -> Iterator[None]:
        disabled.add("compliance_reporting")
        try:
            yield
        finally:
            disabled.clear()

    return Scene(start, happen, effects, breaks, deliver=deliver, off=off)


# -- a flow from another application ----------------------------------------
def _application(manifests: Sequence[Any]) -> Scene:
    """Another application's daily total is booked here. ``happen`` is the
    integrator handing the record to the flow that is in force; ``deliver`` is
    the queued task."""
    queued: list[Any] = []
    disabled: set[str] = set()
    rights: frozenset[str] = frozenset()

    def start(world: World) -> None:
        queued.clear()

    def happen(world: World, state: None, key: str) -> str:
        said = str(uuid.uuid5(uuid.NAMESPACE_URL, key))
        total = {
            # the same key is the same total, so one document
            "number": uuid.uuid5(uuid.NAMESPACE_OID, key).int % 1_000_000_000,
            "owner": "billing",
            "day": datetime.now(UTC).date().isoformat(),
            "currency": "NGN",
            "rate": None,
            "lines": [
                ["role:receivable", "10", "0", [], []],
                ["role:revenue", "0", "10", [], [["revenue_class", "kit"]]],
            ],
        }
        record = SimpleNamespace(
            tenant_id=world.organisation,
            installation_id=uuid.uuid5(uuid.NAMESPACE_URL, "kit-connection"),
            payload={"id": said, "record": total},
        )
        flows = ContributionRegistry(manifests).entries(
            "integration.flows", frozenset(disabled)
        )
        for flow in flows:
            if flow.code != "daily_totals":
                continue
            with (
                world.context(world.organisation, rights) as ctx,
                planted(
                    dotmac_durable_timers,
                    "enqueue_task",
                    lambda db, **kwargs: queued.append(kwargs["args"]),
                ),
            ):
                flow.apply(ctx.db, record)
        return said

    def deliver(world: World, state: None) -> None:
        for args in list(queued):
            try:
                with (
                    world.context(world.organisation, rights) as ctx,
                    planted(totals_flow, "running_job", lambda: "kit-job"),
                ):
                    totals_flow.book_total(
                        ctx.db, args, SimpleNamespace(tenant_id=ctx.tenant_id)
                    )
            except ActionRefused:
                continue  # the job runner tries again
            queued.remove(args)

    def effects(world: World, state: None) -> int:
        return _count(world, rights, select(JournalEntry.id))

    @contextmanager
    def breaks() -> Iterator[None]:
        with planted(totals_flow, "book_daily_total", _failing):
            yield

    @contextmanager
    def off() -> Iterator[None]:
        disabled.update({"accounting"})
        try:
            yield
        finally:
            disabled.clear()

    return Scene(start, happen, effects, breaks, deliver=deliver, off=off)


@contextmanager
def answered(code: str) -> Iterator[None]:
    """For the cases of a request to another application's store: some
    application's answers are read, so asking is offered. It asks to buy in its
    own words, which needs no list of their stock. For that kind only: walks
    import the kit and keep the real question."""
    if code != "inventory.store_request":
        yield
        return
    with (
        planted(store_request_port, "answering", lambda db, tenant_id: {"made_up_erp"}),
        pytest.MonkeyPatch.context() as given,
    ):
        given.setitem(samples._OWN, "store_request", lambda ctx, n: {"asks_for": "buy"})
        given.setitem(
            samples._OWN,
            "store_request_line",
            lambda ctx, n: {"item_row": "", "words": "Made-up pole", "unit": "each"},
        )
        yield


def register(manifests: Sequence[Any]) -> None:
    # each id in one literal: the register reads it from this text
    add_scene(
        "action:inventory.material_request.ask_to_buy>procurement.purchase_request.create",
        _action(manifests),
    )
    add_scene(
        "event:compliance_reporting.handler.compliance_reporting.employee_hired>people.employee.hired.v1",
        _event(manifests),
    )
    add_scene(
        "application:accounting.flows.daily_totals>integration",
        _application(manifests),
    )
    scenes_subscriptions.register(manifests)
