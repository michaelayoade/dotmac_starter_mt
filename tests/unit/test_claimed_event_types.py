"""A module declares the event types its own consumer claims."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from dotmac_kernel import outbox_event_types
from dotmac_kernel.messaging import relay_process
from dotmac_kernel.messaging.handlers import EventHandler, EventHandlerRegistry
from dotmac_kernel.modules import ModuleManifest, ModuleRegistryError
from dotmac_kernel.outbox_event_types import (
    DuplicateOutboxEventTypeError,
    OutboxEventTypeRegistry,
    install_outbox_event_types,
)

KIND = "invented.thing_due.v1"
TIMER = "durable_timers.job_due.v1"


@pytest.fixture(autouse=True)
def _restore_vocabulary(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(outbox_event_types, "_active_registry", None)
    yield


def _module(code: str = "invented", *, claims: tuple[str, ...] = (), kind: str = KIND):
    return ModuleManifest(
        code=code,
        version="1.0.0",
        outbox_event_types=(kind,),
        claimed_event_types=claims,
    )


def _handlers(kind: str) -> EventHandlerRegistry:
    registry = EventHandlerRegistry()
    registry.register(kind, EventHandler("h", lambda event, db: None))
    return registry


@pytest.mark.parametrize("kind", [KIND, TIMER])
def test_without_a_declaration_nothing_is_reserved(kind: str) -> None:
    install_outbox_event_types(
        OutboxEventTypeRegistry.from_manifests([_module(kind=kind)])
    )
    relay_process.refuse_claimed_handler_types(_handlers(kind))


def test_a_claimed_type_cannot_have_a_relay_handler() -> None:
    install_outbox_event_types(
        OutboxEventTypeRegistry.from_manifests([_module(claims=(KIND,))])
    )
    with pytest.raises(relay_process.RelayStartupError) as refused:
        relay_process.refuse_claimed_handler_types(_handlers(KIND))
    assert f"{KIND} (claimed by module invented)" in str(refused.value)


def test_a_second_claimer_is_refused() -> None:
    with pytest.raises(DuplicateOutboxEventTypeError):
        OutboxEventTypeRegistry.from_manifests(
            [_module(claims=(KIND,)), _module("other", claims=(KIND,))]
        )


def test_a_module_claims_only_types_it_declares() -> None:
    with pytest.raises(ModuleRegistryError, match="claims event types"):
        ModuleManifest(code="invented", version="1.0.0", claimed_event_types=(KIND,))


def test_durable_timers_keeps_its_own_jobs() -> None:
    from dotmac_durable_timers.manifest import module

    install_outbox_event_types(OutboxEventTypeRegistry.from_manifests([module]))
    with pytest.raises(relay_process.RelayStartupError, match="durable_timers"):
        relay_process.refuse_claimed_handler_types(_handlers(TIMER))


FAMILY = "invented.due."


def _family(code: str = "invented", prefix: str = FAMILY, **kwargs: object):
    return ModuleManifest(
        code=code,
        version="1.0.0",
        claimed_event_prefixes=(prefix,),
        **kwargs,  # type: ignore[arg-type]
    )


def test_a_claimed_prefix_declares_and_claims_the_whole_family() -> None:
    vocabulary = OutboxEventTypeRegistry.from_manifests([_family()])
    install_outbox_event_types(vocabulary)
    vocabulary.require("invented.due.any_lane.v1")
    assert vocabulary.claimant("invented.due.any_lane.v1") == "invented"
    assert vocabulary.claimant("invented.other.v1") is None
    with pytest.raises(relay_process.RelayStartupError, match="claimed by module"):
        relay_process.refuse_claimed_handler_types(_handlers("invented.due.x.v1"))


@pytest.mark.parametrize("prefix", ["other.due.", "invented.due", "invented", ""])
def test_a_prefix_lies_under_the_module_code_and_ends_with_a_dot(prefix: str) -> None:
    with pytest.raises(ModuleRegistryError, match="own code"):
        _family(prefix=prefix)


def test_another_module_cannot_declare_inside_a_claimed_family() -> None:
    with pytest.raises(DuplicateOutboxEventTypeError, match="claimed by"):
        OutboxEventTypeRegistry.from_manifests(
            [_family(), _module("other", kind="invented.due.mine.v1")]
        )


def test_durable_timers_claims_its_family() -> None:
    from dotmac_durable_timers.manifest import module

    vocabulary = OutboxEventTypeRegistry.from_manifests([module])
    for kind in (TIMER, "durable_timers.task_due.bulk.v1"):
        assert vocabulary.claimant(kind) == "durable_timers"
