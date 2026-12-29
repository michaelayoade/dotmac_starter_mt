"""The hook that makes a ticket from a conversation, for an app with Tickets.

The ticket keeps the link (kind ``conversation``). Only this file knows
ticketing; the app calls `install` where both are composed, after ticketing's
ports are installed (its ``screens.standard.install``, or the app's own). The
inbox only adds its link kind to them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_files import attach_file, get_file
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import (
    BadRequestError,
    ConflictError,
    ForbiddenError,
    NotFoundError,
)
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.page_addresses import app_address
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_ticketing import (
    CreateTicket,
    TicketActor,
    actions,
    install_ticketing_ports,
    linked,
    links,
    service,
    ticketing_ports,
)
from dotmac_ticketing.contracts import LinkKind, LinkRef
from dotmac_ticketing.lifecycle import Status
from dotmac_ticketing.models import (
    TenantTicket,
    TenantTicketComment,
    TicketLinkRow,
)
from dotmac_ticketing.screens.ports import (
    bind_answer_carrier,
    bind_carried_answers,
    bind_link_road,
)
from dotmac_ticketing.screens.told import customer_wrote
from sqlalchemy.orm import Session

from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import Conversation, Message
from dotmac_inbox.screens import commands, rating
from dotmac_inbox.screens import ports as screen_ports
from dotmac_inbox.screens.channels import contact_form
from dotmac_inbox.screens.ports import install_ticket_port
from dotmac_inbox.screens.record_files import RECORD_TYPE
from dotmac_inbox.screens.standing import FILE_LINK_TEXT, TICKET_LINKS_IN_CHANNEL

LINK_KIND = "conversation"
LINK = LinkKind(LINK_KIND, "Conversation")
_REFUSED = T("inbox.refused.ticket", "The ticket could not be made.")
_NO_LINK = T("inbox.refused.ticket_link", "It can't be put on that ticket.")


class _Tickets:
    def open(self, ctx: ListContext, *, conversation_id: UUID, title: str) -> UUID:
        try:
            made = actions.open_ticket(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                actor=TicketActor.staff(ctx.actor.id),
                # ticketing asks its own rights of the same person
                holds=ctx.can,
                command=CreateTicket(
                    title=title,
                    links=(LinkRef(LINK_KIND, ref_id=conversation_id),),
                    **_whose(ctx.db, ctx.tenant_id, conversation_id),
                ),
                key=str(ctx.key),
            )
        except (BadRequestError, ConflictError, ForbiddenError, NotFoundError) as exc:
            raise ActionRefused(_REFUSED) from exc
        rating.ticketed(ctx, conversation_id)
        return made.ticket.id

    def link(
        self, ctx: ListContext, *, ticket_id: UUID, conversation_id: UUID
    ) -> UUID | None:
        scope = TenantScope(ctx.tenant_id)
        try:
            ticket = service.get_ticket(ctx.db, scope=scope, ticket_id=ticket_id)
            assert ticket is not None  # required: missing has raised
            links.add_link(
                ctx.db,
                scope=scope,
                actor=TicketActor.staff(ctx.actor.id),
                holds=ctx.can,
                ticket_id=ticket_id,
                expected_version=ticket.version,
                link=LinkRef(LINK_KIND, ref_id=conversation_id),
            )
        except (BadRequestError, ConflictError, ForbiddenError, NotFoundError) as exc:
            raise ActionRefused(_NO_LINK) from exc
        rating.ticketed(ctx, conversation_id)
        return ticket.customer_id

    def count_of(
        self, db: Session, tenant_id: UUID, customer_ids: Sequence[UUID]
    ) -> int:
        return (
            db.scalar(
                sa.select(sa.func.count(TenantTicket.id)).where(
                    TenantTicket.tenant_id == tenant_id,
                    TenantTicket.customer_id.in_(list(customer_ids)),
                )
            )
            or 0
        )

    def follows(
        self, db: Session, tenant_id: UUID, conversation_id: UUID, customer_id: UUID
    ) -> None:
        """A ticket made from a conversation nobody was known in follows as soon
        as somebody is. Only the one it was made from: linked in the save that
        made it."""
        scope = TenantScope(tenant_id)
        rows = db.scalars(
            sa.select(TenantTicket)
            .join(
                TicketLinkRow,
                sa.and_(
                    TicketLinkRow.tenant_id == TenantTicket.tenant_id,
                    TicketLinkRow.ticket_id == TenantTicket.id,
                ),
            )
            .where(
                TenantTicket.tenant_id == tenant_id,
                TenantTicket.customer_id.is_(None),
                TenantTicket.status != Status.MERGED.value,
                TicketLinkRow.kind == LINK_KIND,
                TicketLinkRow.ref_id == conversation_id,
                TicketLinkRow.created_at == TenantTicket.created_at,
            )
        ).all()
        for ticket in rows:
            actions.link_customer(
                db,
                scope=scope,
                actor=TicketActor("system", ref="inbox"),
                holds=lambda _right: False,
                ticket_id=ticket.id,
                expected_version=ticket.version,
                customer_id=customer_id,
                reason="The conversation it came from was linked to them",
            )

    def made_from(self, db: Session, tenant_id: UUID, ticket_id: UUID) -> UUID | None:
        """The last thing they had written when the ticket was made of it."""
        made = db.execute(
            sa.select(TicketLinkRow.ref_id, TenantTicket.created_at)
            .join(
                TenantTicket,
                sa.and_(
                    TenantTicket.tenant_id == TicketLinkRow.tenant_id,
                    TenantTicket.id == TicketLinkRow.ticket_id,
                ),
            )
            .where(
                TicketLinkRow.tenant_id == tenant_id,
                TicketLinkRow.ticket_id == ticket_id,
                TicketLinkRow.kind == LINK_KIND,
                TicketLinkRow.created_at == TenantTicket.created_at,
            )
            .limit(1)
        ).first()
        if made is None:
            return None
        return db.scalar(
            sa.select(Message.id)
            .where(
                Message.tenant_id == tenant_id,
                Message.conversation_id == made.ref_id,
                Message.direction == Direction.INBOUND.value,
                Message.occurred_at <= made.created_at,
            )
            .order_by(Message.occurred_at.desc(), Message.id)
            .limit(1)
        )

    def linked(self, db: Session, tenant_id: UUID, conversation_id: UUID) -> bool:
        return (
            db.scalar(
                sa.select(TicketLinkRow.ticket_id)
                .where(
                    TicketLinkRow.tenant_id == tenant_id,
                    TicketLinkRow.ref_id == conversation_id,
                    TicketLinkRow.kind == LINK_KIND,
                )
                .limit(1)
            )
            is not None
        )

    def heard(
        self,
        db: Session,
        tenant_id: UUID,
        row: Conversation,
        event_ref: str,
        written: datetime,
    ) -> None:
        """The customer wrote, at ``written``, in a conversation a ticket came
        from."""
        for ticket in db.scalars(
            sa.select(TenantTicket)
            .join(TicketLinkRow, TicketLinkRow.ticket_id == TenantTicket.id)
            .where(
                TenantTicket.tenant_id == tenant_id,
                TicketLinkRow.tenant_id == tenant_id,
                TicketLinkRow.ref_id == row.id,
                TicketLinkRow.kind == LINK_KIND,
            )
        ).all():
            source = _source(db, tenant_id, ticket)
            if source is not None and source.id == row.id:
                customer_wrote(db, tenant_id, ticket.id, key=event_ref, written=written)

    def conversations(self, tenant_id: UUID, ticket_id: UUID) -> Any:
        on = linked(tenant_id, ticket_id, LINK_KIND)
        return on.with_only_columns(on.selected_columns.ref_id)


def _whose(db: Session, tenant_id: UUID, conversation_id: UUID) -> dict[str, Any]:
    """Who a ticket made from the conversation is for: the customer, their name
    and the address the message came from."""
    row = db.get(Conversation, conversation_id)
    if row is None or row.tenant_id != tenant_id:
        return {}
    said: dict[str, Any] = {}
    contact, form = (row.contact or "").strip(), contact_form(row.channel)
    if contact and form == "email":
        said.update(requester_email=contact, contact_email=contact)
    elif contact and form == "phone":
        said.update(contact_phone=contact)
    port = screen_ports.customer_port()
    if row.customer_id is not None and port is not None:
        said.update(
            requested_by_id=row.customer_id,
            requester_kind="customer",
            contact_name=port.names(db, tenant_id, [row.customer_id]).get(
                row.customer_id
            ),
        )
    return said


def _requesters(ticket: Any, row: Conversation) -> bool:
    """Whether the conversation's address is the ticket's requester's."""
    contact = (row.contact or "").strip().lower()
    if not contact:
        return False
    if "@" in contact:
        return contact in {
            (way or "").strip().lower()
            for way in (ticket.requester_email, ticket.contact_email)
        }
    digits = "".join(filter(str.isdigit, contact))
    theirs = "".join(filter(str.isdigit, ticket.contact_phone or ""))
    return bool(theirs) and digits == theirs


