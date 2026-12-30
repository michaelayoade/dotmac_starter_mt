"""The pages of conversations, messages and channels, of their definitions."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.dataset_query import (
    QueryFilter,
    among,
    among_mine,
    computed,
    desc,
    one_of,
)
from dotmac_kernel.datasets import ColumnType, Viewer
from dotmac_kernel.doctype_resource import resource
from dotmac_kernel.lists import ActionField, FilterSpec, ListContext, TabSpec
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection, RelationSpec
from dotmac_kernel.suggestions import SuggestedOptions, suggested
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_party import MERGE_RIGHT, opening_rights
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Message,
    facts,
    silence,
)
from dotmac_inbox.lifecycle import Direction
from dotmac_inbox.models import (
    VISIT_REF,
    Channel,
    ChatRating,
    Conversation,
    LaterReply,
    Priority,
    ReadyAnswer,
    SavedSteps,
    answers_them,
)
from dotmac_inbox.screens import (
    channels,
    commands,
    ends,
    ports,
    records,
    same_contact,
    saved_steps,
    unread,
)
from dotmac_inbox.screens.definitions import (
    ADMINISTER,
    RUNNING,
    SEND_COPY,
    WORK,
)
from dotmac_inbox.webchat import ratings
from dotmac_inbox.webchat import staff as chat_staff
from dotmac_inbox.webchat.common import chat_off

READ = "inbox.read"
CUSTOMERS = "customers.read"


def _customers(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    port = ports.customer_port()
    if port is None:
        return {}
    held = {
        row[0]: row[1]
        for row in db.execute(
            select(Conversation.id, Conversation.customer_id).where(
                Conversation.tenant_id == scope.tenant_id,
                Conversation.id.in_(ids),
                Conversation.customer_id.is_not(None),
            )
        )
    }
    names = port.names(db, scope.tenant_id, list(held.values()))
    return {one: names.get(customer, "") for one, customer in held.items()}


def _channel_state(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    """Says so where no channel in use matches the conversation's, and where
    staff wrote it by hand."""
    connected = {
        (row[0], row[1])
        for row in db.execute(
            select(Channel.sort, Channel.address).where(
                Channel.tenant_id == scope.tenant_id, Channel.active.is_(True)
            )
        )
    }
    rows = db.execute(
        select(
            Conversation.id,
            Conversation.channel,
            Conversation.account_scope,
            Conversation.status,
        ).where(Conversation.tenant_id == scope.tenant_id, Conversation.id.in_(ids))
    ).all()
    # a website chat comes in by the integrator's visitor door
    off = any(row[1] == "webchat" for row in rows) and chat_off(db, scope.tenant_id)
    said = {}
    for one, channel, account, status in rows:
        if channel == channels.BY_HAND:
            said[one] = "Written by staff: nothing is sent"
        elif channel != "webchat":
            said[one] = (
                "" if (channel, account) in connected else "No channel connected"
            )
        elif off and status in RUNNING:
            said[one] = "The visitor can't read this: web chat is off"
        else:
            said[one] = ""
    return said


def _holders(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    port = ports.assignment_port()
    return port.holders(db, scope, ids) if port else {}


def _places(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, int]:
    port = ports.assignment_port()
    return port.places(db, scope, ids) if port else {}


def _labels(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    rows = db.execute(
        select(Conversation.id, Conversation.tags).where(
            Conversation.tenant_id == scope.tenant_id, Conversation.id.in_(ids)
        )
    )
    return {row[0]: ", ".join(row[1] or ()) for row in rows}


_WORDS = (
    *commands.REFUSED.values(),
    *saved_steps.REFUSED.values(),
    *chat_staff.REFUSED.values(),
    *same_contact.REFUSED.values(),
)
#: A file added on the page, sent with this message.
_WITH_FILE = ActionField(
    "with_file",
    T("inbox.conversation.with_file", "With a file"),
    "select",
    False,
    SuggestedOptions(suggested("With a file", of=commands.waiting_files)),
)
_BODY = ActionField(
    "body",
    T("inbox.conversation.message", "Message"),
    "textarea",
    required=True,
    max_length=20000,
)
_QUEUE = ActionField(
    "queue",
    T("inbox.conversation.queue", "Team"),
    "select",
    True,
    commands.queues,
)


def _times(db: Session, scope: TenantScope, ids: Sequence[UUID]) -> Sequence[Any]:
    """Per conversation: when they first wrote, and when we first answered."""
    here = (
        Message.tenant_id == scope.tenant_id,
        Message.conversation_id.in_(ids),
    )
    asked = dict(
        db.execute(
            sa.select(Message.conversation_id, sa.func.min(Message.occurred_at))
            .where(*here, Message.direction == Direction.INBOUND.value)
            .group_by(Message.conversation_id)
        ).all()
    )
    answered: dict[UUID, datetime] = {}
    # a person's answer that really went: what a rule or the system sent is not
    # one, nor a send that failed or still waits
    for message in db.execute(
        sa.select(
            Message.id,
            Message.conversation_id,
            Message.channel,
            Message.occurred_at,
        )
        .where(
            *here,
            Message.direction == Direction.OUTBOUND.value,
            Message.author_id.is_not(None),
            answers_them(),
        )
        .order_by(Message.occurred_at, Message.id)
    ):
        best = answered.get(message.conversation_id)
        if best is not None and facts._aware(message.occurred_at) >= facts._aware(best):
            continue  # typed after one had gone
        went = facts.went_at(db, scope.tenant_id, message)
        if went is not None and (
            best is None or facts._aware(went) < facts._aware(best)
        ):
            answered[message.conversation_id] = went
    return [(one, asked.get(one), answered.get(one)) for one in asked]


def _answered_in(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, Decimal]:
    """Hours, by the inbox's calendar, from their first message to our first
    answer. Nothing where we never answered, or wrote first."""
    return {
        conversation: _hours(db, scope.tenant_id, asked, answered)
        for conversation, asked, answered in _times(db, scope, ids)
        if asked is not None and answered is not None and answered >= asked
    }


def _solved_in(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, Decimal]:
    rows = db.execute(
        sa.select(
            Conversation.id, Conversation.first_message_at, Conversation.resolved_at
        ).where(
            Conversation.tenant_id == scope.tenant_id,
            Conversation.id.in_(ids),
            Conversation.resolved_at.is_not(None),
            Conversation.first_message_at.is_not(None),
        )
    )
    return {
        conversation: _hours(db, scope.tenant_id, first, resolved)
        for conversation, first, resolved in rows
    }


def _hours(db: Session, tenant_id: UUID, since: datetime, until: datetime) -> Decimal:
    if until.tzinfo is None:
        until = until.replace(tzinfo=UTC)
    return Decimal(str(round(silence._waited(db, tenant_id, since, until), 2)))


def _window_open(record: Mapping[str, Any]) -> bool:
    return record.get("reply_window") != "closed"


def _window_closed(record: Mapping[str, Any]) -> bool:
    return record.get("reply_window") == "closed"


def _answerable(record: Mapping[str, Any]) -> bool:
    """A review is not answered from here."""
    return record.get("channel") != "review"


def _windows(
    db: Session, scope: TenantScope, ids: Sequence[UUID], viewer: Viewer
) -> Mapping[UUID, str]:
    now = datetime.now(UTC)
    rows = db.scalars(
        sa.select(Conversation).where(
            Conversation.tenant_id == scope.tenant_id, Conversation.id.in_(ids)
        )
    )
    return {
        row.id: "closed"
        if commands.why_not(db, scope.tenant_id, row, now) == "window"
        else "open"
        for row in rows
    }


_ACTIONS = (
    action(
        "reply",
        T("inbox.conversation.reply", "Reply"),
        WORK,
        commands.reply,
        drawn_for=_answerable,
        applies_to=_window_open,
        unavailable=T(
            "inbox.conversation.reply.closed",
            "The customer has been silent too long: reply with a template.",
        ),
        ask=(
            ActionField(
                "body",
                T("inbox.conversation.message", "Message"),
                "textarea",
                max_length=20000,
            ),
            ActionField(
                "answer",
                T("inbox.conversation.answer", "Ready answer"),
                "select",
                False,
                commands.answers,
            ),
            _WITH_FILE,
        ),
        refusals=_WORDS,
    ),
    action(
        "reply_template",
        T("inbox.conversation.reply_template", "Reply with a template"),
        WORK,
        commands.reply_template,
        ask=(
            ActionField(
                "template",
                T("inbox.conversation.template", "Template"),
                "select",
                True,
                commands.templates,
            ),
            ActionField(
                "value",
                T("inbox.conversation.template_value", "Value"),
                "text",
                False,
                max_length=900,
            ),
        ),
        drawn_for=_answerable,
        applies_to=_window_closed,
        unavailable=T(
            "inbox.conversation.reply_template.open",
            "Write freely: the customer wrote recently.",
        ),
        refusals=_WORDS,
    ),
    action(
        "try_again",
        T("inbox.conversation.try_again", "Send failed replies again"),
        WORK,
        commands.try_again,
        confirm=T("inbox.conversation.try_again.effect", "They are sent once more."),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "note",
        T("inbox.conversation.note", "Internal note"),
        WORK,
        commands.note,
        ask=(
            _BODY,
            _WITH_FILE,
            ActionField(
                "mention",
                T("inbox.conversation.mention", "Mention"),
                "select",
                False,
                commands.mentionable,
            ),
        ),
        refusals=_WORDS,
    ),
    action(
        "send_copy",
        T("inbox.conversation.send_copy", "Send by e-mail"),
        SEND_COPY,
        commands.send_copy,
        ask=(
            ActionField(
                "address",
                T("inbox.conversation.send_copy.to", "To"),
                "text",
                max_length=254,
            ),
        ),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "have_it",
        T("inbox.conversation.have_it", "I have it"),
        WORK,
        commands.have_it,
        confirm=T(
            "inbox.conversation.have_it.effect", "It is recorded that you have it."
        ),
        more=True,
        applies_to=records.reminder_waits_on,
        refusals=(commands.NOTHING_WAITS,),
    ),
    action(
        "take",
        T("inbox.conversation.take", "Take"),
        WORK,
        commands.take,
        ask=(_QUEUE,),
        refusals=_WORDS,
    ),
    action(
        "assign",
        T("inbox.conversation.assign", "Hand over"),
        WORK,
        commands.assign,
        ask=(
            _QUEUE,
            ActionField(
                "person",
                T("inbox.conversation.person", "To"),
                "select",
                True,
                commands.people,
            ),
        ),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "to_team",
        T("inbox.conversation.to_team", "Give to a team"),
        WORK,
        commands.to_team,
        ask=(_QUEUE,),
        refusals=_WORDS,
    ),
    action(
        "priority",
        T("inbox.conversation.priority", "Priority"),
        WORK,
        commands.priority,
        ask=(
            ActionField(
                "level",
                T("inbox.conversation.level", "Priority"),
                "select",
                True,
                tuple(
                    (p.value, T(f"inbox.priority.{p.value}", p.value.title()))
                    for p in Priority
                ),
            ),
        ),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "labels",
        T("inbox.conversation.labels", "Labels"),
        WORK,
        commands.labels,
        ask=(
            ActionField(
                "label_words",
                T("inbox.conversation.label_words", "Labels (separated by commas)"),
                "text",
                max_length=500,
            ),
        ),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "saved_steps",
        T("inbox.conversation.saved_steps", "Saved steps"),
        WORK,
        saved_steps.do,
        ask=(
            ActionField(
                "steps",
                T("inbox.conversation.saved_steps.which", "Steps"),
                "select",
                True,
                saved_steps.choices,
            ),
        ),
        refusals=(*_WORDS, *saved_steps.REFUSED.values()),
    ),
    action(
        "outcome",
        T("inbox.conversation.outcome", "Outcome"),
        WORK,
        commands.set_outcome,
        ask=(
            ActionField(
                "closed_as",
                T("inbox.conversation.outcome.which", "Outcome"),
                "select",
                True,
                SuggestedOptions(suggested("Outcome", of=commands.outcomes)),
            ),
        ),
        confirm=T("inbox.conversation.outcome.effect", "The outcome is replaced."),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "mute",
        T("inbox.conversation.mute", "Mute"),
        WORK,
        commands.mute,
        confirm=T("inbox.conversation.mute.effect", "New messages make no sound."),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "unmute",
        T("inbox.conversation.unmute", "Sound on"),
        WORK,
        commands.unmute,
        confirm=T("inbox.conversation.unmute.effect", "New messages are heard."),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "release",
        T("inbox.conversation.release", "Back to the queue"),
        WORK,
        commands.release,
        confirm=T("inbox.conversation.release.effect", "Nobody holds it then."),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "link_customer",
        T("inbox.conversation.link_customer", "Link to a customer"),
        WORK,
        commands.link_customer,
        now=commands.suggested_customer,
        confirm=T(
            "inbox.conversation.link_customer.effect",
            "The customer will see this conversation and its messages in their "
            "portal. Link only if you are sure it is theirs. "
            "An earlier customer no longer sees it.",
        ),
        ask=(
            ActionField(
                "customer",
                T("inbox.conversation.customer", "Customer"),
                "record",
                True,
                record="customer",
            ),
            ActionField(
                "why",
                T("inbox.conversation.why", "Reason"),
                "textarea",
                True,
                max_length=500,
            ),
            ActionField(
                "add_address",
                T("inbox.conversation.add_address", "Add the address to them"),
                "checkbox",
            ),
        ),
        refusals=_WORDS,
    ),
    action(
        "same_contact",
        T("inbox.conversation.same_contact", "This is …"),
        (WORK, MERGE_RIGHT),
        same_contact.same_contact,
        ask=(
            ActionField(
                "who",
                T("inbox.conversation.same_contact.who", "Who they are"),
                "record",
                True,
                record="party.party",
            ),
            ActionField(
                "why",
                T("inbox.conversation.why", "Reason"),
                "textarea",
                True,
                max_length=500,
            ),
        ),
        works_out=same_contact.preview,
        applies_to=same_contact.has_address,
        unavailable=same_contact.REFUSED["no_address"],
        confirm=T(
            "inbox.conversation.same_contact.effect",
            "Joining two people can't be undone.",
        ),
        tone="negative",
        more=True,
        refusals=_WORDS,
    ),
    action(
        "mark_unread",
        T("inbox.conversation.mark_unread", "Mark as unread"),
        READ,
        unread.mark_unread,
        confirm=T(
            "inbox.conversation.mark_unread.effect", "It shows as unread for you."
        ),
        more=True,
        refusals=_WORDS,
    ),
    action(
        "make_ticket",
        T("inbox.conversation.make_ticket", "Make a ticket"),
        WORK,
        commands.make_ticket,
        ask=(
            ActionField(
                "title",
                T("inbox.conversation.ticket_title", "Ticket subject"),
                "text",
                True,
                max_length=255,
            ),
        ),
        refusals=_WORDS,
    ),
    action(
        "chat_name",
        T("inbox.conversation.chat_name", "My name in website chats"),
        WORK,
        chat_staff.chat_name,
        ask=(chat_staff.NAME_FIELD,),
        applies_to=chat_staff.is_web_chat,
        unavailable=chat_staff.REFUSED["not_a_chat"],
        more=True,
        refusals=_WORDS,
    ),
    action(
        "block_chat",
        T("inbox.conversation.block_chat", "Block this visitor's chat"),
        WORK,
        chat_staff.block,
        confirm=T(
            "inbox.conversation.block_chat.effect", "The chat takes nothing more."
        ),
        applies_to=chat_staff.is_web_chat,
        unavailable=chat_staff.REFUSED["not_a_chat"],
        more=True,
        refusals=_WORDS,
    ),
    action(
        "unblock_chat",
        T("inbox.conversation.unblock_chat", "Unblock this chat"),
        WORK,
        chat_staff.unblock,
        confirm=T("inbox.conversation.unblock_chat.effect", "It takes messages again."),
        applies_to=chat_staff.is_web_chat,
        unavailable=chat_staff.REFUSED["not_a_chat"],
        more=True,
        refusals=_WORDS,
    ),
)


def _of_visit(scope: Any, value: str) -> Any:
    """The conversations written in from one visit."""
    return sa.select(Message.conversation_id).where(
        Message.tenant_id == scope.tenant_id,
        Message.supplied_message_ref.startswith(
            f"{VISIT_REF}{UUID(value)}:", autoescape=True
        ),
    )


def _of_ticket(scope: TenantScope, value: str) -> Any:
    port = ports.ticket_port()
    if port is None:
        return sa.select(Conversation.id).where(sa.false())
    return port.conversations(scope.tenant_id, UUID(value))


def _sorts(ctx: ListContext) -> list[tuple[str, str]]:
    return [*channels.sorts(), (channels.BY_HAND, "By hand")]


_START = (
    ActionField(
        "customer",
        T("inbox.conversation.customer", "Customer"),
        "record",
        record="customer",
    ),
    ActionField(
        "ticket", T("inbox.conversation.ticket", "Ticket"), "record", record="ticket"
    ),
    ActionField("title", T("inbox.conversation.subject", "Subject"), max_length=255),
    ActionField(
        "connection",
        T("inbox.conversation.send_by", "Send by"),
        "select",
        False,
        commands.sending_connections,
    ),
    ActionField(
        "template",
        T("inbox.conversation.template", "Template"),
        "select",
        False,
        commands.templates,
    ),
    ActionField(
        "value", T("inbox.conversation.template_value", "Value"), max_length=1000
    ),
    ActionField(
        "body",
        T("inbox.conversation.text", "Message or note"),
        "textarea",
        max_length=20000,
    ),
)
#: The filters a customer's and a ticket's page prefill and list by.
_BY_RECORD = tuple(
    FilterSpec(key, T(f"inbox.conversation.{key}", label), common=False, record=key)
    for key, label in (
        ("customer", "Customer"),
        ("ticket", "Ticket"),
        ("visit", "Visit"),
    )
)


CONVERSATIONS = resource(
    Conversation,
    # and what the party asks where a contact's person is looked for
    asks_rights=lambda: {
        *opening_rights(),
        *rights_where_installed(
            "inbox.administer",
            "inbox.write_first",
            "ticketing.read",
            "payables.supplier.read",
            "sales.lead.read",
            # "Make a lead", sales' button on this page
            "sales.lead_enquiry.change",
            # "Same person" counts each opener's records, the sign-up's among them
            "campaigns.news_signup.read",
        )(),
    },
    create=commands.start,
    changes=False,
    ask=_START,
    actions=_ACTIONS,
    refusals=_WORDS,
    sections=(
        EntriesSection(
            "messages",
            T("inbox.conversation.messages", "Messages"),
            records.message_entries,
            read=READ,
            add=("reply", "note"),
            position=10,
        ),
        EntriesSection(
            "web_chat",
            T("inbox.conversation.web_chat", "Web chat"),
            chat_staff.chat_entries,
            read=READ,
            position=11,
        ),
        EntriesSection(
            "files",
            T("inbox.conversation.files", "Files"),
            records.file_entries,
            read=READ,
            position=12,
        ),
    ),
    badges=("status",),
    order=(desc("last_message_at"),),
    opened=unread.opened,
    computed=(
        computed("unread", "Unread", unread.column, type=ColumnType.BOOLEAN),
        computed(
            "reminder_waits",
            "Reminder waiting",
            records.reminder_waits,
            type=ColumnType.BOOLEAN,
        ),
        computed("customer_name", "Customer", _customers, permission=CUSTOMERS),
        computed("holder", "Assigned to", _holders),
        computed("queue_place", "Place in queue", _places, type=ColumnType.INTEGER),
        computed("channel_state", "Connection", _channel_state),
        computed("labels", "Labels", _labels),
        computed("reply_window", "Free reply", _windows),
        computed(
            "first_answer_hours",
            "Hours to first answer",
            _answered_in,
            type=ColumnType.DECIMAL,
        ),
        computed("solved_hours", "Hours to solve", _solved_in, type=ColumnType.DECIMAL),
    ),
    saved_filters=(
        QueryFilter("customer", "equals", ("customer_id",)),
        among("ticket", _of_ticket),
        among("visit", _of_visit),
        among_mine("unread", unread.of_mine),
        one_of("running", open=Conversation.status.in_(RUNNING)),
        one_of("sender", unknown=Conversation.customer_id.is_(None)),
    ),
    filter_words=(
        *_BY_RECORD,
        FilterSpec(
            "channel",
            T("inbox.conversation.filter.channel", "Channel"),
            options=_sorts,
        ),
        FilterSpec(
            "unread",
            T("inbox.conversation.filter.unread", "Unread"),
            options=(("yes", T("inbox.conversation.filter.unread.yes", "Unread")),),
        ),
        FilterSpec(
            "running",
            T("inbox.conversation.filter.running", "Still running"),
            options=(("open", T("inbox.conversation.filter.running.open", "Open")),),
        ),
        FilterSpec(
            "sender",
            T("inbox.conversation.filter.sender", "Sender"),
            options=(
                (
                    "unknown",
                    T("inbox.conversation.filter.sender.unknown", "Not linked"),
                ),
            ),
        ),
    ),
    tabs=(
        TabSpec("all", T("inbox.conversation.tab.all", "All")),
        TabSpec("open", T("inbox.conversation.tab.open", "Open"), {"running": "open"}),
        TabSpec(
            "unread",
            T("inbox.conversation.tab.unread", "Unread"),
            {"unread": "yes", "running": "open"},
        ),
        TabSpec(
            "unknown",
            T("inbox.conversation.tab.unknown", "Not linked"),
            {"sender": "unknown", "running": "open"},
        ),
    ),
)

MESSAGES = resource(Message, order=(desc("occurred_at"),))
READY_ANSWERS = resource(ReadyAnswer, order=(desc("name"),), check=ends.ready_answer)
SAVED_STEPS = resource(SavedSteps, order=(desc("name"),))
LATER_REPLIES = resource(
    LaterReply,
    create=commands.later,
    changes=False,
    refusals=_WORDS,
    order=(desc("send_at"),),
    filter_words=(
        FilterSpec(
            "conversation_id",
            T("inbox.conversation.filter.conversation", "Conversation"),
            common=False,
            record="conversation",
        ),
    ),
)
LATER_ON_CONVERSATION = RelationSpec(
    "later_replies",
    T("inbox.conversation.later", "Replies for later"),
    of="conversation",
    list_code=LATER_REPLIES.code,
    filter="conversation_id",
    columns=("body", "send_at", "status"),
)
CHANNELS = resource(Channel)
# a person sees the ratings of their own chats, an administrator of all
CHAT_RATINGS = resource(
    ChatRating,
    changes=False,
    sees_all=ADMINISTER,
    own=lambda viewer: ChatRating.person_id == viewer.person_id,
    order=(desc("week"),),
    computed=(computed("comment", "Comment", ratings.comments),),
)

__all__ = [
    "CHANNELS",
    "CHAT_RATINGS",
    "CONVERSATIONS",
    "LATER_ON_CONVERSATION",
    "LATER_REPLIES",
    "MESSAGES",
    "READY_ANSWERS",
    "SAVED_STEPS",
]
