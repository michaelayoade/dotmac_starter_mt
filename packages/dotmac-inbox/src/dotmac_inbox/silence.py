"""A warning when somebody outside has written and nobody has answered.

The wait is a setting in hours, counted in working hours by a company calendar
(a setting names it). Who is warned is the escalations module's
(`escalation_link`); without it nothing is checked.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.settings_models import SettingDomain, SettingValueType
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from dotmac_kernel.work_calendar import calendar_for
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Direction,
    Status,
)
from dotmac_inbox.models import Conversation
from dotmac_inbox.queries import last_said

_BATCH = 200

DOMAIN = SettingDomain("inbox")
HOURS: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="silence_warning_hours",
    value_type=SettingValueType("integer"),
    default=4,
    min_value=0,
    max_value=720,
    label="Warn after hours without an answer",
    description="0 switches the warning off.",
)
CALENDAR: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="silence_calendar",
    value_type=SettingValueType("string"),
    default="",
    label="Calendar the hours are counted by",
    description="Empty: the company calendar. always: every hour counts.",
)
CLOSE_AFTER: SettingSpec[Any] = SettingSpec(
    domain=DOMAIN,
    key="close_silent_hours",
    value_type=SettingValueType("integer"),
    default=0,
    min_value=0,
    max_value=8760,
    label="Resolve after hours without their answer",
    description="0 leaves it open.",
)
register_specs([HOURS, CALENDAR, CLOSE_AFTER])

#: ``(db, tenant_id, conversation_id, event_key, now)``
Warn = Callable[[Session, UUID, UUID, str, datetime], None]
#: ``(db, tenant_id, conversation_id, reason, now)``
Settle = Callable[[Session, UUID, UUID, str, datetime], None]
_warning: list[tuple[Warn, Settle]] = []


def install_warning(warn: Warn, settle: Settle) -> None:
    _warning[:] = [(warn, settle)]


def settle(
    db: Session, tenant_id: UUID, conversation_id: UUID, reason: str, now: datetime
) -> None:
    """Answered or finished: an open warning is closed."""
    if _warning:
        _warning[0][1](db, tenant_id, conversation_id, reason, now)


def _waited(db: Session, tenant_id: UUID, since: datetime, now: datetime) -> float:
    """Working hours since, by the calendar the setting names."""
    if since.tzinfo is None:
        since = since.replace(tzinfo=UTC)
    code = str(resolve(db, CALENDAR, tenant_id=tenant_id) or "").strip()
    return calendar_for(db, tenant_id, code).hours_between(since, now)


def silent(
    db: Session, tenant_id: UUID, now: datetime, only: UUID | None = None
) -> list[UUID]:
    """Open conversations where we had the last word and they have said nothing
    for as long as the setting says. The job resolves them by the conversation's
    own action; their next message opens a new one or opens this one again, as
    any message to a resolved one does."""
    hours = int(resolve(db, CLOSE_AFTER, tenant_id=tenant_id))
    if not hours:
        return []
    last = last_said(tenant_id)
    statement = (
        sa.select(Conversation.id)
        .join(last, last.c.conversation_id == Conversation.id)
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.status == Status.OPEN.value,
            last.c.place == 1,
            last.c.direction == Direction.OUTBOUND.value,
            last.c.occurred_at <= now - timedelta(hours=hours),
        )
        .limit(_BATCH)
    )
    if only is not None:
        statement = statement.where(Conversation.id == only)
    return list(db.scalars(statement).all())


def check_silence(db: Session, tenant_id: UUID, now: datetime) -> int:
    """Warn about each open conversation whose last word is theirs and too old.
    Asked again for the same message the escalation is not raised twice."""
    hours = int(resolve(db, HOURS, tenant_id=tenant_id))
    if not hours or not _warning:
        return 0
    said = last_said(tenant_id)
    waiting = db.execute(
        sa.select(said.c.conversation_id, said.c.id, said.c.occurred_at)
        .join(Conversation, Conversation.id == said.c.conversation_id)
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.status == Status.OPEN.value,
            Conversation.muted.is_(False),
            said.c.place == 1,
            said.c.direction == Direction.INBOUND.value,
            # working hours are never more than clock hours
            said.c.occurred_at <= now - timedelta(hours=hours),
        )
        .order_by(said.c.occurred_at.desc())
        .limit(_BATCH)
    ).all()
    warned = 0
    for conversation_id, message_id, since in waiting:
        if _waited(db, tenant_id, since, now) < hours:
            continue
        _warning[0][0](db, tenant_id, conversation_id, f"silence:{message_id}", now)
        warned += 1
    return warned


def warn_silent(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """The job, one organisation at a time."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    with sessions.transaction() as db:
        warned = check_silence(db, tenant_id, datetime.now(UTC))
    return JobOutcome(counters={"warned": warned})


__all__ = [
    "CALENDAR",
    "DOMAIN",
    "HOURS",
    "check_silence",
    "install_warning",
    "settle",
    "warn_silent",
]
