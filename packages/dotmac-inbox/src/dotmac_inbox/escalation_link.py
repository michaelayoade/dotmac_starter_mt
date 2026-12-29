"""The hook for an app with Escalations: silence raises the administrator's
policy for conversations and trigger ``silence``. With no active policy nothing
is raised. Only this file knows escalations; the app calls `install`."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.display import company_zone
from dotmac_kernel.modules import ModuleManifest
from dotmac_operational_escalations.cases import Case, install_cases
from dotmac_operational_escalations.contracts import EscalationEvent
from dotmac_operational_escalations.definitions import raised_by_events
from dotmac_operational_escalations.service import (
    cancel_for_subject,
    raise_for_event,
)
from sqlalchemy.orm import Session

from dotmac_inbox import facts, silence
from dotmac_inbox.lifecycle import Status
from dotmac_inbox.models import Conversation

SUBJECT = "conversation"
TRIGGER = "silence"


def _warn(
    db: Session, tenant_id: UUID, conversation_id: UUID, key: str, now: datetime
) -> None:
    raise_for_event(
        db,
        scope=TenantScope(tenant_id),
        event=EscalationEvent(
            subject_type=SUBJECT,
            subject_reference=str(conversation_id),
            trigger=TRIGGER,
            event_key=key,
            at=now,
        ),
    )


def _settle(
    db: Session, tenant_id: UUID, conversation_id: UUID, reason: str, now: datetime
) -> None:
    cancel_for_subject(
        db,
        scope=TenantScope(tenant_id),
        subject_type=SUBJECT,
        subject_reference=str(conversation_id),
        at=now,
        reason=reason,
        trigger=TRIGGER,
    )


def _case(db: Session, tenant_id: UUID, reference: str) -> Case | None:
    """A reply cancels the escalation; a resolved conversation is said not to be
    open all the same, so nothing is told of it. A conversation has no number:
    it is named by its channel and when it began."""
    conversation = db.get(Conversation, UUID(reference))
    if conversation is None or conversation.tenant_id != tenant_id:
        return None
    holder, persons, teams = facts.who_of(db, tenant_id, conversation.id)
    began = conversation.first_message_at or conversation.created_at
    if began.tzinfo is None:
        began = began.replace(tzinfo=UTC)
    began = began.astimezone(company_zone(db, tenant_id))
    named = conversation.channel.replace("_", " ")
    if "chat" not in named:
        named += " chat"
    return Case(
        number=f"{named} of {began:%d %b %H:%M}",
        open=conversation.status != Status.RESOLVED.value,
        people=(holder,) if holder else (),
        team_people=persons,
        leaders=tuple(("workforce.team_lead", team) for team in teams),
    )


def install() -> None:
    silence.install_warning(_warn, _settle)
    install_cases(SUBJECT, _case)
    raised_by_events(SUBJECT, TRIGGER)


#: Composed only where the inbox and escalations are both there; `install` wires it.
module = ModuleManifest(
    code="inbox_escalations",
    version="0.1.0",
    joins=("inbox", "operational_escalations"),
    effects=("none",),
)

__all__ = ["SUBJECT", "TRIGGER", "install", "module"]
