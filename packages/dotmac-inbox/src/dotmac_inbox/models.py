"""Tenant-scoped persistence for the reusable conversation aggregate."""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    day,
    flag,
    kept,
    kind,
    none,
    reference,
    whole,
)
from dotmac_kernel.doctype import text as text_field
from dotmac_kernel.models import Base, Tenant, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from dotmac_kernel.party_held import ignored, says
from dotmac_kernel.recycle_bin import BinMarked
from sqlalchemy import (
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column, relationship

SCHEMA = module_schema("inbox")
_JSON = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


class Conversation(Base, TimestampMixin, BinMarked):
    """One durable exchange with an external party through one channel."""

    __tablename__ = "conversations"
    __table_args__ = (
        sa.CheckConstraint(
            "supplied_thread_ref IS NULL OR trim(supplied_thread_ref) <> ''",
            name="ck_conversations_supplied_thread_ref_nonblank",
        ),
        sa.CheckConstraint(
            "trim(coalesce(contact, '')) <> '' OR "
            "trim(coalesce(transport_thread_ref, '')) <> '' OR "
            "trim(coalesce(supplied_thread_ref, '')) <> ''",
            name="ck_conversations_identity_evidence",
        ),
        sa.CheckConstraint(
            "NOT (supplied_thread_ref IS NOT NULL "
            "AND transport_thread_ref IS NOT NULL)",
            name="ck_conversations_thread_refs_exclusive",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_conversations_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "thread_key", name="uq_conversations_tenant_thread"
        ),
        Index(
            "ix_conversations_tenant_status_activity",
            "tenant_id",
            "status",
            "last_message_at",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    account_scope: Mapped[str] = mapped_column(String(160), nullable=False)
    contact: Mapped[str | None] = mapped_column(String(320), nullable=True)
    # Who it is, once known: a customer account. Empty: an unknown sender that
    # waits to be linked by a person. Contact ways themselves stay in Party.
    customer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    #: How it ended, one of its team's words.
    #: When labels were last put on: closing asks for one of this round.
    labelled_at: Mapped[datetime | None] = mapped_column(
        sa.DateTime(timezone=True), nullable=True
    )
    outcome: Mapped[str | None] = mapped_column(String(120), nullable=True)
    # The connection it runs on: answers go by it and no other.
    connection_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    # The provider's id of the advert the conversation started from, if any.
    advert_ref: Mapped[str | None] = mapped_column(String(240), nullable=True)
    priority: Mapped[str] = mapped_column(
        String(16), nullable=False, default="normal", server_default="normal"
    )
    muted: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    continued_from_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    thread_key: Mapped[str] = mapped_column(String(512), nullable=False)
    transport_thread_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    supplied_thread_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    status_reason: Mapped[str | None] = mapped_column(String(64), nullable=True)
    subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tags: Mapped[list[str] | None] = mapped_column(_JSON, nullable=True)
    first_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_message_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    resolved_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    snoozed_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # A conversation's rows go with it through the unit of work, so each is seen
    # by the record history.
    messages: Mapped[list[Message]] = relationship(cascade="all, delete-orphan")
    later_replies: Mapped[list[LaterReply]] = relationship(cascade="all, delete")
    #: A review's stars; empty for everything else.
    stars: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)


#: A visit's technician wrote this. The customer reads it, but it answers
#: nothing: what they asked still waits.
VISIT_REF = "visit:"


def answers_them() -> sa.ColumnElement[bool]:
    """Messages of ours that may count as an answer."""
    ref = Message.supplied_message_ref
    return sa.or_(ref.is_(None), ~ref.startswith(VISIT_REF))


class Message(Base, TimestampMixin):
    """One ordered message in a conversation."""

    __tablename__ = "messages"
    __table_args__ = (
        sa.CheckConstraint(
            "supplied_message_ref IS NULL OR trim(supplied_message_ref) <> ''",
            name="ck_messages_supplied_message_ref_nonblank",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            [f"{SCHEMA}.conversations.tenant_id", f"{SCHEMA}.conversations.id"],
            name="fk_messages_conversation",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "message_key", name="uq_messages_tenant_key"),
        UniqueConstraint(
            "tenant_id",
            "conversation_id",
            "id",
            name="uq_messages_conversation_id_id",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_messages_tenant_id_id"),
        Index(
            "ix_messages_tenant_conversation_time",
            "tenant_id",
            "conversation_id",
            "occurred_at",
            "id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    direction: Mapped[str] = mapped_column(String(16), nullable=False)
    message_key: Mapped[str] = mapped_column(String(512), nullable=False)
    subject: Mapped[str | None] = mapped_column(String(255), nullable=True)
    body: Mapped[str | None] = mapped_column(Text, nullable=True)
    transport_message_ref: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    supplied_message_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    transport_observation_ref: Mapped[str | None] = mapped_column(
        String(255), nullable=True
    )
    author_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


class MessageTransportRef(Base, TimestampMixin):
    """Append-only provider correlation aliases for one domain message."""

    __tablename__ = "message_transport_refs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            [f"{SCHEMA}.messages.tenant_id", f"{SCHEMA}.messages.id"],
            name="fk_message_transport_refs_message",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "message_id",
            "transport_key",
            name="uq_message_transport_refs_tenant_message_key",
        ),
        UniqueConstraint(
            "tenant_id", "transport_key", name="uq_message_transport_refs_tenant_key"
        ),
        sa.CheckConstraint(
            "trim(raw_ref) <> ''", name="ck_message_transport_refs_raw_nonblank"
        ),
        sa.CheckConstraint(
            "scope IN ('global', 'account')",
            name="ck_message_transport_refs_scope",
        ),
        sa.CheckConstraint(
            "(scope = 'account') = (account_scope IS NOT NULL AND "
            "trim(account_scope) <> '')",
            name="ck_message_transport_refs_account_coherence",
        ),
        Index(
            "ix_message_transport_refs_tenant_message",
            "tenant_id",
            "message_id",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="RESTRICT"), nullable=False
    )
    message_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    raw_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    account_scope: Mapped[str | None] = mapped_column(String(160), nullable=True)
    transport_key: Mapped[str] = mapped_column(String(68), nullable=False)


# Read to find a provider's message again; no page shows them.
table_words.say(
    MessageTransportRef,
    written_by=(
        "dotmac_inbox.service:bind_message_transport_ref",
        "dotmac_inbox.history:import_message_transport_ref",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    shown=False,
)


class ConversationReadState(Base, TimestampMixin):
    """One operator's monotonic read cursor on one conversation."""

    __tablename__ = "conversation_read_states"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            [f"{SCHEMA}.conversations.tenant_id", f"{SCHEMA}.conversations.id"],
            name="fk_conversation_read_states_conversation",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id", "last_read_message_id"],
            [
                f"{SCHEMA}.messages.tenant_id",
                f"{SCHEMA}.messages.conversation_id",
                f"{SCHEMA}.messages.id",
            ],
            name="fk_conversation_read_states_message",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "conversation_id",
            "actor_id",
            name="uq_conversation_read_states_actor",
        ),
        Index(
            "ix_conversation_read_states_actor",
            "tenant_id",
            "actor_id",
            "last_read_at",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    actor_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    last_read_message_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    last_read_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


table_words.say(
    ConversationReadState,
    read=("inbox.read",),
    written_by=(
        "inbox.conversation.mark_unread",
        "dotmac_inbox.service:mark_conversation_read",
        "dotmac_inbox.history:import_read_state",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    sees="a person their own read marks, as the unread mark",
    goes="with its conversation, when that is removed from the bin",
)


_ALL = Use.LIST | Use.CREATE | Use.CHANGE | Use.FILE


class Priority(StrEnum):
    LOW = "low"
    NORMAL = "normal"
    HIGH = "high"
    URGENT = "urgent"


class Channel(Record):
    """One mailbox, number or page through which messages come in and go out.
    The connection itself is the integrator's."""

    __tablename__ = "channels"
    __kind__ = kind(
        "channel",
        "Channel",
        read="inbox.read",
        change="inbox.administer",
        ends="active",
        lifecycle=none("on or off"),
        sees=EVERYONE_WITH_THE_RIGHT,
        never_from_file="It connects a way messages go out. A few, set on their page.",
    )
    __table_args__ = ({"schema": SCHEMA},)

    name: Mapped[str] = text_field("Name", 120, uses=_ALL | Use.SEARCH)
    sort: Mapped[str] = text_field("Sort", 40, uses=_ALL)
    address: Mapped[str] = text_field("Address or number", 160, uses=_ALL | Use.SEARCH)
    # Empty: a reply may be sent at any time. WhatsApp allows free text for 24.
    reply_window_hours: Mapped[int | None] = whole(
        "Hours to reply in", minimum=1, uses=_ALL
    )
    active: Mapped[bool] = flag("In use", True, uses=_ALL)


class ReadyAnswer(Base, TimestampMixin):
    """A text staff pick in a reply instead of typing it."""

    __tablename__ = "ready_answers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_ready_answers_tenant_id_id"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    active: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=True, server_default=sa.true()
    )


class LaterReply(Base, TimestampMixin):
    """A reply that waits for its time. It becomes a message only then, so
    nobody sees it early."""

    __tablename__ = "later_replies"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            [f"{SCHEMA}.conversations.tenant_id", f"{SCHEMA}.conversations.id"],
            name="fk_later_replies_conversation",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_later_replies_tenant_id_id"),
        Index("ix_later_replies_due", "tenant_id", "status", "send_at"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    body: Mapped[str] = mapped_column(Text, nullable=False)
    conversation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    send_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    author_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="waiting", server_default="waiting"
    )
    problem: Mapped[str] = mapped_column(String(120), nullable=False, default="")


class MessageAttachment(Base, TimestampMixin):
    """A file a received message named: waiting to be fetched, kept or refused.
    The bytes live in Files, on the message."""

    __tablename__ = "message_attachments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "message_id"],
            [f"{SCHEMA}.messages.tenant_id", f"{SCHEMA}.messages.id"],
            name="fk_message_attachments_message",
            ondelete="CASCADE",
        ),
        UniqueConstraint(
            "tenant_id",
            "message_id",
            "position",
            name="uq_message_attachments_position",
        ),
        Index("ix_message_attachments_status", "tenant_id", "status"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    message_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    position: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    installation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    reference: Mapped[dict[str, object]] = mapped_column(_JSON, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="waiting")
    code: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    attempts: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)


class WebChat(Base, TimestampMixin):
    """What a website chat keeps beside its conversation. Its words are the
    conversation's messages. Keys and codes are kept only as digests."""

    __tablename__ = "web_chats"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "conversation_id"],
            [f"{SCHEMA}.conversations.tenant_id", f"{SCHEMA}.conversations.id"],
            name="fk_web_chats_conversation",
            ondelete="CASCADE",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_web_chats_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "conversation_id", name="uq_web_chats_conversation"
        ),
        UniqueConstraint("tenant_id", "key_digest", name="uq_web_chats_key"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    key_digest: Mapped[str] = mapped_column(String(64), nullable=False)
    key_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: When the visitor's browser last asked: unseen answers go by mail after it.
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: Typed by the visitor: shown to staff as said, and links nothing.
    said_name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    said_address: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    page: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    #: Proven by a code sent there.
    confirmed_address: Mapped[str] = mapped_column(
        String(320), nullable=False, default=""
    )
    confirmed_form: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    code_digest: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    code_address: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    code_form: Mapped[str] = mapped_column(String(8), nullable=False, default="")
    code_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    code_tries: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    blocked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    mailed_through: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    #: Wrong codes over the whole chat: at the limit no more are sent or taken.
    code_wrong: Mapped[int] = mapped_column(sa.Integer(), nullable=False, default=0)
    #: The team's name the visitor was first told, kept so that nothing done
    #: later (a link to a customer) changes what they see.
    team_shown: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    #: The visitor's words with their rating; the figures are a `ChatRating`.
    rating_comment: Mapped[str] = mapped_column(
        String(1000), nullable=False, default=""
    )


class ChatRating(Record):
    """The figures of a visitor's rating, given once. They outlive the chat:
    stars, week, team and who had answered. What the visitor wrote stays with
    the chat and goes with it, and the link to it is emptied then."""

    __tablename__ = "chat_ratings"
    __kind__ = kind(
        "chat_rating",
        "Chat rating",
        read="inbox.read",
        change="inbox.administer",
        ends=kept("A rating is given once and stays in the figures."),
        lifecycle=none("a visitor gives it once"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="team_name",
        plural="Chat ratings",
        no_import="a visitor gives it",
    )
    __table_args__ = (
        sa.CheckConstraint("score <= 5", name="ck_chat_ratings_score_max"),
        UniqueConstraint(
            "tenant_id", "conversation_id", name="uq_chat_ratings_conversation"
        ),
        {"schema": SCHEMA},
    )

    score: Mapped[int] = whole("Score", minimum=1, uses=Use.LIST | Use.FILE)
    week: Mapped[date] = day(
        "Week of", uses=Use.LIST | Use.FILE | Use.FILTER | Use.SORT
    )
    conversation_id: Mapped[UUID | None] = reference(
        "Conversation",
        why="the rating stays when its chat is removed; emptied then",
        uses=Use.FILE,
    )
    #: Who answered last, as a party; empty where nobody had.
    person_id: Mapped[UUID | None] = reference(
        "Person id", why="who had answered, kept as history", uses=Use.FILE
    )
    person_name: Mapped[str] = text_field(
        "Person", 200, uses=Use.LIST | Use.FILE | Use.FILTER
    )
    team_name: Mapped[str] = text_field(
        "Team", 160, uses=Use.LIST | Use.FILE | Use.FILTER
    )


class WebChatName(Base, TimestampMixin):
    """The name one member of staff chose to be shown to website visitors."""

    __tablename__ = "web_chat_names"
    __table_args__ = (
        UniqueConstraint("tenant_id", "party_id", name="uq_web_chat_names_party"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    display_name: Mapped[str] = mapped_column(String(60), nullable=False)


class SavedSteps(Base, TimestampMixin):
    """Steps a person does together: an answer, labels, priority, a team,
    closing. What is empty is left as it is."""

    __tablename__ = "saved_steps"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_saved_steps_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "answer_id"],
            [f"{SCHEMA}.ready_answers.tenant_id", f"{SCHEMA}.ready_answers.id"],
            name="fk_saved_steps_answer",
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    answer_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    labels: Mapped[str | None] = mapped_column(String(500), nullable=True)
    priority: Mapped[str | None] = mapped_column(String(16), nullable=True)
    team: Mapped[str | None] = mapped_column(String(160), nullable=True)
    closing: Mapped[str | None] = mapped_column(String(16), nullable=True)
    active: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=True, server_default=sa.true()
    )


class ConversationMove(Base):
    """One change of a conversation's status, written when it happens and never
    changed: what the measures are made from. ``person_id`` empty: nobody did
    it, the customer's message, a timer or a rule did (``cause``)."""

    __tablename__ = "conversation_moves"
    __table_args__ = (
        Index("ix_conversation_moves_when", "tenant_id", "moved_at"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    channel: Mapped[str] = mapped_column(String(40), nullable=False)
    from_status: Mapped[str] = mapped_column(String(16), nullable=False)
    to_status: Mapped[str] = mapped_column(String(16), nullable=False)
    moved_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )
    person_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    cause: Mapped[str] = mapped_column(String(16), nullable=False)
    #: As the conversation stood when it ended: one for each ending.
    outcome: Mapped[str | None] = mapped_column(String(120), nullable=True)


class ConversationFact(Base):
    """One measured moment, written when it happens and never changed. The
    person is who did it then (empty: nobody, or a rule) and the team whose work
    it was then. ``hours``: working hours it was with us; ``waiting_hours``:
    with the customer."""

    __tablename__ = "conversation_facts"
    __table_args__ = (
        Index("ix_conversation_facts_when", "tenant_id", "fact", "at"),
        Index("ix_conversation_facts_of", "tenant_id", "conversation_id"),
        {"schema": SCHEMA},
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    fact: Mapped[str] = mapped_column(String(16), nullable=False)
    at: Mapped[datetime] = mapped_column(sa.DateTime(timezone=True), nullable=False)
    person_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    team_id: Mapped[UUID | None] = mapped_column(Uuid(), nullable=True)
    hours: Mapped[Decimal | None] = mapped_column(sa.Numeric(12, 2), nullable=True)
    waiting_hours: Mapped[Decimal | None] = mapped_column(
        sa.Numeric(12, 2), nullable=True
    )
    score: Mapped[int | None] = mapped_column(sa.Integer(), nullable=True)


TENANT_MODELS = (
    ConversationFact,
    SavedSteps,
    ConversationMove,
    ChatRating,
    WebChat,
    WebChatName,
    ReadyAnswer,
    LaterReply,
    MessageAttachment,
    Conversation,
    Message,
    ConversationReadState,
    MessageTransportRef,
    Channel,
)
TENANT_TABLES = tuple(model.__tablename__ for model in TENANT_MODELS)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        ConversationFact,
        "conversation_id",
        reference(
            "Conversation",
            why="The conversation measured.",
        ),
    ),
    (
        ConversationFact,
        "person_id",
        reference(
            "Done by",
            why=(
                "Whom the fact counts for: who answered or solved it, who had it "
                "when it was handed on, for a conversation also who was rated; "
                "empty for nobody or a rule. A person's own measures count these."
            ),
        ),
    ),
    (
        ConversationFact,
        "team_id",
        reference(
            "Team",
            why="The team whose work it was then; figures are counted by it.",
        ),
    ),
    (
        ConversationMove,
        "conversation_id",
        reference(
            "Conversation",
            why="The conversation whose status changed.",
        ),
    ),
    (
        ConversationMove,
        "person_id",
        reference(
            "Done by",
            why="Who changed the status; empty where nobody did.",
        ),
    ),
    (
        ConversationReadState,
        "actor_id",
        reference(
            "Reader",
            why="Whose read mark it is; it decides what shows as unread for them.",
        ),
    ),
    (
        Conversation,
        "bin_entry_id",
        reference(
            "Recycle bin entry",
            why="The delete in the recycle bin this conversation waits under.",
        ),
    ),
    (
        MessageAttachment,
        "installation_id",
        reference(
            "Connection",
            why="The connection the message naming the file came by.",
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "SCHEMA",
    "Channel",
    "ChatRating",
    "TENANT_MODELS",
    "TENANT_TABLES",
    "Conversation",
    "ConversationFact",
    "ConversationMove",
    "ConversationReadState",
    "LaterReply",
    "Message",
    "MessageAttachment",
    "ReadyAnswer",
    "SavedSteps",
    "MessageTransportRef",
    "WebChat",
    "WebChatName",
]


# who these name when two are put together or one is retired (party_held)
says(WebChatName.party_id, ignored("the name a chat was held under"))
says(ChatRating.person_id, ignored("who was rated then"))


# what a merge and a retiring do with each column that may name a person
says(ConversationFact.person_id, ignored("history, kept in the name it was made in"))
says(ConversationMove.person_id, ignored("history, kept in the name it was made in"))
says(
    Conversation.customer_id, ignored("a customer account, which a merge never changes")
)
says(Conversation.subject, ignored("words, not a person"))
says(Message.subject, ignored("words, not a person"))
