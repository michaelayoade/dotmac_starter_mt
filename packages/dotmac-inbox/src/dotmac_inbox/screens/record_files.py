"""Files a customer sends with a reply: stored by the one road for files from
outsiders, hung on the message, downloaded by staff who may read the inbox."""

from __future__ import annotations

from collections.abc import Callable
from uuid import UUID

import sqlalchemy as sa
from dotmac_files import RecordFiles, outsider_use
from dotmac_kernel.cache import TenantScope
from sqlalchemy.orm import Session

from dotmac_inbox import Message

RECORD_TYPE = "inbox.message"
#: Where files added on the conversation's page hang, until a message takes one.
PAGE_RECORD = "inbox.conversation"
REPLY_FILES = outsider_use("inbox.reply", "Files in a customer's reply")
#: What came in with a message from a connected channel.
RECEIVED_FILES = outsider_use("inbox.received", "Files sent with messages")
#: What a website visitor sends in a chat, where that is switched on.
CHAT_FILES = outsider_use(
    "inbox.web_chat", "Files from website visitors", per_record=1, per_hour=10
)


def _may_see(
    db: Session,
    *,
    scope: TenantScope,
    person_id: UUID,
    holds: Callable[[str], bool],
    record_id: UUID,
) -> bool:
    found = db.scalar(
        sa.select(Message.id).where(
            Message.tenant_id == scope.tenant_id, Message.id == record_id
        )
    )
    return found is not None and holds("inbox.read")


RECORD_FILES = RecordFiles(RECORD_TYPE, _may_see)

__all__ = [
    "CHAT_FILES",
    "PAGE_RECORD",
    "RECEIVED_FILES",
    "RECORD_FILES",
    "RECORD_TYPE",
    "REPLY_FILES",
]
