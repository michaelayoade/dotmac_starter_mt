"""A customer's answer on their own ticket, with files, on the portal's one way
for that (``dotmac_portal.replies``). The link says it at the portal's point."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

import sqlalchemy as sa
from dotmac_files import (
    FileError,
    LinkedFile,
    StorageNotInstalled,
    UnsafeFile,
    get_file,
    list_file_links,
    upload_provider,
)
from dotmac_files.outsiders import download_headers, read_own, receive
from dotmac_files.own import STAFF_FILES, read_sent
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_portal import REPLY_POINT, Reply, Theirs
from fastapi.responses import Response

from dotmac_ticketing import actions
from dotmac_ticketing.contracts import RequesterProof, TicketActor
from dotmac_ticketing.models import TenantTicketComment
from dotmac_ticketing.screens.files import COMMENT_RECORD, TICKET_REPLY_FILES

_REFUSED = T("ticketing.portal.refused", "Nothing was sent.")


def _save(
    ctx: ListContext,
    ticket_id: UUID,
    text: str,
    token: str,
    files: Sequence[bytes],
    theirs: Theirs,
) -> None:
    """The portal has shown them this ticket and asks again before this call."""
    theirs(True)
    scope = TenantScope(ctx.tenant_id)
    actor = TicketActor("customer", ctx.actor.id)
    try:
        result = actions.reply(
            ctx.db,
            scope=scope,
            actor=actor,
            holds=ctx.can,
            ticket_id=ticket_id,
            body=text,
            is_internal=False,
            key=f"portal:{ctx.actor.id}:{token}",
            proof=RequesterProof(ticket_id, actor),
        )
        # a repeated send finds its files there
        if files and not list_file_links(
            ctx.db,
            scope=scope,
            record_type=COMMENT_RECORD,
            record_id=result.comment.id,
        ):
            provider = upload_provider(ctx.db, scope=scope)
            for content in files:
                receive(
                    ctx.db,
                    provider=provider,
                    scope=scope,
                    kind=TICKET_REPLY_FILES,
                    record_type=COMMENT_RECORD,
                    record_id=result.comment.id,
                    sender_id=ctx.actor.id,
                    chunks=(content,),
                    theirs=theirs,
                    now=ctx.now,
                )
    except (
        BadRequestError,
        ConflictError,
        ForbiddenError,
        UnsafeFile,
        StorageNotInstalled,
    ) as exc:
        raise ActionRefused(_REFUSED) from exc


def _own_links(ctx: ListContext, ticket_id: UUID) -> list[LinkedFile]:
    """The files on the answers this person wrote on the ticket."""
    ids = ctx.db.scalars(
        sa.select(TenantTicketComment.id)
        .where(
            TenantTicketComment.tenant_id == ctx.tenant_id,
            TenantTicketComment.ticket_id == ticket_id,
            TenantTicketComment.is_internal.is_(False),
            TenantTicketComment.author_id == ctx.actor.id,
        )
        .order_by(TenantTicketComment.created_at.desc())
        .limit(200)
    ).all()
    scope = TenantScope(ctx.tenant_id)
    return [
        link
        for comment_id in ids
        for link in list_file_links(
            ctx.db, scope=scope, record_type=COMMENT_RECORD, record_id=comment_id
        )
    ]


def _staff_links(ctx: ListContext, ticket_id: UUID) -> list[LinkedFile]:
    """The files staff sent with the replies of this ticket: never a note's."""
    ids = ctx.db.scalars(
        sa.select(TenantTicketComment.id)
        .where(
            TenantTicketComment.tenant_id == ctx.tenant_id,
            TenantTicketComment.ticket_id == ticket_id,
            TenantTicketComment.is_internal.is_(False),
            TenantTicketComment.author_id != ctx.actor.id,
        )
        .order_by(TenantTicketComment.created_at.desc())
        .limit(200)
    ).all()
    scope = TenantScope(ctx.tenant_id)
    staffs: list[LinkedFile] = []
    for comment_id in ids:
        for link in list_file_links(
            ctx.db, scope=scope, record_type=COMMENT_RECORD, record_id=comment_id
        ):
            stored = get_file(ctx.db, scope=scope, file_id=link.file_id)
            if stored.use_code == STAFF_FILES.use.code:
                staffs.append(link)
    return staffs


def _sent(ctx: ListContext, ticket_id: UUID) -> list[tuple[UUID, str]]:
    return [
        (x.file_id, x.original_filename)
        for x in (*_own_links(ctx, ticket_id), *_staff_links(ctx, ticket_id))
    ]


def _fetch(
    ctx: ListContext, ticket_id: UUID, file_id: UUID, theirs: Theirs
) -> Response:
    """Their own file, or one staff sent them; anything else is not found."""
    scope = TenantScope(ctx.tenant_id)
    link = next((x for x in _own_links(ctx, ticket_id) if x.file_id == file_id), None)
    if link is None:
        return _staff_file(ctx, ticket_id, file_id, theirs)
    try:
        found = read_own(
            ctx.db,
            provider=upload_provider(ctx.db, scope=scope),
            scope=scope,
            kind=TICKET_REPLY_FILES,
            record_type=COMMENT_RECORD,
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
    ctx: ListContext, ticket_id: UUID, file_id: UUID, theirs: Theirs
) -> Response:
    link = next((x for x in _staff_links(ctx, ticket_id) if x.file_id == file_id), None)
    if link is None:
        raise NotFoundError("There is no such file.")
    scope = TenantScope(ctx.tenant_id)
    try:
        found = read_sent(
            ctx.db,
            provider=upload_provider(ctx.db, scope=scope),
            scope=scope,
            record_type=COMMENT_RECORD,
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


#: Composed only where ticket screens and a portal are there.
module = ModuleManifest(
    code="ticketing_portal",
    version="0.1.0",
    # what the ticket screens themselves cannot be loaded without
    joins=("ticketing", "portal", "files", "records", "customers"),
    effects=("none",),
    contributions=(
        Contribution(
            REPLY_POINT,
            Reply(
                T("ticketing.portal.reply", "Answer"),
                _save,
                accept=",".join(TICKET_REPLY_FILES.use.extensions),
                sent=_sent,
                fetch=_fetch,
                opening=T("ticketing.portal.files", "Files"),
                code="ticket",
            ),
        ),
    ),
)
