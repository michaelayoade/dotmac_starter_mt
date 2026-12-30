"""A small default for the reference application: the kernel's outbox.

An application with its own events writes its own port and never imports this
file. The module's service does not import it either.
"""

from __future__ import annotations

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging import enqueue_event
from sqlalchemy.orm import Session

from dotmac_response_obligations.ports import ObligationEvent


class KernelEvents:
    def emit(self, db: Session, scope: TenantScope, event: ObligationEvent) -> None:
        enqueue_event(
            db,
            tenant_id=scope.tenant_id,
            event_type=event.event_type,
            payload=dict(event.payload),
        )


__all__ = ["KernelEvents"]
