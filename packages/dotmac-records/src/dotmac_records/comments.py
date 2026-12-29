"""Comments on records: written, changed for a short time, never lost.

A change or a removal keeps the earlier text in ``record_comment_revisions``.
No function commits or rolls back.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_comments import (
    Comment,
    CommentRefused,
    CommentsRoad,
    install_record_comments,
)
from dotmac_kernel.record_files import closes_marks
from dotmac_kernel.setting_value_types import SettingValueType
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import SettingSpec, register_specs, resolve
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from dotmac_records import mentions
from dotmac_records.models import (
    RecordComment,
    RecordCommentRevision,
    RecordMention,
)

SETTINGS_DOMAIN = SettingDomain("records")
MAX_BODY = 4000
HIDDEN_ACTION = "records.comment.hidden"
WITHDRAWN_ACTION = "records.comment.mark_withdrawn"

OFF_KINDS: SettingSpec[str] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="comments_off",
    value_type=SettingValueType.string,
    default="",
    label="Kinds of record without comments",
)
EDIT_MINUTES: SettingSpec[int] = SettingSpec(
    domain=SETTINGS_DOMAIN,
    key="comment_edit_minutes",
    value_type=SettingValueType.integer,
    default=15,
    min_value=0,
    max_value=1440,
    label="Minutes a person may change their own comment",
)
register_specs([OFF_KINDS, EDIT_MINUTES])


def _on(ctx: ListContext, kind: str) -> bool:
    off = resolve(ctx.db, OFF_KINDS, tenant_id=ctx.tenant_id)
    return kind not in {part.strip() for part in off.split(",")}


def _window(ctx: ListContext) -> timedelta:
    return timedelta(minutes=resolve(ctx.db, EDIT_MINUTES, tenant_id=ctx.tenant_id))


def _own(ctx: ListContext, row: RecordComment, window: timedelta) -> bool:
    return str(row.written_by) == ctx.actor_id and ctx.now - row.written_at <= window


def _listed(
    ctx: ListContext, kind: str, record_id: UUID, audience: str
) -> Sequence[Comment]:
    if not _on(ctx, kind):
        return []
    query = (
        select(RecordComment)
        .where(
            RecordComment.tenant_id == ctx.tenant_id,
            RecordComment.record_type == kind,
            RecordComment.record_id == record_id,
            RecordComment.removed_at.is_(None),
        )
        .order_by(RecordComment.written_at, RecordComment.id)
    )
    window = _window(ctx)
    return [
        Comment(
            row.id,
            row.written_by,
            row.body,
            tuple(row.shown_to.split()),
            row.written_at,
            row.edited_at is not None,
            _own(ctx, row, window),
        )
        for row in ctx.db.scalars(query)
        if not audience or audience in row.shown_to.split()
    ]


def _text(body: str) -> str:
    body = body.strip()
    if not body:
        raise CommentRefused("Write something first.")
    if len(body) > MAX_BODY:
        raise CommentRefused(f"A comment has at most {MAX_BODY} characters.")
    return body


def _add(
    ctx: ListContext,
    kind: str,
    record_id: UUID,
    body: str,
    audiences: Sequence[str],
) -> None:
    if not _on(ctx, kind):
        raise CommentRefused("Comments are off for this kind of record.")
    ctx.db.add(
        RecordComment(
            tenant_id=ctx.tenant_id,
            record_type=kind,
            record_id=record_id,
            body=_text(body),
            shown_to=" ".join(sorted(set(audiences))),
            written_by=UUID(ctx.actor_id),
            written_at=ctx.now,
        )
    )
    ctx.db.flush()


def _held(
    ctx: ListContext, kind: str, record_id: UUID, comment_id: UUID
) -> RecordComment | None:
    return ctx.db.scalars(
        select(RecordComment)
        .where(
            RecordComment.tenant_id == ctx.tenant_id,
            RecordComment.id == comment_id,
            RecordComment.record_type == kind,
            RecordComment.record_id == record_id,
            RecordComment.removed_at.is_(None),
        )
        .with_for_update()
    ).one_or_none()


def _hide(ctx: ListContext, kind: str, record_id: UUID, comment_id: UUID) -> None:
    """At any time, whoever wrote it: the caller may change the record. The text
    stays with staff. No road shows it again."""
    row = _held(ctx, kind, record_id, comment_id)
    if row is None or not row.shown_to:
        raise CommentRefused("This comment is not shown to anyone outside.")
    before, row.shown_to = row.shown_to, ""
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_party_id=UUID(ctx.actor_id),
        actor_type="user",
        actor_id=ctx.actor_id,
        action=HIDDEN_ACTION,
        entity_type=kind,
        entity_id=str(record_id),
        details={"comment": str(row.id), "from": before},
    )
    ctx.db.flush()


def _change(
    ctx: ListContext,
    kind: str,
    record_id: UUID,
    comment_id: UUID,
    body: str | None,
) -> None:
    row = _held(ctx, kind, record_id, comment_id)
    if row is None or not _on(ctx, kind) or not _own(ctx, row, _window(ctx)):
        raise CommentRefused("This comment can no longer be changed.")
    ctx.db.add(
        RecordCommentRevision(
            tenant_id=ctx.tenant_id,
            comment_id=row.id,
            body=row.body,
            replaced_by=UUID(ctx.actor_id),
            replaced_at=ctx.now,
        )
    )
    if body is None:
        row.removed_at = ctx.now
    else:
        row.body, row.edited_at = _text(body), ctx.now
    ctx.db.flush()


def _close_marks(
    db: Session,
    tenant_id: UUID,
    record_type: str,
    record_ids: Sequence[UUID],
    audience: str,
    actor_id: str,
) -> None:
    for row in db.scalars(
        select(RecordComment).where(
            RecordComment.tenant_id == tenant_id,
            RecordComment.record_type == record_type,
            RecordComment.record_id.in_(record_ids),
        )
    ):
        marked = row.shown_to.split()
        if audience not in marked:
            continue
        row.shown_to = " ".join(a for a in marked if a != audience)
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="user",
            actor_id=actor_id,
            action=WITHDRAWN_ACTION,
            entity_type="records.comment",
            entity_id=str(row.id),
            details={"audience": audience, "record_type": record_type},
        )


closes_marks("records", _close_marks)


def forget_comments(db: Session, tenant_id: UUID, record_ids: Sequence[UUID]) -> None:
    """A record removed for good keeps no comment, nor an earlier text of one."""
    mine = select(RecordComment.id).where(
        RecordComment.tenant_id == tenant_id,
        RecordComment.record_id.in_(record_ids),
    )
    db.execute(
        delete(RecordCommentRevision).where(
            RecordCommentRevision.tenant_id == tenant_id,
            RecordCommentRevision.comment_id.in_(mine),
        )
    )
    db.execute(
        delete(RecordMention).where(
            RecordMention.tenant_id == tenant_id,
            RecordMention.record_id.in_(record_ids),
        )
    )
    db.execute(
        delete(RecordComment).where(
            RecordComment.tenant_id == tenant_id,
            RecordComment.record_id.in_(record_ids),
        )
    )


install_record_comments(
    CommentsRoad(
        on=_on,
        listed=_listed,
        add=_add,
        hide=_hide,
        change=_change,
        mention=mentions.mention,
        seen=mentions.seen,
    )
)

__all__ = ["EDIT_MINUTES", "HIDDEN_ACTION", "OFF_KINDS", "SETTINGS_DOMAIN"]
