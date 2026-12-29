"""Inbox's own commands. The caller's transaction saves.

A reply is saved as a message and queued with the kernel's dispatch, which the
integrator sends; nothing here names a provider. A note is never sent.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_files import (
    STAFF_FILES,
    allow_sending,
    attachment_ref,
    get_file,
    list_file_links,
    move_staff_file,
    staff_waiting,
)
from dotmac_kernel import channels as listed
from dotmac_kernel import hold_road
from dotmac_kernel.audit_record import acting
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import ALREADY_DONE, DONE, Answer, Key
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.delivery_dispatch import (
    LoadedDispatch,
    create_dispatch,
    find_dispatch_by_key,
    load_dispatch,
)
from dotmac_kernel.delivery_models import CommunicationDispatch
from dotmac_kernel.delivery_providers import AttachmentRef, ProviderTemplate
from dotmac_kernel.delivery_relay import (
    RelayRegistryNotInstalledError,
    UnknownAttachmentKind,
    active_attachment_resolvers,
)
from dotmac_kernel.delivery_requeue import RequeueRefused, requeue_dead_dispatch
from dotmac_kernel.display import company_zone
from dotmac_kernel.doctype_resource import mention, people_to_mention
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.page_addresses import ADDRESS_NOT_SET, app_address
from dotmac_kernel.record_actions import carried_by
from dotmac_kernel.record_comments import CommentRefused
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.suggestions import Suggestion
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Direction,
    InboundIdentity,
    InvalidTransitionError,
    Message,
    Status,
    create_conversation,
    record_message,
    silence,
    transition_conversation_status,
)
from dotmac_inbox.manifest import module
from dotmac_inbox.models import (
    VISIT_REF,
    Channel,
    Conversation,
    ConversationMove,
    LaterReply,
    Priority,
    ReadyAnswer,
)
from dotmac_inbox.replies import bind_replies
from dotmac_inbox.screens import ports
from dotmac_inbox.screens.channels import BY_HAND, contact_form
from dotmac_inbox.screens.definitions import MOVES, WRITE_FIRST, LaterStatus
from dotmac_inbox.screens.points import MADE_POINT
from dotmac_inbox.screens.record_files import PAGE_RECORD, RECORD_TYPE
from dotmac_inbox.screens.standing import FILE_LINK_TEXT, MAIL_FILE_MB
from dotmac_inbox.service import note_move
from dotmac_inbox.silence import silent
from dotmac_inbox.webchat.common import chat_off

REFUSED = {
    "file_no_sign_in": T(
        "inbox.refused.file_no_sign_in",
        "Nobody signs in for this customer, so a link to the file would not open.",
    ),
    "chat_off": T(
        "inbox.refused.chat_off", "The visitor can't read this: web chat is off."
    ),
    "by_job": T("inbox.refused.by_job", "This happens by itself at its time."),
    "file_cannot_go": T(
        "inbox.refused.file_cannot_go",
        "This file can't go on this channel, and they can't sign in to take it.",
    ),
    "file_gone": T("inbox.refused.file_gone", "That file is no longer waiting."),
    "gone": T("inbox.refused.gone", "The conversation is not there."),
    "empty": T("inbox.refused.empty", "Write a reply or pick a ready answer."),
    "nothing_failed": T("inbox.refused.nothing_failed", "No reply has failed."),
    "may_have_arrived": T(
        "inbox.refused.may_have_arrived",
        "It may have arrived already, so it is not sent again.",
    ),
    "resolved": T("inbox.refused.resolved", "Open the conversation again first."),
    "no_address": T("inbox.refused.no_address", "There is no address to reply to."),
    "no_channel": T("inbox.refused.no_channel", "No channel is connected."),
    "why": T("inbox.refused.why", "Give a reason."),
    "replace_right": T(
        "inbox.refused.replace_right", "You can't replace the customer."
    ),
    "customer_wrote": T(
        "inbox.refused.customer_wrote",
        "They wrote here from their own sign-in: it stays theirs.",
    ),
    "by_hand": T("inbox.refused.by_hand", "Written by staff: nothing is sent."),
    "not_an_address": T("inbox.refused.not_an_address", "Give one e-mail address."),
    "nothing_said": T("inbox.refused.nothing_said", "Nothing was said to send."),
    "cannot_mention": T(
        "inbox.refused.cannot_mention", "They may not open this conversation."
    ),
    "no_review_answer": T(
        "inbox.refused.no_review_answer", "A review is not answered from here."
    ),
    "no_ticket": T("inbox.refused.no_ticket", "That ticket is not there."),
    "template_value": T(
        "inbox.refused.template_value", "This template needs its value."
    ),
    "template_gone": T(
        "inbox.refused.template_gone", "That template is not approved any more."
    ),
    "window": T(
        "inbox.refused.window",
        "The time to answer on this channel has passed.",
    ),
    "status": T("inbox.refused.status", "That is not possible from this status."),
    "until": T("inbox.refused.until", "Say a time in the future."),
    "customer": T("inbox.refused.customer", "That customer is not there."),
    "no_customers": T("inbox.refused.no_customers", "Customers are not in use here."),
    "address": T("inbox.refused.address", "The address could not be added."),
    "no_tickets": T("inbox.refused.no_tickets", "Tickets are not in use here."),
    "ticket": T("inbox.refused.ticket", "The ticket could not be made."),
    "needs_outcome": T(
        "inbox.refused.needs_outcome", "Choose one of the team's outcomes first."
    ),
    "needs_tag": T("inbox.refused.needs_tag", "Add a label first."),
    "needs_record": T("inbox.refused.needs_record", "Make a ticket or a lead first."),
    "other_customer": T(
        "inbox.refused.other_customer", "This address writes as another customer."
    ),
    "link_first": T(
        "inbox.refused.link_first",
        "Link the conversation of this address to the customer first.",
    ),
    "ticket_of_other": T(
        "inbox.refused.ticket_of_other", "That ticket is another customer's."
    ),
    "only_approved": T(
        "inbox.refused.only_approved",
        "Only the approved text is sent on this channel: leave the message empty.",
    ),
    "connection_gone": T(
        "inbox.refused.connection_gone",
        "This conversation's connection is not set up any more.",
    ),
    "no_write_first": T(
        "inbox.refused.no_write_first", "You may answer, not write first."
    ),
    "no_assignment": T("inbox.refused.no_assignment", "Assigning is not in use here."),
}


def locked(ctx: ListContext, conversation_id: UUID) -> Conversation:
    row = ctx.db.get(Conversation, conversation_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id:
        raise ActionRefused(REFUSED["gone"])
    return row


def working(ctx: ListContext, conversation_id: UUID) -> Conversation:
    """Locked, and still running: a resolved one changes only by opening again."""
    row = locked(ctx, conversation_id)
    if row.status == Status.RESOLVED.value:
        raise ActionRefused(REFUSED["resolved"])
    return row


def _window_passed(
    db: Session, tenant_id: UUID, row: Conversation, at: datetime
) -> bool:
    hours = db.scalar(
        sa.select(Channel.reply_window_hours).where(
            Channel.tenant_id == tenant_id,
            Channel.sort == row.channel,
            Channel.address == row.account_scope,
        )
    )
    hours = hours or listed.channel(row.channel).reply_window_hours
    if not hours:
        return False
    last: datetime | None = db.scalar(
        sa.select(sa.func.max(Message.occurred_at)).where(
            Message.tenant_id == tenant_id,
            Message.conversation_id == row.id,
            Message.direction == Direction.INBOUND.value,
        )
    )
    if last is None:
        return True
    if last.tzinfo is None:
        last = last.replace(tzinfo=at.tzinfo)
    return at - last > timedelta(hours=hours)


def _write(
    db: Session,
    tenant_id: UUID,
    row: Conversation,
    direction: Direction,
    body: str,
    *,
    ref: str,
    author: UUID | None,
    at: datetime,
) -> Message:
    identity = InboundIdentity(
        channel=row.channel,
        account_scope=row.account_scope,
        contact=row.contact,
        body=body,
        supplied_message_ref=ref,
        supplied_thread_ref=row.supplied_thread_ref,
    )
    return record_message(
        db,
        tenant_id=tenant_id,
        conversation_id=row.id,
        identity=identity,
        direction=direction,
        occurred_at=at,
        author_id=author,
    )


def system_note(
    db: Session,
    tenant_id: UUID,
    row: Conversation,
    body: str,
    *,
    ref: str,
    at: datetime,
) -> None:
    """A note to staff that no person wrote; said once for each ``ref``."""
    if (
        db.scalar(
            sa.select(Message.id).where(
                Message.tenant_id == tenant_id,
                Message.conversation_id == row.id,
                Message.supplied_message_ref == ref,
            )
        )
        is None
    ):
        _write(db, tenant_id, row, Direction.INTERNAL, body, ref=ref,
               author=None, at=at)  # fmt: skip


def _connection_gone(db: Session, tenant_id: UUID, row: Conversation) -> bool:
    """Nothing goes by another number or mailbox than the conversation's own."""
    if row.connection_id is None or not listed.connections_known():
        return False
    found = listed.connections(db, tenant_id)
    return all(one.id != row.connection_id for one in found)


