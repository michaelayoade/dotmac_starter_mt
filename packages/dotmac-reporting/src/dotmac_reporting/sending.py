"""A saved report on a schedule, told through the notices.

The message carries the report's name and where to read it, no figure: what a
person sees is worked out when they open it, as that person. Only people who can
open the report at the moment of sending are told. An application with notices
composes ``module_that_sends`` in place of the plain manifest.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import date, timedelta
from typing import Any, Final
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.datasets import STAFF
from dotmac_kernel.display import company_day
from dotmac_kernel.jobs import JobOutcome, JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT, MessageText
from dotmac_kernel.models import PartyRoleGrant, Role
from dotmac_kernel.page_addresses import notice_page
from dotmac_template_studio import NOTICE_POINT, NoticeType, raise_notice
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_reporting import access, figures, web
from dotmac_reporting.datasets import Viewer, find_dataset
from dotmac_reporting.errors import ReportingNotFound, ReportingRefused
from dotmac_reporting.manifest import module
from dotmac_reporting.models import SavedView, ViewSchedule


def next_day(cadence: str, day: int, after: date) -> date:
    """The first day after ``after`` the schedule falls on."""
    found = after + timedelta(days=1)
    if cadence == "weekly":
        found += timedelta(days=(day - found.weekday()) % 7)
    elif cadence == "monthly":
        if found.day > day:
            found = (found.replace(day=28) + timedelta(days=4)).replace(day=1)
        found = found.replace(day=day)
    return found


def _may_read(db: Session, scope: TenantScope, row: SavedView, person: UUID) -> bool:
    """Now: a working account, the report visible to it, the data its to see."""
    viewer = access.signed_in_viewer(db, scope, person, STAFF)
    if viewer is None or not viewer.holds(figures.READ):
        return False
    dataset = find_dataset(row.shape["dataset"], viewer)
    return (
        dataset is not None
        and viewer.holds(dataset.permission)
        and figures.visible_to(
            row, person, figures.roles_of(db, scope.tenant_id, person)
        )
    )


def _still_readable(db: Session, tenant_id: UUID, key: str) -> str | None:
    """Asked just before sending: ``reporting.view:<view>:<person>:<day>``."""
    _, view_id, person, _ = key.split(":")
    row = db.get(SavedView, UUID(view_id))
    if row is None or row.tenant_id != tenant_id:
        return "the report is gone"
    if not _may_read(db, TenantScope(tenant_id), row, UUID(person)):
        return "this person may no longer read it"
    return None


#: The report page, which ``web`` has; the query names the view.
REPORT: Final = notice_page("reporting.report")

VIEW_DUE: Final = NoticeType(
    code="reporting.view_due",
    label="A saved report is due",
    variables=("name", "link"),
    sample={"name": "Open items", "link": "/reports/report?ref=view:1"},
    audiences=("recipient",),
    outside=(),
    still_valid=_still_readable,
    must_check=True,
    needs_link=False,
)


VIEW_DUE_TEXT: Final = MessageText(
    VIEW_DUE.code,
    "A saved report is due: {name}",
    "Your saved report {name} is due: {link}",
)


def schedule_view(
    db: Session,
    *,
    scope: TenantScope,
    viewer: Viewer,
    view_id: UUID,
    cadence: str,
    day: int,
    people: Sequence[UUID],
    roles: Sequence[str],
    today: date,
) -> None:
    """Set, change or (no people and no roles) stop the schedule of one's own
    report. Telling others takes the right to share."""
    access.require_account(db, scope, viewer)
    view = db.get(SavedView, view_id)
    if (
        view is None
        or view.tenant_id != scope.tenant_id
        or view.owner_id != viewer.person_id
    ):
        raise ReportingNotFound("only your own report is scheduled")
    if (roles or set(people) - {viewer.person_id}) and not viewer.holds(figures.SHARE):
        raise ReportingRefused("you may not send a report to others")
    row = db.scalar(
        select(ViewSchedule).where(
            ViewSchedule.tenant_id == scope.tenant_id,
            ViewSchedule.view_id == view_id,
        )
    )
    if not people and not roles:
        if row is not None:
            row.active = False
            db.flush()
        return
    days = {"daily": range(1), "weekly": range(7), "monthly": range(1, 29)}
    if cadence not in days or day not in days[cadence]:
        raise ReportingRefused("daily, weekly on 0 to 6, or monthly on 1 to 28")
    if row is None:
        row = ViewSchedule(id=uuid4(), tenant_id=scope.tenant_id, view_id=view_id)
        db.add(row)
    row.cadence, row.day, row.active = cadence, day, True
    row.people = sorted(str(person) for person in set(people))
    row.roles = sorted(set(roles))
    row.next_on = next_day(cadence, day, today - timedelta(days=1))
    db.flush()


def _recipients(db: Session, tenant_id: UUID, row: ViewSchedule) -> set[UUID]:
    found = {UUID(person) for person in row.people}
    if row.roles:
        found |= set(
            db.scalars(
                select(PartyRoleGrant.party_id)
                .join(
                    Role,
                    (Role.id == PartyRoleGrant.role_id)
                    & (Role.tenant_id == PartyRoleGrant.tenant_id),
                )
                .where(Role.tenant_id == tenant_id, Role.slug.in_(row.roles))
            )
        )
    return found


def send_due(db: Session, *, tenant_id: UUID, today: date) -> int:
    scope = TenantScope(tenant_id)
    sent = 0
    due = db.scalars(
        select(ViewSchedule)
        .where(
            ViewSchedule.tenant_id == tenant_id,
            ViewSchedule.active.is_(True),
            ViewSchedule.next_on <= today,
        )
        .with_for_update()
    ).all()
    for row in due:
        view = db.get(SavedView, row.view_id)
        assert view is not None  # the schedule goes with the view
        for person in sorted(_recipients(db, tenant_id, row), key=str):
            if not _may_read(db, scope, view, person):
                continue
            sent += raise_notice(
                db,
                tenant_id,
                VIEW_DUE,
                key=f"reporting.view:{view.id}:{person}:{today.isoformat()}",
                values={
                    "name": view.name,
                    "link": replace(REPORT, query=f"ref=view:{view.id}"),
                },
                audiences={"recipient": [person]},
            )
        row.next_on = next_day(row.cadence, row.day, today)
    db.flush()
    return sent


def run_send_due(session: Session, scope: TenantScope, run_context: Any) -> Any:
    sent = send_due(
        session,
        tenant_id=scope.tenant_id,
        today=company_day(session, scope.tenant_id, run_context.started_at),
    )
    return JobOutcome(detail=f"told {sent}", counters={"told": sent})


web.use_sender(schedule_view)

module_that_sends = replace(
    module,
    dependencies=(*module.dependencies, "template_studio"),
    contributions=(
        *module.contributions,
        Contribution(NOTICE_POINT, VIEW_DUE),
        Contribution(MESSAGE_TEXTS_POINT, VIEW_DUE_TEXT),
    ),
    jobs=(
        *module.jobs,
        JobSpec(
            code="report_notices",
            handler="dotmac_reporting.sending:run_send_due",
            plane="tenant",
            interval_seconds=3600,
            description="Tell people a saved report is due.",
        ),
    ),
)

__all__ = [
    "VIEW_DUE",
    "module_that_sends",
    "next_day",
    "schedule_view",
    "send_due",
]
