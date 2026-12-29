"""Transactional outbox write side (kernel WS3).

`enqueue_event` inserts an `OutboxEvent` into the CALLER's session/transaction,
so the event is persisted if and only if that transaction commits — the atomic
guarantee that a state change and its "please deliver this" record can never
diverge. Delivery is a separate concern: a relay (WS3 slice 2) drains `pending`
rows out-of-band, which is the named reconciler for the side effect.

Follows the kernel transaction-authority rule: RECEIVES a `Session`, never builds
one; does `add`/`flush`, never `commit`.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from uuid import UUID

from sqlalchemy.orm import Session

from dotmac_kernel.config import settings
from dotmac_kernel.messaging.models import (
    OutboxEvent,
    OutboxStatus,
    PlatformOutboxEvent,
)
from dotmac_kernel.outbox_event_types import (
    active_outbox_event_types,
    is_declared_outbox_event_type,
)

logger = logging.getLogger("dotmac_kernel.messaging.outbox")


def _check_declared(event_type: str) -> None:
    """Refuse an undeclared type when `outbox_strict_event_types` is on (a
    process with no installed vocabulary is refused too); otherwise warn."""
    declared = is_declared_outbox_event_type(event_type)
    if declared:
        return
    if settings.outbox_strict_event_types:
        active_outbox_event_types().require(event_type)
    elif declared is False:
        logger.warning("outbox event type %r is not declared", event_type)


def enqueue_event(
    db: Session,
    *,
    tenant_id: UUID,
    event_type: str,
    payload: Mapping[str, object] | None = None,
    correlation_id: str | None = None,
) -> OutboxEvent:
    """Enqueue a `pending` outbox event in the caller's transaction. The event
    commits atomically with whatever state change the caller is making, and is
    delivered later by the relay. Returns the flushed `OutboxEvent`."""
    _check_declared(event_type)
    event = OutboxEvent(
        tenant_id=tenant_id,
        event_type=event_type,
        payload=dict(payload or {}),
        status=OutboxStatus.PENDING.value,
        attempts=0,
        correlation_id=correlation_id,
    )
    db.add(event)
    db.flush()
    return event


def enqueue_platform_event(
    db: Session,
    *,
    event_type: str,
    payload: Mapping[str, object] | None = None,
    correlation_id: str | None = None,
) -> PlatformOutboxEvent:
    """Enqueue a `pending` PLATFORM outbox event in the caller's platform
    transaction. Like `enqueue_event` but tenant-free: the control-plane fact
    commits atomically with the platform state change it accompanies (e.g. a
    contract transition) and is delivered later by the platform relay. RECEIVES
    a `Session`, only `add`/`flush` — never commits (transaction-authority)."""
    _check_declared(event_type)
    event = PlatformOutboxEvent(
        event_type=event_type,
        payload=dict(payload or {}),
        status=OutboxStatus.PENDING.value,
        attempts=0,
        correlation_id=correlation_id,
    )
    db.add(event)
    db.flush()
    return event


__all__ = ["enqueue_event", "enqueue_platform_event"]