def why_not(
    db: Session, tenant_id: UUID, row: Conversation, at: datetime
) -> str | None:
    """The key of `REFUSED` that stops a reply now; none when it may go."""
    if row.channel == BY_HAND:
        return "by_hand"
    if row.channel == "review":
        return "no_review_answer"
    if not row.contact:
        return "no_address"
    if row.channel != "webchat" and ports.channel_port() is None:
        return "no_channel"
    if row.channel == "webchat" and chat_off(db, tenant_id):
        return "chat_off"
    if _connection_gone(db, tenant_id, row):
        return "connection_gone"
    return "window" if _window_passed(db, tenant_id, row, at) else None


#: The relay's word for a stored file (`dotmac_files.own.sent_attachment`).
ATTACHED = "stored_file"


def _mail_takes(db: Session, tenant_id: UUID, row: Conversation, size: int) -> bool:
    """Whether a file of ``size`` bytes can go inside the reply itself."""
    if row.channel != "email":
        return False
    try:
        active_attachment_resolvers().resolver_for(ATTACHED)
    except (RelayRegistryNotInstalledError, UnknownAttachmentKind):
        return False
    limit = resolve_value(db, MAIL_FILE_MB.domain, MAIL_FILE_MB.key)
    return size <= int(limit) * 1024 * 1024


