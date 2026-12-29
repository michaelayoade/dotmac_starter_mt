"""Timed words about waiting: the holder is reminded of a reply that is due, and
somebody waiting in a queue may be told their place. Both are off at the start."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_inbox import (
    conversations_seen,
    last_said,
    locked_conversation,
    said_already,
    send_reply,
    why_not,
)
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_template_studio import (
    NoticeType,
    raise_notice,
)
from sqlalchemy.orm import Session

from dotmac_inbox_operations.contracts import AssignmentStatus, QueueEntryStatus
from dotmac_inbox_operations.models import ConversationAssignment, InboxQueueEntry

DOMAIN = SettingDomain("inbox_operations")
_BATCH: Final = 200


def _number(key: str, default: int, label: str, top: int) -> SettingSpec[Any]:
    return SettingSpec(
        domain=DOMAIN,
        key=key,
        value_type=SettingValueType("integer"),
        default=default,
        min_value=0,
        max_value=top,
        label=label,
    )


REMIND_AFTER: Final = _number(
    "reply_reminder_minutes", 0, "Remind the holder after minutes (0: never)", 10080
)
PRESENT_HOURS: Final = _number(
    "presence_hours", 12, "Hours a chosen availability counts", 168
)
ANSWER_MINUTES: Final = _number(
    "handover_minutes", 30, "Minutes a hand-over waits for its answer", 10080
)
TELL_PLACE: Final[SettingSpec[Any]] = SettingSpec(
    domain=DOMAIN,
    key="queue_notice",
    value_type=SettingValueType("boolean"),
    default=False,
    label="Tell somebody waiting their place in the queue",
)
PLACE_TEXT: Final[SettingSpec[Any]] = SettingSpec(
    domain=DOMAIN,
    key="queue_notice_text",
    value_type=SettingValueType("string"),
    default="You are number {place} in the queue.",
    label="What they are told ({place} is the number)",
)
SPECS: Final = (REMIND_AFTER, PRESENT_HOURS, ANSWER_MINUTES, TELL_PLACE, PLACE_TEXT)
register_specs(list(SPECS))


def present_for(db: Session, tenant_id: UUID) -> timedelta:
    return timedelta(hours=int(resolve(db, PRESENT_HOURS, tenant_id=tenant_id)))


def answer_within(db: Session, tenant_id: UUID) -> timedelta:
    return timedelta(minutes=int(resolve(db, ANSWER_MINUTES, tenant_id=tenant_id)))


def _still_waiting(db: Session, tenant_id: UUID, key: str) -> str | None:
    conversation_id, message_id = (UUID(part) for part in key.split(":")[1:3])
    last = last_said(tenant_id)
    newest = db.scalar(
        sa.select(last.c.id).where(
            last.c.conversation_id == conversation_id, last.c.place == 1
        )
    )
    return None if newest == message_id else "answered"


REPLY_DUE: Final = NoticeType(
    code="inbox_operations.reply_due",
    label="A reply is waited for",
    variables=("subject",),
    audiences=("holder",),
    outside=(),
    else_right="inbox.work",
    channels=("screen",),
    still_valid=_still_waiting,
    must_check=True,
    sample={"subject": "No connection"},
)
REPLY_DUE_TEXT: Final = MessageText(
    REPLY_DUE.code,
    "A reply is waited for",
    "A reply is waited for: {subject}",
    "screen",
)


HANDED_BACK: Final = NoticeType(
    code="inbox_operations.handed_back",
    label="Conversations went back to their queue",
    variables=("number",),
    audiences=("person",),
    outside=(),
    channels=("screen",),
    sample={"number": "3"},
)
HANDED_BACK_TEXT: Final = MessageText(
    HANDED_BACK.code,
    "Conversations went back to their queue",
    "Conversations back in a queue: {number}",
    "screen",
)


def tell_handed_back(
    db: Session, tenant_id: UUID, numbers: Mapping[UUID, int], now: datetime
) -> None:
    """One message a person with the number: who held them, and who is in the
    queues now."""
    for person, number in numbers.items():
        raise_notice(
            db,
            tenant_id,
            HANDED_BACK,
            key=f"handed_back:{person}:{now.isoformat()}",
            values={"number": number},
            audiences={"person": [person]},
            now=now,
        )


def remind(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Once for each unanswered message, to whoever holds the conversation."""
    minutes = int(resolve(db, REMIND_AFTER, tenant_id=tenant_id))
    if not minutes:
        return 0
    last = last_said(tenant_id)
    seen = conversations_seen(tenant_id).subquery()
    rows = db.execute(
        sa.select(
            seen.c.id,
            seen.c.subject,
            last.c.id,
            ConversationAssignment.agent_reference,
        )
        .join(last, last.c.conversation_id == seen.c.id)
        .join(
            ConversationAssignment,
            (ConversationAssignment.tenant_id == seen.c.tenant_id)
            & (
                ConversationAssignment.conversation_reference
                == sa.cast(seen.c.id, sa.String)
            ),
        )
        .where(
            seen.c.status == "open",
            seen.c.muted.is_(False),
            ConversationAssignment.status == AssignmentStatus.ASSIGNED,
            last.c.place == 1,
            last.c.direction == "inbound",
            last.c.occurred_at <= now - timedelta(minutes=minutes),
        )
        .order_by(last.c.occurred_at.desc())
        .limit(_BATCH)
    ).all()
    told = 0
    for conversation_id, subject, message_id, holder in rows:
        told += raise_notice(
            db,
            tenant_id,
            REPLY_DUE,
            key=f"reply:{conversation_id}:{message_id}",
            values={"subject": subject or "-"},
            audiences={"holder": [UUID(holder)]},
            now=now,
        )
    return told


def tell_places(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Once for each wait: the place in the queue, as a reply in the
    conversation. A channel that cannot be answered now is passed over."""
    if not resolve(db, TELL_PLACE, tenant_id=tenant_id):
        return 0
    text = str(resolve(db, PLACE_TEXT, tenant_id=tenant_id) or "")
    waiting = db.execute(
        sa.select(
            InboxQueueEntry.id,
            InboxQueueEntry.conversation_reference,
            sa.func.row_number()
            .over(
                partition_by=InboxQueueEntry.queue_id,
                order_by=(InboxQueueEntry.entered_at, InboxQueueEntry.id),
            )
            .label("place"),
        ).where(
            InboxQueueEntry.tenant_id == tenant_id,
            InboxQueueEntry.status == QueueEntryStatus.QUEUED,
        )
    ).all()
    told = 0
    for entry_id, reference, place in waiting[:_BATCH]:
        row = locked_conversation(db, tenant_id, UUID(reference))
        ref = f"queue:{entry_id}"
        if row is None or not text:
            continue
        if said_already(db, tenant_id, row, ref):
            continue
        if why_not(db, tenant_id, row, now):
            continue
        send_reply(
            db,
            tenant_id,
            row,
            text.replace("{place}", str(place)),
            ref=ref,
            author=None,
            at=now,
        )
        told += 1
    return told


OFFLINE_GRACE: Final = _number(
    "offline_grace_minutes", 15, "Keep a signed-off person's work (minutes)", 1440
)
register_specs([OFFLINE_GRACE])
