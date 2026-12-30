"""What a visitor can do, one call at a time.

A visitor is the holder of one key, which opens one chat and nothing else: they
see their own words and the answers, never a note or any other record. No
answer here says whether an address is known to the organisation.
"""

from __future__ import annotations

import logging
import re
import secrets
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any, Final
from urllib.parse import urlsplit
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import sqlalchemy as sa
from dotmac_files import (
    OutsiderLimit,
    StorageNotInstalled,
    UnsafeFile,
    upload_provider,
)
from dotmac_files import receive as keep_file
from dotmac_kernel import rating_road, table_words
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.work_calendar import calendar_for
from sqlalchemy.orm import Session

from dotmac_inbox import (
    Direction,
    Message,
    Status,
)
from dotmac_inbox.models import ChatRating, Conversation, WebChat
from dotmac_inbox.screens.ports import ticket_port
from dotmac_inbox.screens.receive import receive
from dotmac_inbox.screens.record_files import CHAT_FILES, RECORD_TYPE
from dotmac_inbox.webchat import codes, limits, names, ports, ratings, settings
from dotmac_inbox.webchat.common import aware, digest, said_text

logger = logging.getLogger(__name__)

CHANNEL: Final = "webchat"
#: Our side of every chat; the conversation's account.
ACCOUNT: Final = "website"
#: The newest messages a visitor is handed.
SHOWN: Final = 200
#: How old "seen" and "key used" may be before a read writes them again, so that
#: a window asking every few seconds writes about once a minute.
_STALE: Final = timedelta(seconds=50)
_CLIENT_ID = re.compile(r"[A-Za-z0-9-]{1,64}")


def _text(db: Session, call: Any, value: object) -> str:
    text = str(value or "").replace("\x00", "").strip()
    if not text:
        raise ports.door().VisitorRefused(400, "empty")
    if len(text) > int(settings.chosen(db, call.tenant_id, settings.MAX_CHARACTERS)):
        raise ports.door().VisitorRefused(400, "too_long")
    return text


def held(
    db: Session, call: Any, *, lock: bool = True
) -> tuple[WebChat, Conversation] | None:
    """The chat this key opens, or nothing. A wrong key, an old one and a
    removed chat are the same nothing. ``lock``: both rows are held, as every
    call that changes something needs; a read takes none."""
    if not call.key:
        return None
    mine = sa.and_(
        WebChat.tenant_id == call.tenant_id,
        WebChat.key_digest == digest(call.key),
    )
    found = db.scalar(sa.select(WebChat.conversation_id).where(mine))
    if found is None:
        return None
    # The conversation first, as every other writer of it does.
    conversation = db.get(Conversation, found, with_for_update=lock or None)
    query = sa.select(WebChat).where(mine).execution_options(populate_existing=True)
    chat = db.scalar(query.with_for_update() if lock else query)
    if chat is None or conversation is None or conversation.deleted_at is not None:
        return None
    days = int(settings.chosen(db, call.tenant_id, settings.KEY_DAYS))
    if aware(chat.key_used_at) < call.now - timedelta(days=days):
        return None
    if closed(chat, conversation):
        # counted from the end of the chat, so that asking does not lengthen it
        ended = chat.blocked_at or conversation.resolved_at or chat.key_used_at
        left = int(settings.chosen(db, call.tenant_id, settings.CLOSED_KEY_DAYS))
        if aware(ended) < call.now - timedelta(days=left):
            return None
    if aware(chat.key_used_at) <= call.now - _STALE:
        chat.key_used_at = call.now
    return chat, conversation


def _held(db: Session, call: Any) -> tuple[WebChat, Conversation]:
    found = held(db, call)
    if found is None:
        raise ports.door().VisitorRefused(401, "no_chat")
    return found


def closed(chat: WebChat, conversation: Conversation) -> bool:
    return chat.blocked_at is not None or conversation.status == Status.RESOLVED.value


