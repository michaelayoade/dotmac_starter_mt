"""Open conversations, named to ``customers.still_stands``."""

from __future__ import annotations

from typing import Any, Final
from uuid import UUID

from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import (
    SettingSpec,
    SettingValueType,
    register_specs,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_inbox.lifecycle import Status
from dotmac_inbox.models import Conversation

LEVEL: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("inbox"),
    key="close_open_conversations",
    value_type=SettingValueType.string,
    default="warn",
    label="Open conversations when a customer is closed",
    description="nothing, warn, or block: not closed while any conversation is open.",
    allowed={"nothing", "warn", "block"},
)
MAIL_FILE_MB: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("inbox"),
    key="mail_file_megabytes",
    value_type=SettingValueType.integer,
    default=5,
    label="Largest file sent inside a mail (megabytes)",
    description="A larger one, or one on another channel, goes as a sign-in link.",
)
FILE_LINK_TEXT: Final[SettingSpec[str]] = SettingSpec(
    domain=SettingDomain("inbox"),
    key="file_link_text",
    value_type=SettingValueType.string,
    default="A file is waiting for you. Sign in to take it:",
    label="Words before the link to a file",
    description="Added to a reply whose file can't go with it.",
)
TICKET_LINKS_IN_CHANNEL: Final[SettingSpec[bool]] = SettingSpec(
    domain=SettingDomain("inbox"),
    key="ticket_links_in_channel",
    value_type=SettingValueType.boolean,
    default=False,
    label="Send a ticket's private links in the channel it came from",
    description="Where it may still be written to; else by e-mail.",
)
RATINGS_FEWEST: Final[SettingSpec[int]] = SettingSpec(
    domain=SettingDomain("inbox"),
    key="ratings_fewest",
    value_type=SettingValueType.integer,
    default=5,
    min_value=1,
    max_value=1000,
    label="Fewest ratings before an average is shown",
    description="Below this, only how many there are: too few to say something.",
)
register_specs(
    [LEVEL, MAIL_FILE_MB, FILE_LINK_TEXT, TICKET_LINKS_IN_CHANNEL, RATINGS_FEWEST]
)


class _Open:
    label = "Open conversations"
    right = "inbox.read"
    level = LEVEL

    def ever_in(self, db: Session, tenant_id: UUID, account_id: UUID) -> bool:
        found = select(Conversation.id).where(
            Conversation.tenant_id == tenant_id,
            Conversation.customer_id == account_id,
        )
        return db.scalar(found.limit(1)) is not None

    def open_in(
        self, db: Session, tenant_id: UUID, account_id: UUID
    ) -> list[tuple[str, str, str]]:
        rows: Any = db.scalars(
            select(Conversation)
            .where(
                Conversation.tenant_id == tenant_id,
                Conversation.customer_id == account_id,
                Conversation.status != Status.RESOLVED.value,
            )
            .order_by(Conversation.created_at, Conversation.id)
        )
        return [
            (row.subject or "Conversation", "conversation", str(row.id)) for row in rows
        ]


OPEN: Final = _Open()
