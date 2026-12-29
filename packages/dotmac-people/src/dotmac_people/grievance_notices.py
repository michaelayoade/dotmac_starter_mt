"""What grievances tell people. None names a person, a matter or the case."""

from __future__ import annotations

from typing import Final

from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration


def _said(
    code: str, label: str, who: str, *, way_in: bool = False
) -> NoticeDeclaration:
    return NoticeDeclaration(
        code=f"people.{code}",
        label=label,
        # a message declares at least one value or the app will not start; the
        # day it was said tells nothing of the case, and no shipped text uses it
        variables=("day",),
        sample={"day": "2027-03-03"},
        audiences=(who,),
        outside=(),
        # news of one's own case also reaches somebody suspended
        way_in=way_in,
        # about a private record: the message list shows it by that record's
        # rule, and never says who was told
        about="people.grievance",
        hides_recipient=True,
    )


WAITING: Final = _said("case_waiting", "A case is waiting for a handler", "handler")
UPDATE: Final = _said(
    "case_update", "News of something you sent", "person", way_in=True
)
UNREAD: Final = _said(
    "case_without_reader", "A case nobody is reading", "administrator"
)
NOTICES: Final = (WAITING, UPDATE, UNREAD)

TEXTS: Final = (
    MessageText(
        WAITING.code,
        "Something is waiting for you",
        "Something is waiting for you. Please sign in to see it.",
    ),
    MessageText(
        UPDATE.code,
        "There is news for you",
        "There is news of something you sent. Please sign in to see it.",
    ),
    MessageText(
        UNREAD.code,
        "Something is waiting for you",
        "Something needs a person to look after it. Please sign in to see it.",
    ),
)