def _taking(db: Session, call: Any) -> tuple[WebChat, Conversation]:
    chat, conversation = _held(db, call)
    if closed(chat, conversation):
        raise ports.door().VisitorRefused(409, "closed")
    return chat, conversation


def hours(db: Session, tenant_id: UUID, now: datetime) -> tuple[bool, datetime | None]:
    """Whether somebody is there now, and if not, from when. A calendar that
    is gone or has no working day says nothing rather than something wrong."""
    code = str(settings.chosen(db, tenant_id, settings.CALENDAR))
    try:
        back = calendar_for(db, tenant_id, code).add_hours(now, 0)
    except ValueError:
        logger.warning("web chat: the calendar of the hours cannot be read")
        return False, None
    return (True, None) if back <= now else (False, back)


def _messages(db: Session, conversation: Conversation) -> list[dict[str, Any]]:
    rows = db.scalars(
        sa.select(Message)
        .where(
            Message.tenant_id == conversation.tenant_id,
            Message.conversation_id == conversation.id,
            Message.direction.in_((Direction.INBOUND.value, Direction.OUTBOUND.value)),
        )
        .order_by(Message.occurred_at.desc(), Message.id.desc())
        .limit(SHOWN)
    ).all()[::-1]
    who = names.shown(
        db,
        conversation.tenant_id,
        conversation.id,
        [m.author_id for m in rows if m.direction == Direction.OUTBOUND.value],
    )
    return [
        {
            "id": str(m.id),
            "from": "you" if m.direction == Direction.INBOUND.value else "team",
            "name": who.get(m.author_id, "")
            if m.direction == Direction.OUTBOUND.value
            else "",
            "text": m.body or "",
            "at": aware(m.occurred_at).isoformat(),
        }
        for m in rows
    ]


def _rated(db: Session, conversation: Conversation) -> bool:
    return (
        db.scalar(
            sa.select(ChatRating.id).where(
                ChatRating.tenant_id == conversation.tenant_id,
                ChatRating.conversation_id == conversation.id,
            )
        )
        is not None
    )


def _ticketed(db: Session, conversation: Conversation) -> bool:
    """A conversation that became a ticket is asked by the ticket."""
    tickets = ticket_port()
    return tickets is not None and tickets.linked(
        db, conversation.tenant_id, conversation.id
    )


def _view(
    db: Session,
    call: Any,
    found: tuple[WebChat, Conversation] | None,
) -> dict[str, Any]:
    open_now, back = hours(db, call.tenant_id, call.now)

    def said(spec: Any) -> Any:
        return settings.chosen(db, call.tenant_id, spec)

    data: dict[str, Any] = {
        "title": said(settings.TITLE),
        "away_text": said(settings.AWAY_TEXT),
        "open_now": open_now,
        "back_at": back.isoformat() if back else None,
        "files": bool(said(settings.FILES)),
        "can_confirm": ports.mailer() is not None,
        "max_characters": int(said(settings.MAX_CHARACTERS)),
        "chat": None,
    }
    if found is None:
        return data
    chat, conversation = found
    messages = _messages(db, conversation)
    seen = aware(chat.seen_at)
    # also at once where an answer is new, or it would be mailed as unseen
    if seen <= call.now - _STALE or any(
        m["from"] == "team" and datetime.fromisoformat(m["at"]) > seen for m in messages
    ):
        chat.seen_at = call.now
    done = closed(chat, conversation)
    data["chat"] = {
        "status": "closed" if done else "open",
        "confirmed": chat.confirmed_address or None,
        # the top of the scale while it may be rated, else no
        "rate": rating_road.scale(db, call.tenant_id)
        if done
        and chat.blocked_at is None
        and not _rated(db, conversation)
        and not _ticketed(db, conversation)
        else False,
        "messages": messages,
        # a place only, never a time
        "place": None
        if done or not said(settings.QUEUE_PLACE)
        else ports.queue_place(db, call.tenant_id, conversation.id),
    }
    db.flush()
    return data


