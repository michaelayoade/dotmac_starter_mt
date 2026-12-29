"""An escalation's events onto the kernel's outbox, in the caller's save: the
port for an application with no bus of its own."""

from __future__ import annotations

from dotmac_kernel.cache import TenantScope
from sqlalchemy.orm import Session

from dotmac_operational_escalations.ports import EscalationNotice


class OutboxEvents:
    def emit(self, db: Session, scope: TenantScope, event: EscalationNotice) -> None:
        # imported here: the outbox builds an engine when it is imported
        from dotmac_kernel.messaging.outbox import enqueue_event

        enqueue_event(
            db,
            tenant_id=scope.tenant_id,
            event_type=event.event_type,
            payload=dict(event.payload),
        )


__all__ = ["OutboxEvents"]