def _carried(db: Session, tenant_id: UUID, ticket_id: UUID) -> list[tuple[str, str]]:
    """The ticket's answers said in conversations: what may still be queued."""
    said = [
        f"ticket-comment:{one}"
        for one in db.scalars(
            sa.select(TenantTicketComment.id).where(
                TenantTicketComment.tenant_id == tenant_id,
                TenantTicketComment.ticket_id == ticket_id,
            )
        )
    ]
    rows = db.execute(
        sa.select(Message.id, Conversation.channel)
        .join(
            Conversation,
            sa.and_(
                Conversation.tenant_id == Message.tenant_id,
                Conversation.id == Message.conversation_id,
            ),
        )
        .where(
            Message.tenant_id == tenant_id,
            Message.supplied_message_ref.in_(said),
        )
    ).all()
    return [
        (
            "" if channel == "webchat" else f"inbox:{message_id}",
            f"Answered in the conversation ({channel})",
        )
        for message_id, channel in rows
    ]


def _source(db: Session, tenant_id: UUID, ticket: Any) -> Conversation | None:
    """The conversation the ticket came from, locked: the first one put on it,
    where it is this customer's. A ticket without a customer: only the
    conversation it was made from, or one whose address is the requester's."""
    on = linked(tenant_id, ticket.id, LINK_KIND).subquery()
    found = db.execute(
        sa.select(Conversation, on.c.created_at)
        .join(on, on.c.ref_id == Conversation.id)
        .where(Conversation.tenant_id == tenant_id)
        .order_by(on.c.created_at, on.c.id)
        .limit(1)
        .with_for_update(of=Conversation)
    ).first()
    if found is None:
        return None
    row, linked_at = found
    # linked in the save that made the ticket, or the requester's own address
    if (
        ticket.customer_id is None
        and linked_at != ticket.created_at
        and not _requesters(ticket, row)
    ):
        return None
    if ticket.customer_id is not None and row.customer_id != ticket.customer_id:
        return None
    return row


