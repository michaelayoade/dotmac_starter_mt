"""A letter goes out by the messages road.

The letter itself is an issued document (the register keeps its bytes); this
sends those bytes with a short message. An app that sends letters composes
``module_with_letters`` with the templates module and registers the
``issued_document`` attachment resolver.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from typing import Final, Protocol
from uuid import UUID

from dotmac_kernel.contributions import Contribution
from dotmac_kernel.delivery_providers import AttachmentRef
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_template_studio import NOTICE_POINT, NoticeType, raise_notice
from sqlalchemy.orm import Session

from dotmac_documents.manifest import module

#: A letter is handed over, however late: it is never too old.
LETTER: Final = NoticeType(
    code="documents.letter",
    label="Letter",
    variables=("number",),
    audiences=("recipient",),
    outside=("recipient",),
    channels=("email",),
    stale_after_hours=0,
    late_too=True,
    # a letter can be as private as a payslip
    proved_only=True,
    sample={"number": "LTR-1"},
)
LETTER_TEXT: Final = MessageText(
    LETTER.code, "Letter {number}", "Our letter {number} is attached."
)

module_with_letters = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, LETTER),
        Contribution(MESSAGE_TEXTS_POINT, LETTER_TEXT),
    ),
)


class Issued(Protocol):
    """What is needed of an issued document."""

    id: UUID
    number: str | None


def send_letter(
    db: Session,
    tenant_id: UUID,
    *,
    document: Issued,
    filename: str,
    recipients: Sequence[UUID] = (),
    addresses: Sequence[tuple[str, UUID, str]] = (),
    send_at: datetime | None = None,
) -> int:
    """Send an issued document. Sending the same one again adds nothing; the
    messages list is where a failed letter is sent again."""
    return raise_notice(
        db,
        tenant_id,
        LETTER,
        key=f"letter:{document.id}",
        values={"number": document.number or ""},
        audiences={"recipient": recipients},
        addresses=addresses,
        attachments=(
            AttachmentRef(
                "issued_document", str(document.id), filename, "application/pdf"
            ),
        ),
        send_at=send_at,
    )


__all__ = ["LETTER", "module_with_letters", "send_letter"]