def _state(db: Session, call: Any) -> dict[str, Any]:
    limits.take(db, call, limits.READS_FROM)
    found = held(db, call, lock=False)
    if found is not None:
        limits.take(db, call, limits.READS_IN_CHAT, found[0].id)
    return _view(db, call, found)


def _page(value: object, website: str) -> str:
    """Where the chat began, on the listed website it came from and nowhere
    else; without the query, which may carry anything."""
    parts = urlsplit(said_text(value, 2000))
    if not website or ports.door().origin_of(said_text(value, 2000)) != website:
        return ""
    return f"{parts.scheme}://{parts.hostname}{parts.path}"[:500]


def _write(
    db: Session,
    call: Any,
    contact: str,
    text: str,
    ref: str,
    subject: str | None = None,
) -> Conversation:
    return receive(
        db,
        tenant_id=call.tenant_id,
        channel=CHANNEL,
        account_scope=ACCOUNT,
        contact=contact,
        body=text,
        event_ref=ref,
        occurred_at=call.now,
        subject=subject,
    )


def _ref(chat_id: UUID, given: object) -> str:
    """The visitor's own id of a message, so a retry is saved once."""
    said = str(given or "")
    return f"wc:{chat_id}:{said if _CLIENT_ID.fullmatch(said) else uuid4()}"


def _start(db: Session, call: Any) -> dict[str, Any]:
    said = ports.door().decoded(call.body)
    limits.take(db, call, limits.NEW_CHATS)
    text = _text(db, call, said.get("message"))
    limits.take(db, call, limits.NEW_IN_ALL)
    name = said_text(said.get("name"), 120)
    key = secrets.token_urlsafe(32)
    chat_id = uuid4()
    conversation = _write(
        db,
        call,
        f"chat-{chat_id.hex}",
        text,
        _ref(chat_id, said.get("id")),
        subject=f"{name} (said by visitor)" if name else "Website visitor",
    )
    chat = WebChat(
        id=chat_id,
        tenant_id=call.tenant_id,
        conversation_id=conversation.id,
        key_digest=digest(key),
        key_used_at=call.now,
        seen_at=call.now,
        said_name=name,
        said_address=said_text(said.get("address"), 320),
        page=_page(said.get("page"), call.origin),
    )
    db.add(chat)
    db.flush()
    return {**_view(db, call, (chat, conversation)), "key": key}


def _message(db: Session, call: Any) -> dict[str, Any]:
    said = ports.door().decoded(call.body)
    chat, conversation = _taking(db, call)
    ref = _ref(chat.id, said.get("id"))
    again = db.scalar(
        sa.select(Message.id).where(
            Message.tenant_id == call.tenant_id,
            Message.conversation_id == conversation.id,
            Message.supplied_message_ref == ref,
        )
    )
    if again is None:
        limits.take(db, call, limits.CHAT_MESSAGES, chat.id)
        limits.take(db, call, limits.ADDRESS_MESSAGES)
        text = _text(db, call, said.get("text"))
        _write(db, call, conversation.contact or "", text, ref)
    return _view(db, call, (chat, conversation))


def _code(db: Session, call: Any) -> dict[str, Any]:
    chat, conversation = _taking(db, call)
    address = ports.door().decoded(call.body).get("address")
    return codes.send(db, call, chat, conversation, address)


def _confirm(db: Session, call: Any) -> dict[str, Any]:
    chat, conversation = _taking(db, call)
    given = ports.door().decoded(call.body).get("code")
    key = codes.confirm(db, call, chat, conversation, given)
    return {"confirmed": True, "key": key} if key else {"confirmed": False}


