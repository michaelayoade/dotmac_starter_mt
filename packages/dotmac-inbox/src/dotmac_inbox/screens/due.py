"""The inbox's timed work: snoozed conversations wake, replies go at their time,
and the files of received messages are fetched.

The fetch asks the integrator with no transaction open; what comes back is
stored by the one road for files from outsiders, which takes the type from the
bytes and refuses what it may not keep."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

import sqlalchemy as sa
from dotmac_files import StorageNotInstalled, UnsafeFile, upload_provider
from dotmac_files import receive as keep
from dotmac_kernel.app_keys import outside_paused
from dotmac_kernel.audit_record import running_job
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.jobs import JobOutcome
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Status,
    facts,
)
from dotmac_inbox.models import Conversation, LaterReply, MessageAttachment
from dotmac_inbox.screens import commands, ports
from dotmac_inbox.screens.definitions import LaterStatus
from dotmac_inbox.screens.record_files import RECEIVED_FILES, RECORD_TYPE
from dotmac_inbox.silence import settle, silent

logger = logging.getLogger(__name__)

_BATCH = 100
#: How often a file the provider can't give just now is asked for again.
MAX_ATTEMPTS = 10


def snoozed(db: Session, tenant_id: UUID, now: datetime) -> list[UUID]:
    """The snoozed conversations whose time has come."""
    return list(
        db.scalars(
            sa.select(Conversation.id)
            .where(
                Conversation.tenant_id == tenant_id,
                Conversation.status == Status.SNOOZED.value,
                Conversation.snoozed_until <= now,
            )
            .limit(_BATCH)
        ).all()
    )


def move_by_job(
    sessions: Any, tenant_id: UUID, ids: Sequence[UUID], code: str, now: datetime
) -> int:
    """The conversation's own action, pressed by this job: one save each, and
    one that moved in the meantime stays."""
    job = running_job()
    if job is None:
        raise RuntimeError("this is started by the job runner only")
    done = 0
    for conversation_id in ids:
        try:
            with sessions.transaction() as db:
                ctx = ListContext(
                    db,
                    tenant_id,
                    None,
                    job,
                    now,
                    permissions=frozenset(),
                    audience=STAFF,
                )
                carry_out(
                    ctx,
                    Conversation,
                    code,
                    conversation_id,
                    key=Key("job", f"{code}:{conversation_id}:{now.isoformat()}"),
                )
                if code == "resolve":
                    settle(db, tenant_id, conversation_id, Status.RESOLVED.value, now)
            done += 1
        except Exception:
            logger.exception("conversation not moved: %s", conversation_id)
    return done


def _settled(
    db: Session, tenant_id: UUID, now: datetime, row: LaterReply, code: str
) -> None:
    """Nobody pressed: its time came. The waiting reply's own step."""
    job = running_job()
    if job is None:
        raise RuntimeError("this is started by the job runner only")
    ctx = ListContext(
        db,
        tenant_id,
        None,
        job,
        now,
        permissions=frozenset(),
        audience=STAFF,
    )
    carry_out(ctx, LaterReply, code, row.id, key=Key("job", f"{code}:{row.id}"))


def send_due(db: Session, tenant_id: UUID, now: datetime) -> int:
    rows = db.scalars(
        sa.select(LaterReply)
        .where(
            LaterReply.tenant_id == tenant_id,
            LaterReply.status == LaterStatus.WAITING.value,
            LaterReply.send_at <= now,
        )
        .order_by(LaterReply.send_at)
        .limit(_BATCH)
        .with_for_update(skip_locked=True)
    ).all()
    sent = 0
    for row in rows:
        conversation = db.get(Conversation, row.conversation_id, with_for_update=True)
        assert conversation is not None
        refused = (
            "resolved"
            if conversation.status == Status.RESOLVED.value
            else commands.why_not(db, tenant_id, conversation, now)
        )
        if refused:
            row.problem = str(commands.REFUSED[refused].default)[:120]
            _settled(db, tenant_id, now, row, "not_sent")
            continue
        commands.send_reply(
            db,
            tenant_id,
            conversation,
            row.body,
            ref=f"later:{row.id}",
            author=row.author_id,
            at=now,
        )
        _settled(db, tenant_id, now, row, "sent")
        sent += 1
    db.flush()
    return sent


