"""`messaging.handlers`: registration refusals and per-handler completion (SQLite).

Claiming, leases and dead-lettering are proven on PostgreSQL
(`tests/test_outbox_relay_process_pg.py`).
"""

from __future__ import annotations

import uuid
from collections.abc import Generator

import pytest
from dotmac_kernel.delivery import DeliveryDeferred, DeliveryTerminal
from dotmac_kernel.idempotency_models import IdempotencyRecord
from dotmac_kernel.messaging.handlers import (
    EventHandler,
    EventHandlerRegistrationError,
    EventHandlerRegistry,
    HandlerFailed,
    HandlerTransport,
)
from dotmac_kernel.messaging.relay import ClaimedEvent
from dotmac_kernel.models import Tenant
from dotmac_kernel.testing import create_test_engine
from sqlalchemy.orm import Session


def _noop(event, db) -> None:
    pass


#: Advisory keys "held by another delivery" in the SQLite stand-in.
_BUSY: set[str] = set()


@pytest.fixture
def session() -> Generator[Session, None, None]:
    engine = create_test_engine(tables=[Tenant.__table__, IdempotencyRecord.__table__])
    raw = engine.raw_connection()
    create = raw.driver_connection.create_function
    create("set_config", 3, lambda n, v, local: v)
    create("hashtextextended", 2, lambda value, seed: value)
    create("pg_try_advisory_xact_lock", 1, lambda key: key not in _BUSY)
    _BUSY.clear()
    raw.close()
    with Session(engine) as db:
        yield db
    engine.dispose()


def _event(event_type: str = "thing.happened") -> ClaimedEvent:
    return ClaimedEvent(
        id=uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        event_type=event_type,
        payload={},
        attempts=0,
        correlation_id=None,
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (EventHandler("a", _noop), EventHandler("a", _noop)),
        (EventHandler("a", _noop, manages_transaction=True), EventHandler("b", _noop)),
        (EventHandler("a", _noop), EventHandler("b", _noop, manages_transaction=True)),
    ],
)
def test_ambiguous_registrations_are_refused(first, second) -> None:
    registry = EventHandlerRegistry()
    registry.register("thing.happened", first)
    with pytest.raises(EventHandlerRegistrationError):
        registry.register("thing.happened", second)


def test_a_failing_handler_does_not_block_or_repeat_the_others(
    session: Session,
) -> None:
    calls: list[str] = []
    broken = [True]

    def failing(event, db) -> None:
        calls.append("first")
        if broken[0]:
            raise RuntimeError("payload text that must not be stored")

    registry = EventHandlerRegistry()
    registry.register("thing.happened", EventHandler("first", failing))
    registry.register(
        "thing.happened", EventHandler("second", lambda e, d: calls.append("second"))
    )
    transport = HandlerTransport(registry)
    event = _event()

    with pytest.raises(HandlerFailed) as caught:
        transport.deliver(event, session)
    assert str(caught.value) == "first: RuntimeError"
    assert calls == ["first", "second"]

    broken[0] = False
    transport.deliver(event, session)
    transport.deliver(event, session)
    assert calls == ["first", "second", "first"]


def test_a_terminal_verdict_outranks_a_failure_which_outranks_a_deferral(
    session: Session,
) -> None:
    def raising(error):
        def handle(event, db):
            raise error

        return handle

    registry = EventHandlerRegistry()
    registry.register("t", EventHandler("hold", raising(DeliveryDeferred("gate"))))
    registry.register("t", EventHandler("bad", raising(KeyError("x"))))
    with pytest.raises(HandlerFailed):
        HandlerTransport(registry).deliver(_event("t"), session)
    registry.register("t", EventHandler("stop", raising(DeliveryTerminal("no"))))
    with pytest.raises(DeliveryTerminal):
        HandlerTransport(registry).deliver(_event("t"), session)


def test_a_handler_running_elsewhere_is_not_started_again(session: Session) -> None:
    calls: list[str] = []
    registry = EventHandlerRegistry()
    registry.register("t", EventHandler("h", lambda e, d: calls.append("h")))
    transport = HandlerTransport(registry)
    event = _event("t")
    _BUSY.add(f"outbox:h:{event.id}")

    with pytest.raises(DeliveryDeferred):
        transport.deliver(event, session)
    assert calls == []
    assert transport.completion_state(event, session) == "running"
    _BUSY.clear()
    assert transport.completion_state(event, session) == "incomplete"
    transport.deliver(event, session)
    _BUSY.add(f"outbox:h:{event.id}")
    assert transport.completion_state(event, session) == "completed"


def test_a_self_committing_handler_that_returned_is_recorded(session: Session) -> None:
    calls: list[str] = []
    registry = EventHandlerRegistry()
    registry.register(
        "t",
        EventHandler(
            "own",
            lambda e, d: calls.append("run"),
            dead_letter=lambda e, d: calls.append("dead"),
            manages_transaction=True,
        ),
    )
    transport = HandlerTransport(registry)
    event = _event("t")

    transport.deliver(event, session)
    transport.deliver(event, session)
    assert transport.completion_state(event, session) == "completed"
    transport.dead_letter(event, session)
    assert calls == ["run"]
    assert registry.completion_scopes == ("outbox:own",)


def test_dead_letter_skips_handlers_that_completed(session: Session) -> None:
    told: list[str] = []

    def failing(event, db) -> None:
        raise RuntimeError

    registry = EventHandlerRegistry()
    registry.register(
        "t", EventHandler("ok", _noop, dead_letter=lambda e, d: told.append("ok"))
    )
    registry.register(
        "t",
        EventHandler("bad", failing, dead_letter=lambda e, d: told.append("bad")),
    )
    transport = HandlerTransport(registry)
    event = _event("t")
    with pytest.raises(HandlerFailed):
        transport.deliver(event, session)
    transport.dead_letter(event, session)
    assert told == ["bad"]