def _rate(db: Session, call: Any) -> dict[str, Any]:
    said = ports.door().decoded(call.body)
    chat, conversation = _held(db, call)
    score = said.get("score")
    top = rating_road.scale(db, call.tenant_id)
    if not isinstance(score, int) or isinstance(score, bool) or not 1 <= score <= top:
        raise ports.door().VisitorRefused(400, "not_a_score")
    if chat.blocked_at is not None or conversation.status != Status.RESOLVED.value:
        raise ports.door().VisitorRefused(409, "not_yet")
    if not _rated(db, conversation) and not _ticketed(db, conversation):
        chat.rating_comment = said_text(said.get("comment"), 1000)
        ratings.give(db, call, conversation, score)
    return _view(db, call, (chat, conversation))


def _forget(db: Session, call: Any) -> dict[str, Any]:
    """The visitor ends their key, for a computer others use. The chat stays
    with staff."""
    chat, _conversation = _held(db, call)
    chat.key_digest = digest(secrets.token_urlsafe(32))
    db.flush()
    return {"forgotten": True}


def _file(db: Session, call: Any) -> dict[str, Any]:
    if not settings.chosen(db, call.tenant_id, settings.FILES):
        raise ports.door().VisitorRefused(404, "not_found")
    chat, conversation = _taking(db, call)
    limits.take(db, call, limits.CHAT_MESSAGES, chat.id)
    ref = _ref(chat.id, None)
    _write(db, call, conversation.contact or "", "[file]", ref)
    message_id = db.scalar(
        sa.select(Message.id).where(
            Message.tenant_id == call.tenant_id,
            Message.conversation_id == conversation.id,
            Message.supplied_message_ref == ref,
        )
    )
    assert message_id is not None
    scope = TenantScope(call.tenant_id)
    try:
        keep_file(
            db,
            provider=upload_provider(db, scope=scope),
            scope=scope,
            kind=CHAT_FILES,
            record_type=RECORD_TYPE,
            record_id=message_id,
            # no account sent it: one sender for each chat
            sender_id=uuid5(NAMESPACE_URL, f"web-chat:{chat.id}"),
            chunks=(call.body,),
            theirs=lambda _lock: None,  # the chat is held already
            now=call.now,
        )
    except OutsiderLimit:
        raise ports.door().VisitorRefused(429, "too_many") from None
    except UnsafeFile:
        raise ports.door().VisitorRefused(400, "not_accepted") from None
    except StorageNotInstalled:
        raise ports.door().VisitorRefused(503, "later") from None
    return _view(db, call, (chat, conversation))


_ACTIONS: Final[Mapping[tuple[str, str], Callable[[Session, Any], dict[str, Any]]]] = {
    ("GET", "state"): _state,
    ("POST", "start"): _start,
    ("POST", "message"): _message,
    ("POST", "code"): _code,
    ("POST", "confirm"): _confirm,
    ("POST", "rate"): _rate,
    ("POST", "file"): _file,
    ("POST", "forget"): _forget,
}


def serve(db: Session, call: Any) -> Any:
    found = _ACTIONS.get((call.method, call.action))
    if found is None:
        raise ports.door().VisitorRefused(404, "not_found")
    return ports.door().VisitorAnswer(data=found(db, call))


__all__ = ["ACCOUNT", "CHANNEL", "closed", "digest", "held", "serve"]


# Said here, not beside the model: a writer named there would count as the core
# reaching this variant's files (scripts/import_rule.py).
table_words.say(
    WebChat,
    read=("inbox.read",),
    written_by=(
        "dotmac_inbox.webchat.chats:_start",
        "dotmac_inbox.webchat.chats:held",
        "dotmac_inbox.webchat.chats:_view",
        "dotmac_inbox.webchat.chats:_rate",
        "dotmac_inbox.webchat.chats:_forget",
        "dotmac_inbox.webchat.answers:mail_unseen",
        "dotmac_inbox.webchat.codes:send",
        "dotmac_inbox.webchat.codes:confirm",
        "dotmac_inbox.webchat.names:_team",
        "dotmac_inbox.webchat.staff:block",
        "dotmac_inbox.webchat.staff:unblock",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    sees=(
        "nobody outside staff, except a visitor their own chat by the key "
        "their browser holds"
    ),
)
