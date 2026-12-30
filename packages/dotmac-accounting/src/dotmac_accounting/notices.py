"""The messages accounting declares. Off until switched on; then the roles named
for each on the notices page get it."""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel import role_rights
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_accounting.models import ReceivedTotal
from dotmac_accounting.posting_settings import MONTH_TELL

CLOSED: Final = "accounting.month_closed"
REOPENED: Final = "accounting.month_reopened"


REPEAT_WAITS: Final = "accounting.repeat_waits"
TOTAL_UNKNOWN: Final = "accounting.total_unknown"
#: The right "Book again" asks for.
BOOKS: Final = "accounting.journal.post"


def _declared(code: str, label: str) -> NoticeDeclaration:
    return NoticeDeclaration(
        code=code,
        label=label,
        variables=("month",),
        audiences=("staff",),
        outside=(),
        sample={"month": "January 2027"},
    )


NOTICES: Final = (
    _declared(CLOSED, "A month was closed"),
    _declared(REOPENED, "A month was opened again"),
    NoticeDeclaration(
        code=REPEAT_WAITS,
        label="A repeating entry waits",
        variables=("entry", "day", "why"),
        audiences=("staff",),
        outside=(),
        sample={
            "entry": "JNL-1",
            "day": "2027-07-19",
            "why": "July 2027 is closed: whoever closes the months opens it.",
        },
    ),
    NoticeDeclaration(
        code=TOTAL_UNKNOWN,
        label="A daily total needs a newer version of this application",
        variables=("sender", "number", "currency", "day", "what"),
        audiences=("staff",),
        outside=(),
        channels=("screen", "email"),
        sample={
            "sender": "sub",
            "number": "12",
            "currency": "NGN",
            "day": "2027-07-19",
            "what": "the role deposit",
        },
    ),
)


TEXTS: Final = (
    MessageText(CLOSED, "{month} is closed", "The month {month} was closed."),
    MessageText(
        REOPENED, "{month} is open again", "The month {month} was opened again."
    ),
    MessageText(
        REPEAT_WAITS,
        "A repeating entry waits",
        "{entry} of {day} is not made. {why}",
    ),
    *(
        MessageText(
            TOTAL_UNKNOWN,
            "A daily total of {sender} is not booked",
            "The {currency} daily total number {number} of {day} from {sender} says "
            "{what}, which this application does not know. Nothing of it is booked. "
            "The administrator updates this application first; then an accountant "
            "presses 'Book again' on it.",
            channel,
        )
        for channel in ("screen", "email")
    ),
)


def tell(db: Any, period: Any, code: str, now: datetime) -> None:
    """Once per closing and per opening again; to the roles the message names."""
    if not resolve(db, MONTH_TELL, tenant_id=period.tenant_id):
        return
    raise_notice(
        db,
        period.tenant_id,
        code,
        key=f"{code}:{period.id}:{now.isoformat()}",
        values={"month": period.name},
        audiences={"staff": []},
        now=now,
    )


def tell_waiting(db: Any, held: Any, day: date, why: str, now: datetime) -> None:
    """Once for each waiting day, to the roles the message names."""
    raise_notice(
        db,
        held.tenant_id,
        REPEAT_WAITS,
        key=f"{REPEAT_WAITS}:{held.id}:{day.isoformat()}",
        values={"entry": held.title, "day": day.isoformat(), "why": why},
        audiences={"staff": []},
        now=now,
    )


def tell_unknown(
    db: Session, tenant_id: UUID, received: ReceivedTotal, what: str, now: datetime
) -> None:
    """Once for each total, to who can update this application and to who books it."""
    people = role_rights.active_with(db, tenant_id, role_rights.GIVE_ROLES)
    people |= role_rights.active_with(db, tenant_id, BOOKS)
    raise_notice(
        db,
        tenant_id,
        TOTAL_UNKNOWN,
        key=f"{TOTAL_UNKNOWN}:{received.total_id or received.id}",
        values={
            "sender": received.application or "another application",
            "number": str(received.number),
            "currency": received.currency,
            "day": "" if received.day is None else received.day.isoformat(),
            "what": what,
        },
        audiences={"staff": sorted(people, key=str)},
        now=now,
    )


__all__ = [
    "CLOSED",
    "NOTICES",
    "REOPENED",
    "REPEAT_WAITS",
    "TOTAL_UNKNOWN",
    "tell",
    "tell_unknown",
    "tell_waiting",
]
