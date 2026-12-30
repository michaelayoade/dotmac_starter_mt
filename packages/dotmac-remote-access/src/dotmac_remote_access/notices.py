"""Who is told when a device has not confirmed that access is shut."""

from __future__ import annotations

from datetime import datetime
from typing import Final
from uuid import UUID

from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from sqlalchemy.orm import Session

NOT_CONFIRMED: Final = NoticeDeclaration(
    code="remote_access.not_confirmed_closed",
    label="Remote access not confirmed closed",
    variables=("device",),
    audiences=("giver",),
    outside=(),
    else_right="remote_access.end",
    sample={"device": "device-1"},
)


TEXT: Final = MessageText(
    NOT_CONFIRMED.code,
    "Remote access not confirmed closed: {device}",
    "Closing of the remote access you gave to {device} is not confirmed. Please "
    "check the device.",
)


def tell_giver(
    db: Session, tenant_id: UUID, *, key: str, device: str, giver: UUID, now: datetime
) -> bool:
    """Whether a message was made: without the notices module none is."""
    made = raise_notice(
        db,
        tenant_id,
        NOT_CONFIRMED.code,
        key=key,
        values={"device": device},
        audiences={"giver": [giver]},
        now=now,
    )
    return bool(made)
