"""The relay's work, done in a walk: every waiting event of one type is handed
to the handler that listens for it. Written new, not run."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from dotmac_kernel.messaging.models import OutboxEvent
from sqlalchemy import select

from tests.scenarios.people import Cast


def relay(cast: Cast, event_type: str, handler: Callable[[Any, Any], None]) -> None:
    with cast.staff("relay", frozenset()) as ctx:
        for event in ctx.db.scalars(
            select(OutboxEvent).where(OutboxEvent.event_type == event_type)
        ).all():
            handler(event, ctx.db)
