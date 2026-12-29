"""A visitor proves an address is theirs with a code sent there.

The whole of it is here, so that one shared way of sending a code to a checked
address can take its place. The answers never say whether the address is known
to the organisation.
"""

from __future__ import annotations

import hmac
import re
import secrets
from datetime import timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.app_keys import given_before_restore
from sqlalchemy.orm import Session

from dotmac_inbox.models import Conversation, WebChat
from dotmac_inbox.restored import LONGEST_CODE
from dotmac_inbox.screens import commands
from dotmac_inbox.screens import ports as screen_ports
from dotmac_inbox.screens.receive import known_customer
from dotmac_inbox.webchat import limits, ports, settings
from dotmac_inbox.webchat.common import aware, digest, said_text

_SECOND: Final = (
    "Somebody with this chat's key tried to confirm another address. It was "
    "refused; the confirmed address is unchanged."
)
_ENDED: Final = "Too many wrong codes. This chat sends and takes no more codes."

#: The message the code goes out in.
MESSAGE: Final = "inbox.web_chat_code"
_EMAIL = re.compile(r"[^@\s,;<>\"]+@[^@\s,;<>\"]+\.[^@\s,;<>\"]+")
_PHONE = re.compile(r"\+?[0-9]{7,15}")


def address_of(db: Session, tenant_id: UUID, given: object) -> tuple[str, str]:
    """The address a code may be sent to, and its form."""
    said = said_text(given, 320)
    if len(said) <= 254 and _EMAIL.fullmatch(said):
        return said.lower(), "email"
    number = re.sub(r"[\s().-]", "", said)
    if _PHONE.fullmatch(number) and settings.chosen(
        db, tenant_id, settings.PHONE_CODES
    ):
        return number, "sms"
    raise ports.door().VisitorRefused(400, "not_an_address")


def _tell(
    db: Session,
    call: Any,
    conversation: Conversation,
    what: str,
    words: str,
) -> None:
    commands.system_note(
        db,
        call.tenant_id,
        conversation,
        words,
        ref=f"wc-note:{conversation.id}:{what}",
        at=call.now,
    )


def _takes_none(
    db: Session, call: Any, chat: WebChat, conversation: Conversation
) -> bool:
    """A chat confirms one address once, and stops after too many wrong codes."""
    if chat.confirmed_address:
        _tell(db, call, conversation, "second", _SECOND)
        return True
    total = int(settings.chosen(db, call.tenant_id, settings.CODE_WRONG_TOTAL))
    return chat.code_wrong >= total


def send(
    db: Session,
    call: Any,
    chat: WebChat,
    conversation: Conversation,
    given: object,
) -> dict[str, Any]:
    queue = ports.mailer()
    if queue is None:
        raise ports.door().VisitorRefused(404, "not_found")
    # answered, not refused: a refusal would undo the note to staff
    if _takes_none(db, call, chat, conversation):
        return {"sent": False}
    address, form = address_of(db, call.tenant_id, given)
    limits.take(db, call, limits.CODES_FROM)
    limits.take(db, call, limits.CODES_IN_CHAT, chat.id)
    limits.take(db, call, limits.CODES_TO, digest(address))
    limits.take(db, call, limits.CODES_IN_ALL)
    code = f"{secrets.randbelow(1_000_000):06d}"
    minutes = int(settings.chosen(db, call.tenant_id, settings.CODE_MINUTES))
    until = call.now + timedelta(minutes=minutes)
    chat.code_digest = digest(str(chat.id), code)
    chat.code_address, chat.code_form = address, form
    chat.code_until, chat.code_tries = until, 0
    db.flush()
    sent = queue(
        db,
        call.tenant_id,
        MESSAGE,
        form,
        address,
        {"minutes": str(minutes)},
        f"web-chat-code:{chat.id}:{uuid4()}",
        code,
        until,
    )
    return {"sent": sent}


def confirm(
    db: Session,
    call: Any,
    chat: WebChat,
    conversation: Conversation,
    given: object,
) -> str | None:
    """The visitor's new key when the code is right: the old one, which lived in
    the browser while anybody could type there, opens nothing any more."""
    if _takes_none(db, call, chat, conversation):
        return None
    tries = int(settings.chosen(db, call.tenant_id, settings.CODE_TRIES))
    # The chat keeps no moment of a code's making; `seen_at` moves with every
    # read. The longest a code can work, not today's setting: somebody who lowers
    # it after a restore must not make an old code look young.
    if (
        not chat.code_digest
        or chat.code_until is None
        or aware(chat.code_until) <= call.now
        or chat.code_tries >= tries
        or given_before_restore(db, chat.code_until - LONGEST_CODE)
    ):
        return None
    # Counted and kept whatever comes of it: a wrong code is not undone.
    chat.code_tries += 1
    typed = digest(str(chat.id), said_text(given, 12))
    if not hmac.compare_digest(typed, chat.code_digest):
        chat.code_wrong += 1
        total = int(settings.chosen(db, call.tenant_id, settings.CODE_WRONG_TOTAL))
        if chat.code_wrong >= total:
            chat.code_digest, chat.code_until = "", None
            _tell(db, call, conversation, "wrong", _ENDED)
        db.flush()
        return None
    chat.confirmed_address, chat.confirmed_form = chat.code_address, chat.code_form
    chat.code_digest, chat.code_until = "", None
    # Now the address is theirs: the chat goes to whoever holds it. The visitor
    # is told nothing of that.
    if conversation.customer_id is None:
        conversation.customer_id = known_customer(
            db, call.tenant_id, chat.confirmed_form, chat.confirmed_address
        )
        screen_ports.tickets_follow(
            db, call.tenant_id, conversation.id, conversation.customer_id
        )
    key = secrets.token_urlsafe(32)
    chat.key_digest = digest(key)
    db.flush()
    return key
