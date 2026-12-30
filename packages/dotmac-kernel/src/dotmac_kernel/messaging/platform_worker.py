"""Platform outbox relay worker (WS3 platform relay) — the separate polling process.

The platform peer of `messaging.worker`. It drains `platform_outbox_events` with the
same **strict separation of connections**, adapted to the platform plane:

- the **dispatcher** connection (role `platform_outbox_dispatcher`) only ever calls
  the claim/settle functions — it has EXECUTE on those two functions and NOTHING
  else, so it can never read a business table;
- **delivery** uses a SEPARATELY created **`platform_api`** session — the same
  identity a `process_once_platform` consumer runs under. There is NO tenant
  context to restore (platform events are tenant-free), so unlike the tenant
  worker this never sets `app.current_tenant`.

Delivery goes through a `PlatformDeliveryTransport` (a Protocol — the concrete
transport is product-supplied); `LoggingPlatformTransport` is a trivial reference.
Guarantees **at-least-once** with one active claim per lease; consumers dedupe via
`process_once_platform` keyed on the event id.

Transaction-authority contract: this module NEVER constructs an engine or a
sessionmaker — it RECEIVES session factories (a dispatcher factory + a platform_api
factory) and a transport. The runnable entrypoint (`scripts/run_platform_relay.py`)
builds the engines and installs signal handlers.

Submodule-only: `from dotmac_kernel.messaging.platform_worker import ...`.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from typing import Protocol

from sqlalchemy.orm import Session

from dotmac_kernel.delivery import DeliveryTerminal
from dotmac_kernel.messaging.platform_relay import (
    ClaimedPlatformEvent,
    claim_platform_batch,
    claim_platform_batch_by_type,
    record_failure,
    record_success,
)
from dotmac_kernel.messaging.relay import (
    RelayPolicy,
    failure_dead_letters,
)

logger = logging.getLogger("dotmac_kernel.messaging.platform_worker")

SessionFactory = Callable[[], Session]


class PlatformDeliveryTransport(Protocol):
    """Delivers one platform outbox event to its destination. Raises on failure
    (the worker then backs off / dead-letters). `platform_db` is a `platform_api`
    session — a consumer typically runs `process_once_platform` on it to apply the
    event idempotently."""

    def deliver(self, event: ClaimedPlatformEvent, platform_db: Session) -> None: ...


class LoggingPlatformTransport:
    """A reference transport: logs the event and succeeds. For the lab/tests; real
    deployments supply their own (in-process consumer, HTTP webhook, bus, …)."""

    def deliver(self, event: ClaimedPlatformEvent, platform_db: Session) -> None:
        logger.info("platform relay delivered %s (%s)", event.id, event.event_type)


def _deliver_one(
    *,
    dispatcher_db: Session,
    platform_session_factory: SessionFactory,
    transport: PlatformDeliveryTransport,
    event: ClaimedPlatformEvent,
    worker_id: str,
    policy: RelayPolicy,
) -> None:
    # A FRESH platform_api connection for the consumer — never the dispatcher
    # connection (which has no table privilege at all).
    platform_db = platform_session_factory()
    delivered = False
    try:
        transport.deliver(event, platform_db)
        platform_db.commit()
        delivered = True
    except Exception as exc:  # any delivery failure retries / dead-letters
        platform_db.rollback()
        logger.warning("platform relay delivery failed for %s: %r", event.id, exc)
        # One that says it can never work is dead at once.
        terminal = isinstance(exc, DeliveryTerminal)
        attempts = policy.max_attempts - 1 if terminal else event.attempts
        told = getattr(transport, "dead_letter", None)
        if told is not None and failure_dead_letters(attempts, policy):
            # Recorded first: a row marked dead is never looked at again.
            try:
                told(event, platform_db)
                platform_db.commit()
            except Exception as failure:
                platform_db.rollback()
                logger.error(
                    "platform relay could not mark %s dead (%s); "
                    "leaving the lease to expire",
                    event.id,
                    type(failure).__name__,
                )
                return
        record_failure(
            dispatcher_db,
            event_id=event.id,
            worker_id=worker_id,
            attempts=attempts,
            # said as the tenant relay says it: nobody may try it again blindly
            error=f"terminal: {exc!r}" if terminal else repr(exc),
            policy=policy,
        )
        dispatcher_db.commit()
    finally:
        platform_db.close()

    if delivered:
        record_success(
            dispatcher_db,
            event_id=event.id,
            worker_id=worker_id,
            attempts=event.attempts,
        )
        dispatcher_db.commit()


def run_once(
    *,
    dispatcher_db: Session,
    platform_session_factory: SessionFactory,
    transport: PlatformDeliveryTransport,
    worker_id: str,
    policy: RelayPolicy = RelayPolicy(),
) -> int:
    """Claim one batch and deliver each event. Returns the number claimed."""
    return _deliver_batch(
        claim_platform_batch(dispatcher_db, worker_id=worker_id, policy=policy),
        dispatcher_db=dispatcher_db,
        platform_session_factory=platform_session_factory,
        transport=transport,
        worker_id=worker_id,
        policy=policy,
    )


def run_once_by_type(
    *,
    dispatcher_db: Session,
    platform_session_factory: SessionFactory,
    transport: PlatformDeliveryTransport,
    worker_id: str,
    event_types: Sequence[str],
    policy: RelayPolicy = RelayPolicy(),
) -> int:
    """Claim one batch of ONLY the named event types and deliver each event.
    ``event_types`` is required and non-empty, as on the organisations' side.
    Prerequisite ``platform_outbox_typed_claim.v1``."""
    return _deliver_batch(
        claim_platform_batch_by_type(
            dispatcher_db,
            worker_id=worker_id,
            event_types=event_types,
            policy=policy,
        ),
        dispatcher_db=dispatcher_db,
        platform_session_factory=platform_session_factory,
        transport=transport,
        worker_id=worker_id,
        policy=policy,
    )


def _deliver_batch(
    claimed: Sequence[ClaimedPlatformEvent],
    *,
    dispatcher_db: Session,
    platform_session_factory: SessionFactory,
    transport: PlatformDeliveryTransport,
    worker_id: str,
    policy: RelayPolicy,
) -> int:
    dispatcher_db.commit()  # make the lease durable before delivering
    for event in claimed:
        _deliver_one(
            dispatcher_db=dispatcher_db,
            platform_session_factory=platform_session_factory,
            transport=transport,
            event=event,
            worker_id=worker_id,
            policy=policy,
        )
    return len(claimed)


def run_forever(
    *,
    dispatcher_session_factory: SessionFactory,
    platform_session_factory: SessionFactory,
    transport: PlatformDeliveryTransport,
    worker_id: str,
    stop: threading.Event,
    policy: RelayPolicy = RelayPolicy(),
    poll_interval: float = 1.0,
) -> None:
    """Poll until `stop` is set (clean shutdown). Each iteration uses a fresh
    dispatcher session; an idle poll (nothing claimed) sleeps interruptibly."""
    logger.info("platform relay worker %s starting", worker_id)
    while not stop.is_set():
        dispatcher_db = dispatcher_session_factory()
        try:
            claimed = run_once(
                dispatcher_db=dispatcher_db,
                platform_session_factory=platform_session_factory,
                transport=transport,
                worker_id=worker_id,
                policy=policy,
            )
        finally:
            dispatcher_db.close()
        if claimed == 0:
            stop.wait(poll_interval)  # interruptible idle sleep
    logger.info("platform relay worker %s stopped", worker_id)


__all__ = [
    "LoggingPlatformTransport",
    "PlatformDeliveryTransport",
    "SessionFactory",
    "run_forever",
    "run_once",
    "run_once_by_type",
]
