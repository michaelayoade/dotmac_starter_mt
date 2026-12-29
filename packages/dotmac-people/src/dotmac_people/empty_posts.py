"""A post set to "notify HR, then go on" that stands empty: when a request passes
it on the way to a leader, HR hears of it, once for each post and day however
many requests pass (D-1638)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from dotmac_kernel import role_rights
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from sqlalchemy.orm import Session

from dotmac_people.queries import posts_passed
from dotmac_people.work import day_of

#: Who holds it hears of an empty post: the right of whoever keeps the staff.
_HR: Final = "people.employee.change"

PASSED: Final = NoticeDeclaration(
    code="people.empty_post_passed",
    label="A request passed an empty post",
    variables=("post",),
    audiences=("hr",),
    outside=(),
    sample={"post": "Team lead, field"},
)
TEXTS: Final = tuple(
    MessageText(
        PASSED.code,
        "Nobody holds the post {post}",
        "A request went past the post {post}, which nobody holds, to the next "
        "leader up.",
        channel,
    )
    for channel in PASSED.channels
)


def tell_hr(db: Session, tenant_id: UUID, employee_id: UUID, upto: UUID | None) -> None:
    """For a request of this employee that was put to ``upto`` (a person; None:
    nobody was found, the whole line was passed)."""
    day = day_of(db, tenant_id)
    passed = posts_passed(db, tenant_id, employee_id, day, upto)
    if not passed:
        return
    held = role_rights.current_staff(db, tenant_id, code=_HR)
    hr = [row[0] for row in db.execute(held)]
    if not hr:
        return
    for post_id, name in passed:
        raise_notice(
            db,
            tenant_id,
            PASSED.code,
            key=f"{PASSED.code}:{post_id}:{day.isoformat()}",
            values={"post": name},
            audiences={"hr": hr},
            now=datetime.now(UTC),
        )


__all__ = ["PASSED", "TEXTS", "tell_hr"]
