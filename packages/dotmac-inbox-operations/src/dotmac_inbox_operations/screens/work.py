"""Routing rules, a person's own availability and hand-overs, written by this
module's own commands; and the timed routing of what nobody holds."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_inbox import Status, conversations_seen
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_template_studio import (
    NoticeType,
    raise_notice,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inbox_operations import channel_choice
from dotmac_inbox_operations.contracts import (
    AcceptTransfer,
    CancelTransfer,
    ClaimConversation,
    CreateRoutingRule,
    DeclineTransfer,
    DispatchQueues,
    EndAgentSession,
    EscalateConversation,
    InboxOperationsError,
    OfflineDisposition,
    PresenceState,
    QueueEligibility,
    RequestTransfer,
    RouteConversation,
    SetAgentPresence,
)
from dotmac_inbox_operations.models import (
    ConversationAssignment,
    InboxAgentPresence,
    InboxQueue,
    InboxQueueEntry,
    InboxRoutingDecision,
    InboxRoutingRule,
)
from dotmac_inbox_operations.presence import set_agent_presence
from dotmac_inbox_operations.screens.assignment import staff
from dotmac_inbox_operations.screens.members import open_to
from dotmac_inbox_operations.screens.timers import (
    OFFLINE_GRACE,
    answer_within,
    present_for,
)
from dotmac_inbox_operations.service import (
    active_assignment,
    create_routing_rule,
    dispatch_queues_fairly,
    route_conversation,
)
from dotmac_inbox_operations.sessions import end_agent_session
from dotmac_inbox_operations.transfers import (
    accept_transfer,
    cancel_transfer,
    claim_conversation,
    decline_transfer,
    escalate_conversation,
    request_transfer,
)

REFUSED = T("inbox.refused.handover", "That is not possible now.")
ESCALATED = NoticeType(
    code="inbox_operations.escalated",
    label="Asked for help on a conversation",
    variables=("severity",),
    audiences=("asked",),
    outside=(),
    else_right="inbox.work",
    channels=("screen",),
    sample={"severity": "high"},
)


def _said(call: Any) -> Any:
    try:
        return call()
    except (InboxOperationsError, ValueError) as exc:
        raise ActionRefused(str(exc) or REFUSED) from exc


def rule_connection(db: Session, scope: Any, ids: Any, viewer: Any) -> dict[str, str]:
    """Which of these rules name a channel whose connection has ended."""
    live = channel_choice.offered(db, scope.tenant_id)
    return {
        str(rule_id): "" if code in live else "No connection: routes nothing"
        for rule_id, code in db.execute(
            sa.select(InboxRoutingRule.id, InboxRoutingRule.channel_code).where(
                InboxRoutingRule.tenant_id == scope.tenant_id,
                InboxRoutingRule.id.in_(ids),
            )
        )
    }


def create_rule(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    if str(values["channel"]) not in channel_choice.offered(ctx.db, ctx.tenant_id):
        raise ActionRefused(REFUSED)
    return _said(
        lambda: create_routing_rule(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateRoutingRule(
                UUID(str(values["queue"])),
                str(values["channel"]),
                int(values.get("priority") or 100),
            ),
        )
    ).id


def set_own_presence(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    me = str(ctx.actor.id)
    return _said(
        lambda: set_agent_presence(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=SetAgentPresence(
                me,
                PresenceState(values["to_state"]),
                int(values.get("assignment_capacity") or 0),
                ctx.now,
                me,
            ),
        )
    ).id


def _eligible(db: Session, tenant_id: UUID) -> tuple[str, ...]:
    return tuple(str(party_id) for party_id, _ in staff(db, tenant_id))


def ask_transfer(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return _said(
        lambda: request_transfer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=RequestTransfer(
                conversation_reference=str(values["conversation"]),
                to_agent_reference=str(values["to"]),
                reason=str(values["why"]),
                actor_reference=str(ctx.actor.id),
                requested_at=ctx.now,
                expires_at=ctx.now + answer_within(ctx.db, ctx.tenant_id),
                presence_fresh_after=ctx.now - present_for(ctx.db, ctx.tenant_id),
                eligible_agent_references=_eligible(ctx.db, ctx.tenant_id),
            ),
        )
    ).id


def accept(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _said(
        lambda: accept_transfer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=AcceptTransfer(
                record_id,
                str(ctx.actor.id),
                ctx.now,
                ctx.now - present_for(ctx.db, ctx.tenant_id),
                _eligible(ctx.db, ctx.tenant_id),
            ),
        )
    )


def decline(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _said(
        lambda: decline_transfer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=DeclineTransfer(
                record_id, str(ctx.actor.id), ctx.now, str(values["why"])
            ),
        )
    )


def cancel(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    _said(
        lambda: cancel_transfer(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CancelTransfer(
                record_id, str(ctx.actor.id), ctx.now, str(values["why"])
            ),
        )
    )


def route_new(db: Session, tenant_id: UUID, now: datetime, limit: int = 200) -> int:
    """Put open conversations nobody holds or routed into their team's queue, by
    the first rule for their channel. No rule: they stay where they are."""
    seen = conversations_seen(tenant_id).subquery()
    reference = sa.cast(seen.c.id, sa.String)
    taken = sa.union(
        *(
            sa.select(model.conversation_reference).where(model.tenant_id == tenant_id)
            for model in (
                ConversationAssignment,
                InboxQueueEntry,
                InboxRoutingDecision,
            )
        )
    ).subquery()
    routed_channels = (
        sa.select(InboxRoutingRule.channel_code)
        .join(
            InboxQueue,
            (InboxQueue.tenant_id == InboxRoutingRule.tenant_id)
            & (InboxQueue.id == InboxRoutingRule.queue_id),
        )
        .where(
            InboxRoutingRule.tenant_id == tenant_id,
            InboxRoutingRule.active.is_(True),
            InboxQueue.active.is_(True),
        )
    )
    rows = db.execute(
        sa.select(seen.c.id, seen.c.channel)
        .where(
            seen.c.status == Status.OPEN.value,
            sa.func.lower(seen.c.channel).in_(routed_channels),
            # a channel whose connection has ended routes nothing
            sa.func.lower(seen.c.channel).in_(
                list(channel_choice.offered(db, tenant_id))
            ),
            reference.not_in(sa.select(taken.c.conversation_reference)),
        )
        .limit(limit)
    ).all()
    for conversation_id, channel in rows:
        route_conversation(
            db,
            scope=TenantScope(tenant_id),
            command=RouteConversation(
                f"new:{conversation_id}", str(conversation_id), channel, now
            ),
        )
    return len(rows)


def dispatch(db: Session, tenant_id: UUID, now: datetime) -> int:
    """One promotion from each queue to somebody who is there and has room."""
    queues = db.scalars(
        sa.select(InboxQueue.id).where(
            InboxQueue.tenant_id == tenant_id, InboxQueue.active.is_(True)
        )
    ).all()
    people = _eligible(db, tenant_id)
    eligible = tuple(
        QueueEligibility(queue, members_)
        for queue in queues
        if (
            members_ := tuple(
                p for p in people if open_to(db, tenant_id, queue, UUID(p))
            )
        )
    )
    if not eligible:
        return 0
    return len(
        dispatch_queues_fairly(
            db,
            scope=TenantScope(tenant_id),
            command=DispatchQueues(
                eligible,
                now,
                now - present_for(db, tenant_id),
            ),
        )
    )


__all__ = [
    "accept",
    "ask_transfer",
    "cancel",
    "create_rule",
    "decline",
    "dispatch",
    "route_new",
    "set_own_presence",
]


_NOT_WAITING = T("inbox.refused.claim", "It is not waiting for anybody.")


def claim(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """Pull waiting work to oneself: from a queue that names this person, or
    one that names nobody."""
    me = str(ctx.actor.id)
    queues = tuple(
        queue
        for queue in ctx.db.scalars(
            select(InboxQueue.id).where(
                InboxQueue.tenant_id == ctx.tenant_id, InboxQueue.active.is_(True)
            )
        )
        if open_to(ctx.db, ctx.tenant_id, queue, ctx.actor.id)
    )
    if not queues or ctx.actor.id not in {i for i, _ in staff(ctx.db, ctx.tenant_id)}:
        raise ActionRefused(_NOT_WAITING)
    return _said(
        lambda: claim_conversation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=ClaimConversation(
                str(values["conversation"]),
                me,
                ctx.now,
                ctx.now - present_for(ctx.db, ctx.tenant_id),
                queues,
                me,
            ),
        )
    ).id


def escalate(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """Ask for help on a conversation: kept on its timeline, and the person named
    is told. Who it is with does not change."""
    to = str(values["to"])
    if to not in _eligible(ctx.db, ctx.tenant_id):
        raise ActionRefused(REFUSED)
    conversation = str(values["conversation"])
    asked = _said(
        lambda: escalate_conversation(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=EscalateConversation(
                conversation,
                str(values["urgency"]),
                str(values["why"]),
                str(ctx.actor.id),
                to,
                ctx.now,
                f"page:{record_id}",
            ),
        )
    )
    raise_notice(
        ctx.db,
        ctx.tenant_id,
        ESCALATED,
        key=f"escalated:{record_id}",
        values={"severity": str(values["urgency"])},
        audiences={"asked": [UUID(to)]},
        about=("conversation", UUID(conversation)),
        now=ctx.now,
    )
    return asked.request_id


def sign_off(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """Sign somebody off: nothing more is given to them now, and after the grace
    time what they hold goes back to its queue."""
    row = ctx.db.get(InboxAgentPresence, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(REFUSED)
    if row.agent_reference != str(ctx.actor.id) and not ctx.can(
        "inbox_operations.presence.manage"
    ):
        raise ActionRefused(REFUSED)
    minutes = int(resolve(ctx.db, OFFLINE_GRACE, tenant_id=ctx.tenant_id))
    _said(
        lambda: end_agent_session(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=EndAgentSession(
                row.agent_reference,
                ctx.now,
                OfflineDisposition.REQUEUE,
                minutes * 60,
                f"signed off by {ctx.actor.id}",
            ),
        )
    )


def unheld(ctx: ListContext, list_code: str, conversation_id: str) -> bool:
    """Whether nobody holds the conversation: what there is to claim."""
    return active_assignment(ctx.db, ctx.tenant_id, conversation_id) is None
