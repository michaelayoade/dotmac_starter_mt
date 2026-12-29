"""What refuses the end of a queue, naming what holds it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.lists import FieldError, FieldErrors, ListContext
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_inbox_operations.contracts import AssignmentStatus, QueueEntryStatus
from dotmac_inbox_operations.models import (
    ConversationAssignment,
    InboxQueue,
    InboxQueueEntry,
    InboxRoutingRule,
)

_WAITING = T("inbox.refused.queue_waiting", "Conversations still waiting here: {what}.")
_HELD = T("inbox.refused.queue_held", "Conversations held through it: {what}.")
_ROUTED = T("inbox.refused.queue_routed", "Routing rules still send here: {what}.")


def queue(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A queue is not taken out of use while anything still comes to it."""
    if values.get("active") is None or values.get("active"):
        return
    row = ctx.db.get(InboxQueue, record_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id or not row.active:
        return
    waiting = ctx.db.scalar(
        sa.select(sa.func.count(InboxQueueEntry.id)).where(
            InboxQueueEntry.tenant_id == ctx.tenant_id,
            InboxQueueEntry.queue_id == record_id,
            InboxQueueEntry.status == QueueEntryStatus.QUEUED,
        )
    )
    if waiting:
        raise FieldErrors({"active": FieldError(_WAITING, {"what": str(waiting)})})
    held = ctx.db.scalar(
        sa.select(sa.func.count(ConversationAssignment.id)).where(
            ConversationAssignment.tenant_id == ctx.tenant_id,
            ConversationAssignment.queue_id == record_id,
            ConversationAssignment.status == AssignmentStatus.ASSIGNED,
        )
    )
    if held:
        raise FieldErrors({"active": FieldError(_HELD, {"what": str(held)})})
    routed = ctx.db.scalars(
        sa.select(InboxRoutingRule.channel_code)
        .where(
            InboxRoutingRule.tenant_id == ctx.tenant_id,
            InboxRoutingRule.queue_id == record_id,
            InboxRoutingRule.active.is_(True),
        )
        .order_by(InboxRoutingRule.channel_code)
    ).all()
    if routed:
        raise FieldErrors({"active": FieldError(_ROUTED, {"what": ", ".join(routed)})})


__all__ = ["queue"]
