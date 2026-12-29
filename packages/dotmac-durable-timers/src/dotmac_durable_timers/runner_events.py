"""A platform event read as a claimed event of the ``PLATFORM`` scope."""

from __future__ import annotations

from dotmac_kernel.messaging.platform_relay import ClaimedPlatformEvent
from dotmac_kernel.messaging.relay import ClaimedEvent

from dotmac_durable_timers.planes import PLATFORM


def as_claimed(event: ClaimedPlatformEvent) -> ClaimedEvent:
    return ClaimedEvent(
        id=event.id,
        tenant_id=PLATFORM,
        event_type=event.event_type,
        payload=event.payload,
        attempts=event.attempts,
        correlation_id=event.correlation_id,
    )


__all__ = ["as_claimed"]