def _attachments(
    db: Session, tenant_id: UUID, message: Message, row: Conversation
) -> tuple[AttachmentRef, ...]:
    """The staff files of this message that go inside it. Read from the message,
    so a second try sends what the first did."""
    scope = TenantScope(tenant_id)
    found = []
    for link in list_file_links(
        db, scope=scope, record_type=RECORD_TYPE, record_id=message.id
    ):
        stored = get_file(db, scope=scope, file_id=link.file_id)
        if stored.use_code == STAFF_FILES.use.code and _mail_takes(
            db, tenant_id, row, stored.size_bytes
        ):
            found.append(
                AttachmentRef(
                    ATTACHED,
                    attachment_ref(RECORD_TYPE, message.id, link.file_id),
                    link.original_filename,
                    stored.content_type,
                )
            )
    return tuple(found)


def _may_carry(
    db: Session, tenant_id: UUID, message_id: UUID, dispatch_id: UUID
) -> bool:
    """A reply's files go with that reply's own sending and no other."""
    message = db.get(Message, message_id)
    if (
        message is None
        or message.tenant_id != tenant_id
        or message.direction != Direction.OUTBOUND.value
    ):
        return False
    key = db.scalar(
        sa.select(CommunicationDispatch.idempotency_key).where(
            CommunicationDispatch.tenant_id == tenant_id,
            CommunicationDispatch.dispatch_id == dispatch_id,
        )
    )
    return key in (f"inbox:{message_id}", f"inbox:{message_id}:again")


allow_sending(RECORD_TYPE, _may_carry)


def _file_link(db: Session, tenant_id: UUID, row: Conversation) -> str:
    """The words and address by which a customer fetches a file that can't go
    with the reply; refused where they could not sign in to take it."""
    base = app_address(db, tenant_id)
    port = ports.customer_port()
    if not base:
        raise ActionRefused(ADDRESS_NOT_SET)
    if row.customer_id is None:
        raise ActionRefused(REFUSED["file_cannot_go"])
    # said now, before anything is sent: a link they could not open is none
    if port is None or not port.signs_in(db, tenant_id, row.customer_id):
        raise ActionRefused(REFUSED["file_no_sign_in"])
    words = resolve_value(db, FILE_LINK_TEXT.domain, FILE_LINK_TEXT.key)
    return f"{words} {base}"


