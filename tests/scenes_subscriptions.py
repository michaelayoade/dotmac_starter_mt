"""The three words of sales that subscriptions acts on.

A sold plan line starts a subscription or is kept with why not; a cancelled line
or order marks it, and a word of a sale arriving later starts nothing. ``happen``
and ``deliver`` are the relay's part: the handlers of the modules that are on,
tried again until they succeed. The plan is a stand-in with no price, so the line
is kept with why: the money of starting one is the module's own tests. Written,
not yet run.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any
from uuid import UUID

from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.messaging.relay import ClaimedEvent
from dotmac_kernel.messaging.relay_process import handlers_of
from dotmac_kernel.modules import ModuleRegistry
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from dotmac_kernel.testing.relationship_conformance import Scene, add_scene
from dotmac_subscriptions import sold
from dotmac_subscriptions.models import SubscriptionSoldLine
from sqlalchemy import select

_RIGHTS: frozenset[str] = frozenset()


def _failing(*args: Any, **kwargs: Any) -> Any:
    raise ActionRefused("made to fail")


def _plan_without_price(*args: Any) -> Any:
    return SimpleNamespace(id=uuid.uuid4(), name="Kit plan", is_add_on=False)


def _scene(
    manifests: Sequence[Any],
    event_type: str,
    payload: Callable[[str], dict[str, object]],
    prepare: Callable[[Any, dict[str, object]], None],
    seen: Callable[[SubscriptionSoldLine], bool],
) -> Scene:
    """``payload(key)``: the same key says the same thing. ``prepare`` makes
    what the word is about. ``seen``: the lines that show it was acted on."""
    pending: list[ClaimedEvent] = []
    disabled: set[str] = set()

    def start(world: World) -> set[UUID]:
        pending.clear()
        return set()  # the lines this run has spoken of

    def happen(world: World, lines: set[UUID], key: str) -> str:
        said = payload(key)
        line = UUID(str(said.get("line_id") or uuid.uuid5(uuid.NAMESPACE_URL, key)))
        if line not in lines:
            with world.context(world.organisation, _RIGHTS) as ctx:
                prepare(ctx, {**said, "line_id": str(line)})
        lines.add(line)
        pending.append(
            ClaimedEvent(
                id=uuid.uuid5(uuid.NAMESPACE_OID, key),
                tenant_id=world.organisation,
                event_type=event_type,
                payload=said,
                attempts=0,
                correlation_id=None,
            )
        )
        return str(line)

    def deliver(world: World, lines: set[UUID]) -> None:
        declared = ModuleRegistry(manifests).event_handlers(frozenset(disabled))
        registry = handlers_of(SimpleNamespace(), declared)
        for event in list(pending):
            handlers = registry.handlers_for(event.event_type)
            try:
                with (
                    world.context(world.organisation, _RIGHTS) as ctx,
                    planted(sold, "_plan", _plan_without_price),
                ):
                    for handler in handlers:
                        handler.handle(event, ctx.db)
            except ActionRefused:
                continue  # it waits, as in the relay
            if handlers:
                pending.remove(event)

    def effects(world: World, lines: set[UUID]) -> int:
        with world.context(world.organisation, _RIGHTS) as ctx:
            found = ctx.db.scalars(
                select(SubscriptionSoldLine).where(
                    SubscriptionSoldLine.line_id.in_(lines)
                )
            ).all()
            return sum(1 for row in found if seen(row))

    @contextmanager
    def breaks() -> Iterator[None]:
        # every one of the three reads the line's row
        with (
            planted(sold, "_held", _failing),
            planted(sold, "select", _failing),
        ):
            yield

    @contextmanager
    def off() -> Iterator[None]:
        disabled.add("subscriptions")
        try:
            yield
        finally:
            disabled.clear()

    return Scene(start, happen, effects, breaks, deliver=deliver, off=off)


def _order(key: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_X500, key))


def _line(key: str) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, key))


def _sale(key: str) -> dict[str, object]:
    return {
        "order_id": _order(key),
        "line_id": _line(key),
        "line_kind": next(iter(sold._RECURRING)),
        "catalogue_ref": "kit",
        "customer_id": str(uuid.uuid5(uuid.NAMESPACE_DNS, key)),
        "currency": "NGN",
    }


def _cancelled_line(key: str) -> dict[str, object]:
    return {"order_id": _order(key), "line_id": _line(key)}


def _cancelled_order(key: str) -> dict[str, object]:
    return {"order_id": _order(key)}


def _nothing(ctx: Any, said: dict[str, object]) -> None:
    pass


def _a_held_line(ctx: Any, said: dict[str, object]) -> None:
    ctx.db.add(
        SubscriptionSoldLine(
            tenant_id=ctx.tenant_id,
            line_id=UUID(str(said["line_id"])),
            order_id=UUID(str(said["order_id"])),
            payload={},
        )
    )
    ctx.db.flush()


def register(manifests: Sequence[Any]) -> None:
    add_scene(
        "event:subscriptions.handler.subscriptions.line_sold>sales.order_line.sold.v1",
        _scene(manifests, sold.LINE_SOLD, _sale, _nothing, lambda r: bool(r.why)),
    )
    add_scene(
        "event:subscriptions.handler.subscriptions.line_cancelled>sales.order_line.cancelled.v1",
        _scene(
            manifests,
            sold.LINE_CANCELLED,
            _cancelled_line,
            _nothing,
            lambda r: r.cancelled,
        ),
    )
    add_scene(
        "event:subscriptions.handler.subscriptions.order_cancelled>sales.order.cancelled.v1",
        _scene(
            manifests,
            sold.ORDER_CANCELLED,
            _cancelled_order,
            _a_held_line,
            lambda r: r.cancelled,
        ),
    )
