"""Each saved change of a subscription's status or causes is said once, as
``subscriptions.contract.status.v1``. Whatever road made the change."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.messaging.outbox import enqueue_event
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from dotmac_subscriptions.models import SubscriptionContract

STATUS_EVENT: Final = "subscriptions.contract.status.v1"
_PENDING = "subscriptions.status_said"


@event.listens_for(Session, "before_flush")
def _note(session: Session, context: object, instances: object) -> None:
    for row in (*session.new, *session.dirty):
        if not isinstance(row, SubscriptionContract):
            continue
        state = inspect(row)
        if row not in session.new and not any(
            state.attrs[name].history.has_changes() for name in ("status", "causes")
        ):
            continue
        row.event_version = (row.event_version or 0) + 1
        session.info.setdefault(_PENDING, {})[row] = None


@event.listens_for(Session, "before_commit")
def _say(session: Session) -> None:
    session.flush()
    for row in session.info.pop(_PENDING, {}):
        if not inspect(row).persistent:
            continue  # its save was taken back
        enqueue_event(
            session,
            tenant_id=row.tenant_id,
            event_type=STATUS_EVENT,
            payload={
                "contract_id": str(row.id),
                "status": str(getattr(row.status, "value", row.status)),
                "causes": (row.causes or "").split(),
                "version": row.event_version,
            },
        )


__all__ = ["STATUS_EVENT"]
