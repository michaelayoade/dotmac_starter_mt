"""What performance tells people. Sent by the messages road where an
application has one; who else is told is for an administrator."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_people import staff_seen
from sqlalchemy import select
from sqlalchemy.orm import Session


def _said(
    code: str, label: str, variables: tuple[str, ...], who: str
) -> NoticeDeclaration:
    return NoticeDeclaration(
        code=f"performance.{code}",
        label=label,
        variables=variables,
        audiences=(who,),
        outside=(),
    )


OPENED: Final = _said(
    "appraisal_opened", "Appraisal opened", ("round", "due"), "employee"
)
SELF_DUE: Final = _said(
    "self_due", "Self-assessment due soon", ("round", "due"), "employee"
)
MANAGER_DUE: Final = replace(
    _said(
        "manager_due",
        "Appraisal review due soon",
        ("round", "name", "due"),
        "reviewer",
    ),
    else_right="performance.appraisal.change",
)
RELEASED: Final = _said("released", "Appraisal ready to read", ("round",), "employee")
#: Who was asked stays out of the messages list: beside the record it says who
#: wrote without a name.
FEEDBACK: Final = replace(
    _said("feedback_asked", "Feedback asked for", ("name",), "colleague"),
    hides_recipient=True,
)
REPORT_SENT: Final = _said(
    "report_submitted", "Meeting report submitted", ("number",), "head"
)


def _appeal(
    code: str, label: str, who: str, *, way_in: bool = False
) -> NoticeDeclaration:
    # about a private record: the message list shows it by that record's rule
    return replace(
        _said(code, label, ("day",), who),
        sample={"day": "2027-03-03"},
        about="performance.appraisal_appeal",
        hides_recipient=True,
        # news of one's own case also reaches somebody suspended
        way_in=way_in,
    )


APPEAL_WAITING: Final = _appeal(
    "case_waiting", "A case is waiting for a handler", "handler"
)
APPEAL_UPDATE: Final = _appeal(
    "case_update", "News of something you sent", "person", way_in=True
)
APPEAL_UNREAD: Final = _appeal(
    "case_without_reader", "A case nobody is reading", "administrator"
)
NOTICES: Final = (
    OPENED,
    SELF_DUE,
    MANAGER_DUE,
    RELEASED,
    FEEDBACK,
    REPORT_SENT,
    APPEAL_WAITING,
    APPEAL_UPDATE,
    APPEAL_UNREAD,
)

TEXTS: Final = (
    MessageText(
        APPEAL_WAITING.code,
        "Something is waiting for you",
        "Something is waiting for you. Please sign in to see it.",
    ),
    MessageText(
        APPEAL_UPDATE.code,
        "There is news for you",
        "There is news of something you sent. Please sign in to see it.",
    ),
    MessageText(
        APPEAL_UNREAD.code,
        "Something is waiting for you",
        "Something needs a person to look after it. Please sign in to see it.",
    ),
    MessageText(
        OPENED.code,
        "Your appraisal is open",
        "Your appraisal for {round} is open. Please send your self-assessment "
        "by {due}.",
    ),
    MessageText(
        SELF_DUE.code,
        "Your self-assessment is due",
        "Please send your self-assessment for {round} by {due}.",
    ),
    MessageText(
        MANAGER_DUE.code,
        "An appraisal review is due",
        "Please review the appraisal of {name} for {round} by {due}.",
    ),
    MessageText(
        RELEASED.code,
        "Your appraisal review is ready",
        "Your leader's review for {round} is ready to read.",
    ),
    MessageText(
        FEEDBACK.code,
        "Feedback is asked of you",
        "You are asked for feedback about {name}.",
    ),
    MessageText(
        REPORT_SENT.code,
        "A weekly meeting report was submitted",
        "The meeting report {number} was submitted.",
    ),
)


def tell(
    db: Session,
    tenant_id: UUID,
    notice: NoticeDeclaration,
    employee_id: UUID | None,
    key: str,
    **values: Any,
) -> None:
    """To one employee, once for each key; nobody where there is no such one."""
    if employee_id is None:
        return
    seen = staff_seen(tenant_id).subquery()
    party = db.scalar(select(seen.c.person_id).where(seen.c.id == employee_id))
    if party is None:
        return
    raise_notice(
        db,
        tenant_id,
        notice.code,
        key=f"{notice.code}:{key}",
        values={name: str(value) for name, value in values.items()},
        audiences={notice.audiences[0]: [party]},
        now=datetime.now(UTC),
    )


__all__ = [
    "FEEDBACK",
    "MANAGER_DUE",
    "NOTICES",
    "OPENED",
    "RELEASED",
    "REPORT_SENT",
    "SELF_DUE",
    "TEXTS",
    "tell",
]