def fetch_one(sessions: Any, tenant_id: UUID, attachment_id: UUID) -> str:
    """One file: fetched, then kept or said why not."""
    port = ports.channel_port()
    if port is None:  # it waits until a channel is connected
        return "waiting"
    with sessions.transaction() as db:
        if outside_paused(db):  # it waits, and no try is counted
            return "waiting"
        row = db.get(MessageAttachment, attachment_id)
        if row is None or row.status != "waiting":
            return "gone"
        installation_id, reference = row.installation_id, dict(row.reference)
        message_id = row.message_id
        limit = RECEIVED_FILES.use.max_bytes_ceiling
    content, refused = b"", ""
    try:
        content = port.fetch(sessions, tenant_id, installation_id, reference, limit)
    except ports.ChannelRefused as exc:
        refused = exc.code
    with sessions.transaction() as db:
        row = db.get(MessageAttachment, attachment_id, with_for_update=True)
        if row is None or row.status != "waiting":
            return "gone"
        row.attempts += 1
        if not refused:
            scope = TenantScope(tenant_id)
            try:
                keep(
                    db,
                    provider=upload_provider(db, scope=scope),
                    scope=scope,
                    kind=RECEIVED_FILES,
                    record_type=RECORD_TYPE,
                    record_id=message_id,
                    # no account sent it: one sender for each message
                    sender_id=uuid5(NAMESPACE_URL, f"inbox-file:{message_id}"),
                    chunks=(content,),
                    theirs=lambda _lock: None,
                    now=datetime.now(UTC),
                )
            except StorageNotInstalled:
                refused = "unavailable"
            except UnsafeFile:
                refused = "not_accepted"
        again = refused == "unavailable" and row.attempts < MAX_ATTEMPTS
        row.status = "waiting" if again else "refused" if refused else "kept"
        row.code = refused
        return row.status


def run_job(sessions: Any, scope: object, context: Any) -> JobOutcome:
    """One organisation at a time."""
    tenant_id = context.tenant_id
    if tenant_id is None:
        raise ValueError("an organisation's job without its organisation")
    now = datetime.now(UTC)
    with sessions.transaction() as db:
        asleep = snoozed(db, tenant_id, now)
    woken = move_by_job(sessions, tenant_id, asleep, "reopen", now)
    with sessions.transaction() as db:
        sent = send_due(db, tenant_id, now)
    with sessions.transaction() as db:
        quiet = silent(db, tenant_id, now)
    closed = move_by_job(sessions, tenant_id, quiet, "resolve", now)
    with sessions.transaction() as db:
        # a send that gave up is tried again within days
        answers = facts.count_sent(db, tenant_id, now - timedelta(days=7))
    with sessions.transaction() as db:
        waiting = db.scalars(
            sa.select(MessageAttachment.id)
            .where(
                MessageAttachment.tenant_id == tenant_id,
                MessageAttachment.status == "waiting",
            )
            .order_by(MessageAttachment.attempts, MessageAttachment.created_at)
            .limit(20)
        ).all()
    kept = 0
    for attachment_id in waiting:
        try:
            kept += fetch_one(sessions, tenant_id, attachment_id) == "kept"
        except Exception:
            logger.exception("attachment not fetched: %s", attachment_id)
    return JobOutcome(
        counters={
            "woken": woken,
            "sent": sent,
            "files": kept,
            "closed": closed,
            "answers": answers,
        }
    )


__all__ = ["run_job", "send_due", "snoozed"]