def waiting_files(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The files added on the conversation's page that no message has taken."""
    if not ctx.can("inbox.work"):
        return []
    return [
        Suggestion(str(file_id), name)
        for file_id, name in staff_waiting(ctx, PAGE_RECORD, record_id)
    ]


def _take_file(
    ctx: ListContext, row: Conversation, message: Message, file_id: UUID
) -> None:
    if str(file_id) not in {s.value for s in waiting_files(ctx, row.id)}:
        raise ActionRefused(REFUSED["file_gone"])
    move_staff_file(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        file_id=file_id,
        source=(PAGE_RECORD, row.id),
        target=(RECORD_TYPE, message.id),
        now=ctx.now,
    )


def _queue(db: Session, tenant_id: UUID, message: Message, row: Conversation,
           key: str, template: ProviderTemplate | None = None) -> None:  # fmt: skip
    create_dispatch(
        db,
        tenant_id,
        idempotency_key=key,
        on_conflict="return_existing",
        channel=row.channel,
        category="inbox",
        address=row.contact or "",
        template_provenance="inbox:reply",
        subject=row.subject,
        text=message.body,
        provider_template=template,
        attachments=_attachments(db, tenant_id, message, row),
        connection_id=row.connection_id,
    )


def send_reply(
    db: Session,
    tenant_id: UUID,
    row: Conversation,
    body: str,
    *,
    ref: str,
    author: UUID | None,
    at: datetime,
    template: ProviderTemplate | None = None,
    carry: Callable[[Message], None] | None = None,
) -> None:
    """The one way a reply goes out, typed now or waiting for its time. The
    caller has asked `why_not`. ``carry`` hangs its file on the message before
    anything is queued."""
    message = _write(
        db, tenant_id, row, Direction.OUTBOUND, body, ref=ref, author=author, at=at
    )
    if carry is not None:
        carry(message)
    # A website chat has nothing to send: the visitor's window reads it, and
    # what they miss goes by mail (webchat.answers).
    if row.channel != "webchat":
        _queue(db, tenant_id, message, row, f"inbox:{message.id}", template)
    if not ref.startswith(VISIT_REF):
        silence.settle(db, tenant_id, row.id, "answered", at)


def said_already(db: Session, tenant_id: UUID, row: Conversation, ref: str) -> bool:
    """Whether a reply with this reference is already in the conversation."""
    return (
        db.scalar(
            sa.select(Message.id)
            .where(
                Message.tenant_id == tenant_id,
                Message.conversation_id == row.id,
                Message.supplied_message_ref == ref,
            )
            .limit(1)
        )
        is not None
    )


# what a timer or another module says a reply by (`dotmac_inbox.replies`)
bind_replies(said_already, why_not, send_reply)


def answers(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.scalars(
        sa.select(ReadyAnswer)
        .where(ReadyAnswer.tenant_id == ctx.tenant_id, ReadyAnswer.active.is_(True))
        .order_by(ReadyAnswer.name)
    )
    return [(str(one.id), one.name) for one in rows]


def reply(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = locked(ctx, record_id)
    body = str(values.get("body") or "").strip()
    if not body and values.get("answer"):
        held = ctx.db.get(ReadyAnswer, UUID(str(values["answer"])))
        if held is not None and held.tenant_id == ctx.tenant_id and held.active:
            body = held.body
    if not body:
        raise ActionRefused(REFUSED["empty"])
    if refused := why_not(ctx.db, ctx.tenant_id, row, ctx.now):
        raise ActionRefused(REFUSED[refused])
    ref = str(ctx.key or uuid4())
    carry = None
    if chosen := values.get("with_file"):
        if said_already(ctx.db, ctx.tenant_id, row, ref):
            return  # a repeated send: the file went with the first
        file_id = UUID(str(chosen))
        size = get_file(
            ctx.db, scope=TenantScope(ctx.tenant_id), file_id=file_id
        ).size_bytes
        if not _mail_takes(ctx.db, ctx.tenant_id, row, size):
            body = f"{body}\n\n{_file_link(ctx.db, ctx.tenant_id, row)}"
        carry = partial(_take_file, ctx, row, file_id=file_id)
    send_reply(
        ctx.db,
        ctx.tenant_id,
        row,
        body,
        ref=ref,
        author=ctx.actor.id,
        at=ctx.now,
        carry=carry,
    )


def approved_templates(db: Session, tenant_id: UUID, channel: str) -> list[Any]:
    port = ports.channel_port()
    return [] if port is None else port.templates(db, tenant_id, channel)


def templates(ctx: ListContext) -> list[tuple[str, str]]:
    """The approved texts of the channels that ask for one."""
    return [
        (f"{one['name']}/{one['language']}", f"{one['name']} ({one['language']})")
        for code, channel in listed.declared().items()
        if channel.approved_text
        for one in approved_templates(ctx.db, ctx.tenant_id, code)
    ]


def _approved(
    db: Session, tenant_id: UUID, channel: str, values: Mapping[str, Any]
) -> tuple[ProviderTemplate, str]:
    """The approved text picked, and how the conversation shows it."""
    held = {
        f"{one['name']}/{one['language']}": one
        for one in approved_templates(db, tenant_id, channel)
    }
    chosen = held.get(str(values.get("template") or ""))
    if chosen is None:
        raise ActionRefused(REFUSED["template_gone"])
    value = " ".join(str(values.get("value") or "").split())
    if chosen["params"] and not value:
        raise ActionRefused(REFUSED["template_value"])
    given = (value,) if chosen["params"] else ()
    shown = " ".join((f"[{chosen['name']}]", *given))
    return ProviderTemplate(chosen["name"], chosen["language"], given), shown


def reply_template(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """A reply in a template the provider approved: the one thing that reaches a
    person who has been silent longer than the channel's window."""
    row = locked(ctx, record_id)
    if not row.contact:
        raise ActionRefused(REFUSED["no_address"])
    if ports.channel_port() is None:
        raise ActionRefused(REFUSED["no_channel"])
    if _connection_gone(ctx.db, ctx.tenant_id, row):
        raise ActionRefused(REFUSED["connection_gone"])
    template, body = _approved(ctx.db, ctx.tenant_id, row.channel, values)
    send_reply(
        ctx.db,
        ctx.tenant_id,
        row,
        body,
        ref=str(ctx.key or uuid4()),
        author=ctx.actor.id,
        at=ctx.now,
        template=template,
    )


def mentionable(ctx: ListContext) -> list[tuple[str, str]]:
    return people_to_mention(ctx)


def note(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = locked(ctx, record_id)
    if named := values.get("mention"):
        try:
            mention(ctx, "inbox.conversation", row.id, [UUID(str(named))])
        except CommentRefused:
            raise ActionRefused(REFUSED["cannot_mention"]) from None
    ref = str(ctx.key or uuid4())
    chosen = values.get("with_file")
    if chosen and said_already(ctx.db, ctx.tenant_id, row, ref):
        return
    message = _write(
        ctx.db,
        ctx.tenant_id,
        row,
        Direction.INTERNAL,
        values["body"],
        ref=ref,
        author=ctx.actor.id,
        at=ctx.now,
    )
    if chosen:
        _take_file(ctx, row, message, UUID(str(chosen)))


_COPY_MOST = 500


def _address(typed: str) -> str | None:
    """One plain e-mail address, or nothing."""
    address = typed.strip()
    name, at, host = address.partition("@")
    odd = set(' ,;<>"@\n\r')
    if not (name and at and "." in host) or odd & set(name + host):
        return None
    return address


def send_copy(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The conversation by e-mail: what was said both ways, newest last. Never an
    inside note, a staff name or a file; who sent it where stays on the
    conversation."""
    row = locked(ctx, record_id)
    address = _address(str(values.get("address") or ""))
    if address is None:
        raise ActionRefused(REFUSED["not_an_address"])
    ref = f"copy:{ctx.key or uuid4()}"
    if said_already(ctx.db, ctx.tenant_id, row, ref):
        return
    said = list(
        ctx.db.scalars(
            sa.select(Message)
            .where(
                Message.tenant_id == ctx.tenant_id,
                Message.conversation_id == row.id,
                Message.direction.in_(
                    (Direction.INBOUND.value, Direction.OUTBOUND.value)
                ),
            )
            .order_by(Message.occurred_at.desc(), Message.id.desc())
            .limit(_COPY_MOST + 1)
        )
    )
    if not said:
        raise ActionRefused(REFUSED["nothing_said"])
    zone = company_zone(ctx.db, ctx.tenant_id)
    lines = [
        f"{m.occurred_at.astimezone(zone):%Y-%m-%d %H:%M} "
        f"{'Them' if m.direction == Direction.INBOUND.value else 'Us'}: "
        f"{m.body or '(a file)'}"
        for m in reversed(said[:_COPY_MOST])
    ]
    if len(said) > _COPY_MOST:
        lines.insert(0, f"Only the last {_COPY_MOST} messages are below.")
    create_dispatch(
        ctx.db,
        ctx.tenant_id,
        idempotency_key=f"inbox:{ref}",
        on_conflict="return_existing",
        channel="email",
        category="inbox",
        address=address,
        template_provenance="inbox:conversation",
        subject=row.subject or "Conversation",
        text="\n\n".join(lines),
    )
    _write(
        ctx.db,
        ctx.tenant_id,
        row,
        Direction.INTERNAL,
        f"Sent by e-mail to {address}",
        ref=ref,
        author=ctx.actor.id,
        at=ctx.now,
    )


def failed_replies(
    db: Session, tenant_id: UUID, conversation_id: UUID
) -> list[tuple[Message, LoadedDispatch | Any]]:
    """The replies whose sending gave up, with what was last tried for each."""
    found = []
    for message in db.scalars(
        sa.select(Message).where(
            Message.tenant_id == tenant_id,
            Message.conversation_id == conversation_id,
            Message.direction == Direction.OUTBOUND.value,
        )
    ):
        base = f"inbox:{message.id}"
        sent = find_dispatch_by_key(db, tenant_id, f"{base}:again") or (
            find_dispatch_by_key(db, tenant_id, base)
        )
        if sent is not None and sent.status in ("failed", "dead"):
            found.append((message, sent))
    return found


def try_again(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = locked(ctx, record_id)
    failed = failed_replies(ctx.db, ctx.tenant_id, row.id)
    if not failed:
        raise ActionRefused(REFUSED["nothing_failed"])
    closed = why_not(ctx.db, ctx.tenant_id, row, ctx.now)
    for message, sent in failed:
        named = load_dispatch(ctx.db, ctx.tenant_id, sent.dispatch_id).message.template
        if closed and not (closed == "window" and named):
            raise ActionRefused(REFUSED[closed])
        if sent.status == "dead":
            try:
                requeue_dead_dispatch(
                    ctx.db,
                    ctx.tenant_id,
                    dispatch_id=sent.dispatch_id,
                    actor_id=str(ctx.actor.id),
                    reason="try again",
                )
            except RequeueRefused as exc:
                raise ActionRefused(REFUSED["may_have_arrived"]) from exc
        else:  # refused for good: a new sending of the same words
            key = f"inbox:{message.id}:again"
            _queue(ctx.db, ctx.tenant_id, message, row, key, named)


def link_customer(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """A person says who an unknown sender is. The address goes to that person
    in Party only where the box is ticked, never by itself."""
    row = locked(ctx, record_id)
    port = ports.customer_port()
    if port is None:
        raise ActionRefused(REFUSED["no_customers"])
    customer_id = UUID(str(values["customer"]))
    if not ctx.can("customers.read") or not port.exists(
        ctx.db, ctx.tenant_id, customer_id
    ):
        raise ActionRefused(REFUSED["customer"])
    why = str(values.get("why") or "").strip()
    if not why:
        raise ActionRefused(REFUSED["why"])
    before = row.customer_id
    if before == customer_id:
        return
    if before is not None:
        if not ctx.can("inbox.administer"):
            raise ActionRefused(REFUSED["replace_right"])
        # what they wrote from their own sign-in stays theirs
        if ctx.db.scalar(
            sa.select(Message.id)
            .where(
                Message.tenant_id == ctx.tenant_id,
                Message.conversation_id == row.id,
                Message.direction == Direction.INBOUND.value,
                Message.author_id.is_not(None),
            )
            .limit(1)
        ):
            raise ActionRefused(REFUSED["customer_wrote"])
    row.customer_id = customer_id
    ports.tickets_follow(ctx.db, ctx.tenant_id, row.id, customer_id)
    names = port.names(
        ctx.db, ctx.tenant_id, [i for i in (before, customer_id) if i is not None]
    )
    was = f" (was {names.get(before, before)})" if before is not None else ""
    _write(
        ctx.db,
        ctx.tenant_id,
        row,
        Direction.INTERNAL,
        f"Linked to {names.get(customer_id, customer_id)}{was}: {why}",
        ref=str(ctx.key or uuid4()),
        author=ctx.actor.id,
        at=ctx.now,
    )
    form = contact_form(row.channel)
    if values.get("add_address") and row.contact and form:
        port.add_address(ctx, customer_id, form, row.contact)
    ctx.db.flush()


def suggested_customer(ctx: ListContext, record_id: UUID) -> Mapping[str, str]:
    """The one customer the sender's address or number belongs to, shown in the
    box before anything is linked."""
    # every question, or the kernel refuses the opening; all are new answers
    opened = {"customer": "", "why": "", "add_address": ""}
    row = ctx.db.get(Conversation, record_id)
    port = ports.customer_port()
    if row is None or row.tenant_id != ctx.tenant_id or port is None:
        return opened
    form = contact_form(row.channel)
    if not (form and row.contact and ctx.can("customers.read")):
        return opened
    found = port.of_contact(ctx.db, ctx.tenant_id, form, row.contact)
    if found is None or found == row.customer_id:
        return opened
    return {**opened, "customer": str(found)}


def priority(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    working(ctx, record_id).priority = Priority(str(values["level"])).value


def labels(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    words = str(values.get("label_words") or "").split(",")
    row = working(ctx, record_id)
    row.tags = [w.strip() for w in words if w.strip()] or None
    row.labelled_at = ctx.now


def mute(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    working(ctx, record_id).muted = True
    silence.settle(ctx.db, ctx.tenant_id, record_id, "muted", ctx.now)


def unmute(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    working(ctx, record_id).muted = False


def to_team(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    working(ctx, record_id)
    _assignment().to_team(ctx, record_id, UUID(str(values["queue"])))


def sending_connections(ctx: ListContext) -> list[tuple[str, str]]:
    """What a new message can go by now; nothing for who may not write first."""
    if not ctx.can(WRITE_FIRST):
        return []
    return [
        (str(one.id), f"{one.name} ({one.channel.name})")
        for one in listed.offered(ctx.db, ctx.tenant_id, "service")
    ]


def _addresses(
    db: Session, tenant_id: UUID, party_id: UUID, channel: listed.Channel
) -> list[listed.Held]:
    held = listed.person_addresses(db, tenant_id, party_id, channel.code)
    if not held and channel.address == listed.PHONE:
        held = listed.person_addresses(db, tenant_id, party_id, "sms")
    return held


def _write_first(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    """A new message to a customer, on the connection staff chose."""
    if not ctx.can(WRITE_FIRST):
        raise ActionRefused(REFUSED["no_write_first"])
    db, tenant_id = ctx.db, ctx.tenant_id
    port = ports.customer_port()
    if port is None:
        raise ActionRefused(REFUSED["no_customers"])
    if not values.get("customer"):
        raise ActionRefused(REFUSED["customer"])
    customer = UUID(str(values["customer"]))
    party_id = port.party_of(db, tenant_id, customer)
    if party_id is None:
        raise ActionRefused(REFUSED["customer"])
    chosen = str(values.get("connection") or "")
    connection = next(
        (
            one
            for one in listed.offered(db, tenant_id, "service")
            if str(one.id) == chosen
        ),
        None,
    )
    if connection is None or ports.channel_port() is None:
        raise ActionRefused(REFUSED["no_channel"])
    code = connection.channel.code
    held = _addresses(db, tenant_id, party_id, connection.channel)
    if not held:
        raise ActionRefused(REFUSED["no_address"])
    address = held[0].value
    if code == "whatsapp":  # the provider names the sender without the plus
        address = address.lstrip("+")
    body = str(values.get("body") or "").strip()
    template = None
    if connection.channel.approved_text:
        if body:  # it would be dropped without a word
            raise ActionRefused(REFUSED["only_approved"])
        template, body = _approved(db, tenant_id, code, values)
    elif not body:
        raise ActionRefused(REFUSED["empty"])
    before = db.scalar(
        sa.select(Conversation.account_scope)
        .where(
            Conversation.tenant_id == tenant_id,
            Conversation.connection_id == connection.id,
            Conversation.channel == code,
        )
        .order_by((Conversation.contact == address).desc(), Conversation.id)
        .limit(1)
    )
    reference = str(ctx.key or uuid4())
    row = create_conversation(
        db,
        tenant_id=tenant_id,
        identity=InboundIdentity(
            channel=code,
            account_scope=before or str(connection.id),
            contact=address,
            body=body,
            supplied_message_ref=reference,
        ),
        subject=str(values.get("title") or "").strip() or None,
    )
    # one address may be two customers': what is said to one of them must never
    # land where the other reads it
    if row.customer_id not in (None, customer):
        raise ActionRefused(REFUSED["other_customer"])
    if row.customer_id is None and row.first_message_at is not None:
        form = contact_form(code)
        if not form or customer != port.of_contact(
            db, tenant_id, form, address, proved_only=True
        ):
            raise ActionRefused(REFUSED["link_first"])
    if row.status == Status.RESOLVED.value:
        _open_again(ctx, row)
    row.customer_id = customer
    ports.tickets_follow(db, tenant_id, row.id, customer)
    row.connection_id = connection.id
    if values.get("ticket") and _link_ticket(ctx, row, values) not in (None, customer):
        raise ActionRefused(REFUSED["ticket_of_other"])
    if not said_already(db, tenant_id, row, reference):
        send_reply(
            db,
            tenant_id,
            row,
            body,
            ref=reference,
            author=ctx.actor.id,
            at=ctx.now,
            template=template,
        )
    return row.id


def _open_again(ctx: ListContext, row: Conversation) -> None:
    """There is one conversation for an address: writing to it after it ended is
    its declared step "reopen", by this person, in the same save."""
    was = row.status
    with acting(ctx.db, module, Conversation, "reopen"):
        transition_conversation_status(
            ctx.db,
            tenant_id=ctx.tenant_id,
            conversation_id=row.id,
            expected=Status.RESOLVED,
            requested=Status.OPEN,
            reason=None,
            occurred_at=ctx.now,
        )
    note_move(ctx.db, row, was, ctx.now, person_id=ctx.actor.id, cause="person")


def _link_ticket(
    ctx: ListContext, row: Conversation, values: Mapping[str, Any]
) -> UUID | None:
    """Keep the conversation on the ticket; the ticket's customer."""
    tickets = ports.ticket_port()
    if tickets is None:
        raise ActionRefused(REFUSED["no_tickets"])
    return tickets.link(
        ctx, ticket_id=UUID(str(values["ticket"])), conversation_id=row.id
    )


def start(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """With a connection chosen: a new message to a customer. Without: a
    conversation staff begin by hand with a note, and nothing is sent."""
    if values.get("connection"):
        return _write_first(ctx, values)
    body = str(values.get("body") or "").strip()
    if not body:
        raise ActionRefused(REFUSED["empty"])
    reference = str(ctx.key or uuid4())
    identity = InboundIdentity(
        channel=BY_HAND,
        account_scope=BY_HAND,
        contact=None,
        supplied_thread_ref=reference,
    )
    row = create_conversation(
        ctx.db,
        tenant_id=ctx.tenant_id,
        identity=identity,
        subject=str(values.get("title") or "").strip() or None,
    )
    if values.get("customer"):
        port = ports.customer_port()
        customer = UUID(str(values["customer"]))
        if port is None or not port.exists(ctx.db, ctx.tenant_id, customer):
            raise ActionRefused(REFUSED["gone"])
        row.customer_id = customer
    if values.get("ticket"):
        theirs = _link_ticket(ctx, row, values)
        if row.customer_id is None:
            row.customer_id = theirs
    _write(
        ctx.db,
        ctx.tenant_id,
        row,
        Direction.INTERNAL,
        body,
        ref=reference,
        author=ctx.actor.id,
        at=ctx.now,
    )
    return row.id


def make_ticket(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    port = ports.ticket_port()
    if port is None:
        raise ActionRefused(REFUSED["no_tickets"])
    locked(ctx, record_id)
    port.open(ctx, conversation_id=record_id, title=values["title"])


def later(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """Keep a reply for its time."""
    row = locked(ctx, UUID(str(values["conversation_id"])))
    body = str(values.get("body") or "").strip()
    send_at = values.get("send_at")
    if not body:
        raise ActionRefused(REFUSED["empty"])
    if not row.contact:
        raise ActionRefused(REFUSED["no_address"])
    if not isinstance(send_at, datetime) or send_at <= ctx.now:
        raise ActionRefused(REFUSED["until"])
    ctx.db.add(
        LaterReply(
            id=record_id,
            tenant_id=ctx.tenant_id,
            body=body,
            conversation_id=row.id,
            send_at=send_at,
            author_id=ctx.actor.id,
            status=LaterStatus.WAITING.value,
        )
    )
    ctx.db.flush()
    return record_id


def _cancel(
    ctx: ListContext,
    record_id: UUID,
    *,
    key: Key,
    reason: str,
    day: date | None,
    values: Mapping[str, Any],
) -> Answer:
    row = ctx.db.get(LaterReply, record_id, with_for_update=True)
    waiting = (LaterStatus.WAITING.value, LaterStatus.CANCELLED.value)
    if row is None or row.tenant_id != ctx.tenant_id or row.status not in waiting:
        raise ActionRefused(REFUSED["status"])
    repeated = row.status == LaterStatus.CANCELLED.value
    row.status = LaterStatus.CANCELLED.value
    ctx.db.flush()
    return Answer(
        ALREADY_DONE if repeated else DONE,
        record_id,
        str(ctx.actor.id),
        ctx.now,
        row.status,
    )


def _assignment() -> ports.AssignmentPort:
    port = ports.assignment_port()
    if port is None:
        raise ActionRefused(REFUSED["no_assignment"])
    return port


NOTHING_WAITS = T("inbox.refused.have_it", "No reminder is waiting to be stopped here.")


def have_it(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    working(ctx, record_id)
    if not hold_road.take(
        ctx.db, ctx.tenant_id, "conversation", str(record_id), ctx.actor.id, ctx.now
    ):
        raise ActionRefused(NOTHING_WAITS)


def take(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    working(ctx, record_id)
    _assignment().assign(ctx, record_id, UUID(str(values["queue"])), ctx.actor.id)


def assign(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    working(ctx, record_id)
    _assignment().assign(
        ctx, record_id, UUID(str(values["queue"])), UUID(str(values["person"]))
    )


def release(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    working(ctx, record_id)
    _assignment().release(ctx, record_id)


def queues(ctx: ListContext) -> list[tuple[str, str]]:
    port = ports.assignment_port()
    return port.queues(ctx) if port else []


def people(ctx: ListContext) -> list[tuple[str, str]]:
    port = ports.assignment_port()
    return port.people(ctx) if port else []


def outcomes(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """The words the conversation's team closes with."""
    port = ports.assignment_port()
    if port is None:
        return []
    words, _tag, _record = port.closing(ctx.db, ctx.tenant_id, record_id)
    return [Suggestion(word, word) for word in words]


def _closing_needs(ctx: ListContext, row: Conversation) -> str | None:
    """The key of `REFUSED` for what the team still asks before closing."""
    port = ports.assignment_port()
    if port is None:
        return None
    words, tag, record = port.closing(ctx.db, ctx.tenant_id, row.id)
    if words and row.outcome not in words:
        return "needs_outcome"
    if tag and not _labelled(ctx, row):
        return "needs_tag"
    if record and not _made(ctx, row):
        return "needs_record"
    return None


def _last_end(ctx: ListContext, row: Conversation) -> datetime | None:
    """When the conversation last ended; empty for one that never did."""
    return ctx.db.scalar(
        sa.select(sa.func.max(ConversationMove.moved_at)).where(
            ConversationMove.tenant_id == ctx.tenant_id,
            ConversationMove.conversation_id == row.id,
            ConversationMove.to_status == Status.RESOLVED.value,
        )
    )


def _labelled(ctx: ListContext, row: Conversation) -> bool:
    """A label put on since the conversation last ended."""
    if not row.tags:
        return False
    since = _last_end(ctx, row)
    return since is None or (row.labelled_at is not None and row.labelled_at > since)


def _made(ctx: ListContext, row: Conversation) -> bool:
    """A ticket or lead made since the conversation last ended. Nobody there who
    can make one: nothing is asked."""
    try:
        makers: Any = active_contributions(MADE_POINT)
    except ContributionError:
        makers = ()
    if not makers:
        return True
    since = _last_end(ctx, row)
    return any(one.target.made(ctx.db, ctx.tenant_id, row.id, since) for one in makers)


def set_outcome(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    chosen = str(values.get("closed_as") or "")
    if chosen not in {one.value for one in outcomes(ctx, record_id)}:
        raise ActionRefused(REFUSED["needs_outcome"])
    working(ctx, record_id).outcome = chosen


def _move(target: Status):
    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: date | None,
        values: Mapping[str, Any],
    ) -> Answer:
        row = locked(ctx, record_id)
        why = None
        if key.kind == "job":  # looked at again under the lock
            if target is Status.OPEN and not (
                row.status == Status.SNOOZED.value
                and row.snoozed_until is not None
                and row.snoozed_until <= ctx.now
            ):
                raise ActionRefused(REFUSED["status"])
            if target is Status.RESOLVED:
                if not silent(ctx.db, ctx.tenant_id, ctx.now, only=record_id):
                    raise ActionRefused(REFUSED["status"])
                why = "no_answer"
        until = values.get("snoozed_until")
        if target is Status.SNOOZED and (until is None or until <= ctx.now):
            raise ActionRefused(REFUSED["until"])
        repeated = row.status == target.value and target is not Status.SNOOZED
        # asked of a person who closes; a job and a rule are asked nothing
        if target is Status.RESOLVED and not repeated and key.kind != "job":
            if ctx.actor is not None and (missing := _closing_needs(ctx, row)):
                raise ActionRefused(REFUSED[missing])
        was = row.status
        try:
            moved = transition_conversation_status(
                ctx.db,
                tenant_id=ctx.tenant_id,
                conversation_id=record_id,
                expected=Status(row.status),
                requested=target,
                reason=why,
                occurred_at=ctx.now,
                snoozed_until=until if target is Status.SNOOZED else None,
            )
        except InvalidTransitionError as exc:
            raise ActionRefused(REFUSED["status"]) from exc
        by = None if key.kind == "job" or ctx.actor is None else ctx.actor.id
        note_move(
            ctx.db,
            moved,
            was,
            ctx.now,
            person_id=by,
            cause="job" if key.kind == "job" else "person" if by else "rule",
        )
        if target is not Status.OPEN:
            silence.settle(ctx.db, ctx.tenant_id, record_id, target.value, ctx.now)
        return Answer(
            ALREADY_DONE if repeated else DONE,
            record_id,
            ctx.actor_id,
            ctx.now,
            moved.status,
        )

    return run


def _by_the_job(target: LaterStatus) -> Any:
    """The waiting reply's own step: taken by the job that sent it or could not."""

    def run(
        ctx: ListContext,
        record_id: UUID,
        *,
        key: Key,
        reason: str,
        day: date | None,
        values: Mapping[str, Any],
    ) -> Answer:
        if key.kind != "job":
            raise ActionRefused(REFUSED["by_job"])
        row = ctx.db.get(LaterReply, record_id, with_for_update=True)
        assert row is not None
        row.status = target.value
        ctx.db.flush()
        return Answer(DONE, record_id, ctx.actor_id, ctx.now, target.value)

    return run


def wire() -> None:
    """Once, after the module's manifest is built (it declares the actions)."""
    for code, (target, _label, _from) in MOVES.items():
        # no value moves, which is what lets a step ``follows``
        carried_by(Conversation, code, _move(target), inside=True, moves_value=False)
    carried_by(LaterReply, "cancel", _cancel, inside=True)
    # the job's steps (`screens.due`); nobody presses them
    for code, later_status in (
        ("sent", LaterStatus.SENT),
        ("not_sent", LaterStatus.NOT_SENT),
    ):
        carried_by(
            LaterReply,
            code,
            _by_the_job(later_status),
            inside=True,
            moves_value=False,
        )


__all__ = ["REFUSED", "wire"]