def _link_road(
    db: Session, tenant_id: UUID, ticket: Any
) -> tuple[str, str, UUID | None] | None:
    """Where a ticket's private link may go instead of mail: the channel
    of the ticket's conversation, through its connection, while a reply may go.
    Never a website chat: what is sent there stands where staff read it."""
    if not resolve_value(
        db,
        TICKET_LINKS_IN_CHANNEL.domain,
        TICKET_LINKS_IN_CHANNEL.key,
        tenant_id=tenant_id,
    ):
        return None
    row = _source(db, tenant_id, ticket)
    if (
        row is None
        or row.channel in ("email", "webchat", "website")
        or row.connection_id is None
        or commands.why_not(db, tenant_id, row, datetime.now(UTC)) is not None
    ):
        return None
    return row.channel, row.contact or "", row.connection_id


def _carry_answer(
    db: Session, tenant_id: UUID, ticket: Any, comment: Any, files: Sequence[Any]
) -> bool:
    """Say a ticket's answer in the conversation the ticket came from, where a
    reply may go now."""
    row = _source(db, tenant_id, ticket)
    if row is None:
        return False
    ref = f"ticket-comment:{comment.id}"
    if commands.said_already(db, tenant_id, row, ref):
        return True
    now = datetime.now(UTC)
    if commands.why_not(db, tenant_id, row, now) is not None:
        return False
    scope = TenantScope(tenant_id)
    body = comment.body
    if not all(
        commands._mail_takes(
            db,
            tenant_id,
            row,
            get_file(db, scope=scope, file_id=one.file_id).size_bytes,
        )
        for one in files
    ):
        base = app_address(db, tenant_id)
        port = screen_ports.customer_port()
        if (
            base
            and row.customer_id is not None
            and port is not None
            and port.signs_in(
                db,
                tenant_id,
                row.customer_id,
                # by mail it is that address which has to be able to
                email=row.contact if "@" in (row.contact or "") else None,
            )
        ):
            words = resolve_value(db, FILE_LINK_TEXT.domain, FILE_LINK_TEXT.key)
            body = f"{body}\n\n{words} {base}"
        elif ticket.customer_id is not None:
            return False  # the message to the account can say where they are

    def carry(message: Any) -> None:
        for one in files:
            attach_file(
                db,
                scope=scope,
                file_id=one.file_id,
                record_type=RECORD_TYPE,
                record_id=message.id,
                now=now,
                shared=True,
            )

    commands.send_reply(
        db,
        tenant_id,
        row,
        body,
        ref=ref,
        author=comment.author_id,
        at=now,
        carry=carry,
    )
    return True


def install() -> None:
    held = ticketing_ports()
    if LINK not in held.link_kinds:
        install_ticketing_ports(replace(held, link_kinds=(*held.link_kinds, LINK)))
    install_ticket_port(_Tickets())
    bind_answer_carrier(_carry_answer)
    bind_link_road(_link_road)
    bind_carried_answers(_carried)


#: Composed only where inbox, ticketing and files are there; `install` wires it.
module = ModuleManifest(
    code="inbox_tickets",
    version="0.1.0",
    joins=("inbox", "ticketing", "files"),
    effects=("none",),
)

__all__ = ["LINK", "LINK_KIND", "install", "module"]
