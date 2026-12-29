"""The integrator's verified incoming messages, saved as conversations.

The integrator records each provider event once, checks it and hands it here in
its own task. The payload is the provider-neutral message of
``messaging.receive.v1``. Text is kept as it came and escaped where it is drawn.
Attachments are noted here and fetched afterwards by the inbox's own job.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import table_words
from sqlalchemy.orm import Session

from dotmac_inbox import Message
from dotmac_inbox.models import MessageAttachment
from dotmac_inbox.screens.channels import known
from dotmac_inbox.screens.receive import receive

#: What a connector calls a channel, to ours. Public comments are not
#: conversations and stay set aside.
_NAMES = {"facebook_messenger": "messenger", "instagram_dm": "instagram"}
#: The most files of one message that are fetched.
MAX_FILES = 10


def _text(value: object, limit: int) -> str:
    return str(value or "").replace("\x00", "")[:limit]


class NotTaken(ValueError):
    """A message the inbox can't hold. Raised, so it is set aside and shown."""


def apply(db: Session, record: Any) -> None:
    """One event. An event that carries no message (a delivery report, say) is
    not ours and saves nothing; a message that can't be taken is never dropped."""
    payload = record.payload
    message = payload.get("message")
    if not isinstance(message, dict):
        if str(getattr(record, "event_type", "")).endswith(".malformed.v1"):
            raise NotTaken("the connector could not read this message")
        return
    said = _text(payload.get("channel"), 40).lower()
    channel = _NAMES.get(said, said)
    if not known(channel):
        raise NotTaken("no conversation channel takes this kind of message")
    contact = _text(message.get("contact_address"), 320).strip()
    account = _text(payload.get("provider_account_scope"), 160)
    if not contact or not account:
        raise NotTaken("the message names no sender or no receiving account")
    lines = [_text(message.get("body"), 20000)]
    lines += ["[attachment]" for _ in message.get("attachments") or ()]
    seen = _text(payload.get("observed_at"), 40)
    try:
        occurred = datetime.fromisoformat(seen.replace("Z", "+00:00"))
    except ValueError:
        occurred = datetime.now(UTC)
    if occurred.tzinfo is None:
        occurred = occurred.replace(tzinfo=UTC)
    held = receive(
        db,
        tenant_id=record.tenant_id,
        channel=channel,
        account_scope=account,
        contact=contact,
        body="\n".join(line for line in lines if line),
        event_ref=_text(record.provider_event_id, 255),
        occurred_at=occurred,
        subject=_text(message.get("subject"), 255) or None,
        # only the provider's advert id; a connector that reads none says none
        advert_ref=_text(message.get("advert_ref"), 240),
        connection_id=getattr(record, "installation_id", None),
    )
    _note_files(db, record, held.id, account, message)


def _note_files(
    db: Session,
    record: Any,
    conversation_id: UUID,
    account: str,
    message: dict[str, Any],
) -> None:
    attachments = message.get("attachments") or ()
    if not attachments:
        return
    message_id = db.scalar(
        sa.select(Message.id).where(
            Message.tenant_id == record.tenant_id,
            Message.conversation_id == conversation_id,
            Message.supplied_message_ref == _text(record.provider_event_id, 255),
        )
    )
    if message_id is None or db.scalar(
        sa.select(MessageAttachment.id).where(
            MessageAttachment.tenant_id == record.tenant_id,
            MessageAttachment.message_id == message_id,
        )
    ):
        return
    for position, item in enumerate(attachments[:MAX_FILES]):
        db.add(
            MessageAttachment(
                tenant_id=record.tenant_id,
                message_id=message_id,
                position=position,
                installation_id=record.installation_id,
                reference={
                    "provider_account_scope": account,
                    "provider_media_id": _text(item.get("provider_media_id"), 200),
                    "provider_message_id": _text(
                        message.get("external_message_id"), 200
                    ),
                    "attachment_position": position,
                },
            )
        )
    db.flush()


# Said here, not beside the model: a writer named there would count as the core
# reaching this variant's files (scripts/import_rule.py).
# The files section lists those not kept, with why.
table_words.say(
    MessageAttachment,
    read=("inbox.read",),
    written_by=(
        "inbox.due",
        "dotmac_inbox.screens.incoming:_note_files",
        "dotmac_kernel.recycle_bin:remove_record",
    ),
    sees=table_words.STAFF,
)
