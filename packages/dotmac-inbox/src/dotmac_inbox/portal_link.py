"""The hook for an app with a customer portal: they write in their own
conversations, with files by the one road for files from outsiders."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from dotmac_files import LinkedFile, get_file, list_file_links
from dotmac_files.cleanup import StorageNotInstalled, upload_provider
from dotmac_files.contracts import FileError, UnsafeFile
from dotmac_files.outsiders import download_headers, read_own, receive
from dotmac_files.own import STAFF_FILES, read_sent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.exceptions import NotFoundError
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_portal import REPLY_POINT, Reply, Theirs
from fastapi.responses import Response

from dotmac_inbox import (
    Direction,
    InboundIdentity,
    Message,
    record_message,
)
from dotmac_inbox.models import Conversation
from dotmac_inbox.screens.record_files import RECORD_TYPE, REPLY_FILES

_REFUSED = T(
    "inbox.portal.file_refused", "A file could not be taken. Nothing was sent."
)


def _save(
    ctx: ListContext,
    conversation_id: UUID,
    text: str,
    token: str,
    files: Sequence[bytes],
    theirs: Theirs,
) -> None:
    row = ctx.db.get(Conversation, conversation_id, with_for_update=True)
    assert row is not None  # the portal has just shown it to them
    identity = InboundIdentity(
        channel=row.channel,
        account_scope=row.account_scope,
        contact=row.contact,
        body=text,
        supplied_message_ref=f"portal:{ctx.actor.id}:{token}",
    )
    scope = TenantScope(ctx.tenant_id)
    try:
        # A refused file takes the message with it: nothing is half sent.
        with conflict_savepoint(ctx.db):
            message = record_message(
                ctx.db,
                tenant_id=ctx.tenant_id,
                conversation_id=row.id,
                identity=identity,
                direction=Direction.INBOUND,
                occurred_at=ctx.now,
                author_id=ctx.actor.id,
            )
            # a repeated send finds its files there
            if files and not list_file_links(
                ctx.db, scope=scope, record_type=RECORD_TYPE, record_id=message.id
            ):
                provider = upload_provider(ctx.db, scope=scope)
                for content in files:
                    receive(
                        ctx.db,
                        provider=provider,
                        scope=scope,
                        kind=REPLY_FILES,
                        record_type=RECORD_TYPE,
                        record_id=message.id,
                        sender_id=ctx.actor.id,
                        chunks=(content,),
                        theirs=theirs,
                        now=ctx.now,
                    )
    except (UnsafeFile, StorageNotInstalled) as exc:
        raise ActionRefused(_REFUSED) from exc


def _own_links(ctx: ListContext, conversation_id: UUID) -> list[LinkedFile]:
    """The files on the messages this person wrote in the conversation."""
    ids = ctx.db.scalars(
        sa.select(Message.id)
        .where(
            Message.tenant_id == ctx.tenant_id,
            Message.conversation_id == conversation_id,
            Message.direction == Direction.INBOUND.value,
            Message.author_id == ctx.actor.id,
        )
        .order_by(Message.occurred_at.desc(), Message.id.desc())
        .limit(200)
    ).all()
    scope = TenantScope(ctx.tenant_id)
    return [
        link
        for message_id in ids
        for link in list_file_links(
            ctx.db, scope=scope, record_type=RECORD_TYPE, record_id=message_id
        )
    ]


def _staff_links(ctx: ListContext, conversation_id: UUID) -> list[LinkedFile]:
    """The files staff sent with replies here: never an internal note's."""
    ids = ctx.db.scalars(
        sa.select(Message.id)
        .where(
            Message.tenant_id == ctx.tenant_id,
            Message.conversation_id == conversation_id,
            Message.direction == Direction.OUTBOUND.value,
        )
        .order_by(Message.occurred_at.desc(), Message.id.desc())
        .limit(200)
    ).all()
    scope = TenantScope(ctx.tenant_id)
    return [
        link
        for message_id in ids
        for link in list_file_links(
            ctx.db, scope=scope, record_type=RECORD_TYPE, record_id=message_id
        )
        if get_file(ctx.db, scope=scope, file_id=link.file_id).use_code
        == STAFF_FILES.use.code
    ]


def _sent(ctx: ListContext, conversation_id: UUID) -> list[tuple[UUID, str]]:
    return [
        (link.file_id, link.original_filename)
        for link in (
            *_own_links(ctx, conversation_id),
            *_staff_links(ctx, conversation_id),
        )
    ]


def _fetch(
    ctx: ListContext, conversation_id: UUID, file_id: UUID, theirs: Theirs
) -> Response:
    """Their own file, or one staff sent them; anything else is not found."""
    scope = TenantScope(ctx.tenant_id)
    link = next(
        (x for x in _own_links(ctx, conversation_id) if x.file_id == file_id), None
    )
    if link is None:
        return _staff_file(ctx, conversation_id, file_id, theirs)
    try:
        found = read_own(
            ctx.db,
            provider=upload_provider(ctx.db, scope=scope),
            scope=scope,
            kind=REPLY_FILES,
            record_type=RECORD_TYPE,
            record_id=link.record_id,
            file_id=file_id,
            sender_id=ctx.actor.id,
            theirs=theirs,
        )
    except (FileError, StorageNotInstalled) as exc:
        raise NotFoundError("There is no such file.") from exc
    return Response(
        found.content,
        media_type=found.media_type,
        headers=download_headers(found.media_type),
    )


def _staff_file(
    ctx: ListContext, conversation_id: UUID, file_id: UUID, theirs: Theirs
) -> Response:
    link = next(
        (x for x in _staff_links(ctx, conversation_id) if x.file_id == file_id), None
    )
    if link is None:
        raise NotFoundError("There is no such file.")
    scope = TenantScope(ctx.tenant_id)
    try:
        found = read_sent(
            ctx.db,
            provider=upload_provider(ctx.db, scope=scope),
            scope=scope,
            record_type=RECORD_TYPE,
            record_id=link.record_id,
            file_id=file_id,
            theirs=theirs,
        )
    except (FileError, StorageNotInstalled) as exc:
        raise NotFoundError("There is no such file.") from exc
    return Response(
        found.content,
        media_type=found.media_type,
        headers=download_headers(found.media_type),
    )


#: Composed only where inbox, portal and files are there.
module = ModuleManifest(
    code="inbox_portal",
    version="0.1.0",
    joins=("inbox", "portal", "files"),
    effects=("none",),
    contributions=(
        Contribution(
            REPLY_POINT,
            Reply(
                T("inbox.portal.reply", "Write"),
                _save,
                accept=",".join(REPLY_FILES.use.extensions),
                sent=_sent,
                fetch=_fetch,
                code="conversation",
            ),
        ),
    ),
)
