"""Telling holders what is due, through the notices.

One message per person per day, with the soonest duty and how many there are:
before the date on the days the setting names, then each working day while late,
and the holder's manager from so many days late. An application with notices
composes ``module_that_sends`` in place of the plain manifest.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.page_addresses import notice_page
from dotmac_kernel.settings_resolver import resolve
from dotmac_template_studio import NOTICE_POINT, NoticeType, raise_notice
from sqlalchemy.orm import Session

from dotmac_compliance_reporting import calendar, duty_file, holders, web
from dotmac_compliance_reporting.manifest import module


def _still_works(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Asked just before sending: ``compliance.duty:<person>:<day>``."""
    _, person, _ = key.split(":")
    if not holders.works(db, tenant_id, UUID(person)):
        return "this person no longer works here"
    return None


#: The reader's own duties; ``web`` has the page.
MINE: Final = notice_page(web.ROUTE_PAGE, query="mine=1")

DUTY_DUE: Final = NoticeType(
    code="compliance_reporting.duty_due",
    label="Duties are due",
    variables=("name", "due", "count", "link"),
    sample={
        "name": "VAT return",
        "due": "2026-01-21",
        "count": "2",
        "link": "/compliance?mine=1",
    },
    audiences=("recipient",),
    outside=(),
    still_valid=_still_works,
    must_check=True,
    needs_link=False,
)


DUTY_FILE: Final = NoticeType(
    code="compliance_reporting.duty_file",
    label="A duty's file",
    variables=("name", "said"),
    sample={"name": "VAT return", "said": "Sent to tax@example.test."},
    audiences=("recipient",),
    outside=(),
    channels=("screen", "email"),
)


def tell_of_file(
    db: Session, tenant_id: UUID, duty: Any, people: set[UUID], key: str, said: str
) -> None:
    """Whoever holds the duty, once for each thing to say."""
    raise_notice(
        db,
        tenant_id,
        DUTY_FILE,
        key=key,
        values={"name": duty.title, "said": said},
        audiences={"recipient": sorted(people)},
    )


duty_file.on_told(tell_of_file)


def recipients(
    db: Session, *, tenant_id: UUID, today: date
) -> dict[UUID, list[tuple[date, str]]]:
    """Per person, what to be told about today, soonest first."""
    before = calendar.numbers(
        str(resolve(db, calendar.TELL_BEFORE, tenant_id=tenant_id)), below=367
    )
    late_too = bool(resolve(db, calendar.TELL_LATE, tenant_id=tenant_id))
    manager_after = int(resolve(db, calendar.MANAGER_AFTER, tenant_id=tenant_id))
    working = calendar.work_days(db, tenant_id).is_working(today)
    found: dict[UUID, list[tuple[date, str]]] = {}
    for period, duty in calendar.open_periods(db, tenant_id=tenant_id, limit=1000):
        days = (period.due_on - today).days
        late = days < 0
        if not (days in before or (late and late_too and working)):
            continue
        people = holders.holders(db, tenant_id, duty)
        if late and -days >= manager_after:
            for person in tuple(people):
                manager = holders.working_manager(db, tenant_id, person)
                if manager is not None:
                    people.add(manager)
        for person in people:
            found.setdefault(person, []).append((period.due_on, duty.title))
    return found


def send_due(db: Session, *, tenant_id: UUID, today: date) -> int:
    sent = 0
    for person, items in recipients(db, tenant_id=tenant_id, today=today).items():
        due, title = min(items)
        sent += raise_notice(
            db,
            tenant_id,
            DUTY_DUE,
            key=f"compliance.duty:{person}:{today.isoformat()}",
            values={
                "name": title,
                "due": due.isoformat(),
                "count": str(len(items)),
                "link": MINE,
            },
            audiences={"recipient": [person]},
        )
    return sent


def run_send_due(session: Session, scope: TenantScope, run_context: Any) -> Any:
    sent = send_due(
        session,
        tenant_id=scope.tenant_id,
        today=company_day(session, scope.tenant_id, run_context.started_at),
    )
    return JobOutcome(detail=f"told {sent}", counters={"told": sent})


module_that_sends = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, DUTY_DUE),
        Contribution(NOTICE_POINT, DUTY_FILE),
        Contribution(
            MESSAGE_TEXTS_POINT,
            MessageText(
                DUTY_DUE.code,
                "Duties due: {name}",
                "Duties waiting: {count}. First: {name}, due {due}. {link}",
            ),
        ),
        *(
            Contribution(
                MESSAGE_TEXTS_POINT,
                MessageText(
                    DUTY_FILE.code, "{name}: its file", "{name}: {said}", channel
                ),
            )
            for channel in DUTY_FILE.channels
        ),
    ),
    jobs=(
        *module.jobs,
        JobSpec(
            code="duty_notices",
            handler="dotmac_compliance_reporting.sending:run_send_due",
            plane="tenant",
            interval_seconds=86400,
            description="Tell holders what is due.",
        ),
    ),
)

__all__ = ["DUTY_DUE", "DUTY_FILE", "module_that_sends", "recipients", "send_due"]
