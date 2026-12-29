"""What was sent for a duty: the file on the record, who looked at it, when it
went and how. A sent one never changes; a correction is a new one that names
the one it replaces.

The file is added on the record's page while it is being prepared, and on no
page after somebody has looked at it.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import AbstractContextManager
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.audit_record import CHANGED_ACTION, acting
from dotmac_kernel.datasets import Viewer
from dotmac_kernel.delivery_dispatch import register_send_check, settle_dispatch
from dotmac_kernel.delivery_models import DISPATCH_FAILED
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import KeptFiles
from dotmac_kernel.exceptions import BadRequestError, NotFoundError
from dotmac_kernel.list_action import ACTION_EVENT
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.person_now import person_now
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.records import Entry
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_compliance_reporting import calendar, regulator_figures
from dotmac_compliance_reporting.definitions import (
    DUTIES_READ,
    MANAGE,
    PERIODS_READ,
    SENT_READ,
)
from dotmac_compliance_reporting.models import (
    DutyPeriod,
    ReportingObligation,
    SentFile,
)

#: The record its files hang on: the resource's code, which is what the files
#: module is told, not the kind's name (``sent_file``).
RECORD_TYPE = "compliance_reporting.sent"
PREPARING, LOOKED, SENT = "preparing", "looked_at", "sent"
ON_ITS_WAY = "on_its_way"


def viewer_now(db: Session, tenant_id: UUID, person: UUID) -> Viewer:
    """The person with their rights as the platform has them now. A page's own
    context answers "no" for every right the page did not look up."""
    tenant = db.get(Tenant, tenant_id)
    party = person_now(db, tenant_id, person, STAFF)

    def holds(code: str) -> bool:
        return (
            tenant is not None
            and party is not None
            and authorize_party(db, tenant=tenant, party=party, code=code)
        )

    return Viewer(person, holds, STAFF)


def _name(db: Session, tenant_id: UUID, person_id: UUID) -> str:
    party = db.get(Party, person_id)
    if party is None or party.tenant_id != tenant_id:
        raise NotFoundError("That person is not of this organisation.")
    return str(party.display_name)[:200]


def start(db: Session, *, tenant_id: UUID, actor_id: UUID, period_id: UUID) -> UUID:
    """A new sending of a period. One at a time; after one was sent, the new
    one replaces it."""
    period = db.scalar(
        select(DutyPeriod)
        .where(DutyPeriod.tenant_id == tenant_id, DutyPeriod.id == period_id)
        .with_for_update()
    )
    if period is None:
        raise NotFoundError("There is no such period.")
    there = select(SentFile).where(
        SentFile.tenant_id == tenant_id, SentFile.period_id == period_id
    )
    if db.scalar(there.where(SentFile.status != SENT).limit(1)) is not None:
        raise BadRequestError("One is already being prepared for this period.")
    last = db.scalar(there.order_by(SentFile.number.desc()).limit(1))
    row = SentFile(
        tenant_id=tenant_id,
        period_id=period_id,
        number=1
        + (
            db.scalar(
                select(func.max(SentFile.number)).where(
                    SentFile.tenant_id == tenant_id, SentFile.period_id == period_id
                )
            )
            or 0
        ),
        replaces_id=None if last is None else last.id,
        status=PREPARING,
        made_by=actor_id,
        # what replaces a sent file asks what it asked: it is a correction of it
        data_rights="" if last is None else last.data_rights,
    )
    db.add(row)
    db.flush()
    return row.id


#: A file whose data nothing names: whoever reads all of this module.
_ALL_OF_IT = (DUTIES_READ, PERIODS_READ, SENT_READ, MANAGE)


def file_rights(db: Session, tenant_id: UUID, record_id: UUID) -> tuple[str, ...]:
    """What the files of a sending ask of who opens them, beside the record."""
    row = db.get(SentFile, record_id)
    if row is None or row.tenant_id != tenant_id or row.data_rights is None:
        return _ALL_OF_IT
    return tuple(row.data_rights.split())


def _files(ctx: ListContext, row: SentFile) -> str:
    """The record's files as this person may open them; empty where there is
    none or they may not."""
    road = record_files_road()
    if road is None or road.staff_named is None:
        return ""
    named = road.staff_named(ctx, RECORD_TYPE, row.id)
    return " ".join(sorted(str(file_id) for file_id, _, _ in named))


def files_changed(
    ctx: ListContext, record_id: UUID, file_id: UUID, added: bool
) -> None:
    """A file added or taken off moves the record's version, so that a press from
    a page drawn before it is refused. One added while a regulator's file is
    prepared may hold any of its figures: it asks their rights too, as the
    person adding holds them."""
    row = ctx.db.get(SentFile, record_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return
    row.updated_at = ctx.now
    # proof added on a sent one changes nothing
    if added and row.status == PREPARING:
        _ask_the_figures(ctx, row)


def _ask_the_figures(ctx: ListContext, row: SentFile) -> None:
    """Never fewer rights than it asked."""
    period = ctx.db.get(DutyPeriod, row.period_id)
    duty = (
        None
        if period is None
        else ctx.db.get(ReportingObligation, period.obligation_id)
    )
    if duty is None or duty.file_data != regulator_figures.DATA.code:
        return
    adding = viewer_now(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    figures = regulator_figures.rights_of(ctx.db, ctx.tenant_id, adding)
    # not written down asks all of the module, and still does
    had = _ALL_OF_IT if row.data_rights is None else row.data_rights.split()
    row.data_rights = " ".join(sorted({*had, *figures}))


def waiting_for_a_look(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """On the duty's page: its files that were not sent by themselves and still
    wait, each with why."""
    if not ctx.can(SENT_READ):
        return []
    rows = ctx.db.execute(
        select(SentFile, DutyPeriod)
        .join(DutyPeriod, DutyPeriod.id == SentFile.period_id)
        .where(
            SentFile.tenant_id == ctx.tenant_id,
            DutyPeriod.tenant_id == ctx.tenant_id,
            DutyPeriod.obligation_id == UUID(record_id),
            SentFile.held_why.is_not(None),
            SentFile.status.in_((PREPARING, LOOKED)),
        )
        .order_by(DutyPeriod.period_end)
        .limit(limit)
        .offset(offset)
    )
    return [
        Entry(
            id=str(row.id),
            when=row.created_at,
            who="",
            text=(
                f"{period.period_start} to {period.period_end}: not sent by "
                f"itself, {row.held_why}. Look at it and send it."
            ),
        )
        for row, period in rows
    ]


def look(ctx: ListContext, row: SentFile) -> None:
    """Somebody looked at the file before it goes. The sender may be the one."""
    files = _files(ctx, row)
    if not files:
        # both said as one: a file they may not open is not "not there" (D-999)
        raise BadRequestError("There is no file, or it holds data you may not open.")
    row.status = LOOKED
    row.looked_files = files
    row.looked_at = ctx.now
    row.looked_by = UUID(ctx.actor_id)
    row.looked_by_name = _name(ctx.db, ctx.tenant_id, row.looked_by)


def back(row: SentFile) -> None:
    """To change the file: it is looked at again afterwards."""
    row.status = PREPARING
    row.looked_at = row.looked_by = None
    row.looked_by_name = row.looked_files = None


def queue(
    db: Session,
    row: SentFile,
    *,
    dispatch_id: UUID,
    actor_id: UUID,
    how: str,
    by_duty: str,
) -> None:
    """The duty's own sending: a message holds it. It is sent only when the
    message has gone."""
    with _moving(db, "queue"):
        row.status = ON_ITS_WAY
        row.dispatch_id = dispatch_id
        row.by_duty = True
        row.sent_by, row.sent_by_name = actor_id, by_duty[:200]
        row.sent_how = how[:500]


def arrived(db: Session, row: SentFile, *, now: datetime) -> None:
    with _moving(db, "arrived"):
        row.status = SENT
        row.sent_on = company_day(db, row.tenant_id, now)
    _done(db, row.tenant_id, row, row.sent_by, now)


def not_arrived(db: Session, row: SentFile) -> None:
    """Back to waiting to be looked at; the period stays open. The row keeps the
    message's id, so that the old message is never sent afterwards."""
    with _moving(db, "not_arrived"):
        row.status = PREPARING
        row.by_duty = False
        row.sent_by = row.sent_by_name = row.sent_how = None


def said_it_went(ctx: ListContext, row: SentFile, *, sent_on: date | None) -> None:
    """Where the mail can't say: who manages duties asked the receiver."""
    if sent_on is None:
        raise BadRequestError("Say when it was sent.")
    if sent_on > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise BadRequestError("It was not sent after today.")
    name = _name(ctx.db, ctx.tenant_id, UUID(ctx.actor_id))
    row.status = SENT
    row.sent_on = sent_on
    row.sent_how = f"{row.sent_how}; {name} says it went"[:500]
    _done(ctx.db, ctx.tenant_id, row, UUID(ctx.actor_id), ctx.now)


def said_it_did_not_go(ctx: ListContext, row: SentFile) -> None:
    """Back to a person, and the old message is withdrawn."""
    if row.dispatch_id is not None:
        settle_dispatch(ctx.db, ctx.tenant_id, row.dispatch_id, DISPATCH_FAILED)
    row.status = PREPARING
    row.by_duty = False
    row.sent_by = row.sent_by_name = row.sent_how = None


def withdrawn(db: Session, tenant_id: UUID, dispatch_id: UUID) -> str | None:
    """Asked before every send, also of a message put back in the queue: a
    duty's file that no longer waits for its message doesn't go by it."""
    status = db.scalar(
        select(SentFile.status).where(
            SentFile.tenant_id == tenant_id, SentFile.dispatch_id == dispatch_id
        )
    )
    if status is None or status == ON_ITS_WAY:
        return None
    return "the duty's file no longer waits for this message"


register_send_check(withdrawn)


def _moving(db: Session, step: str) -> AbstractContextManager[None]:
    from dotmac_compliance_reporting.manifest import module

    return acting(db, module, SentFile, step, cause="duty")


def _replaced(
    ctx: ListContext, record_id: UUID, file_id: UUID, by_file_id: UUID, why: str
) -> None:
    raise BadRequestError("What was sent is not replaced: record a new sending.")


#: A sent record takes more files and gives none up.
KEPT_FILES: Final = KeptFiles((SENT,), _replaced, lambda _ctx, _record_id: {})


def proof_added(db: Session, tenant_id: UUID, row_id: UUID) -> bool:
    """Whether a file was added to this sending after it was recorded as sent,
    by whichever way it got there: the history says when each happened."""
    lines = db.execute(
        select(AuditEvent.action, AuditEvent.details, AuditEvent.occurred_at).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.entity_type == RECORD_TYPE,
            AuditEvent.entity_id == str(row_id),
            AuditEvent.action.in_((ACTION_EVENT, CHANGED_ACTION)),
        )
    ).all()
    sent_at = [at for action, said, at in lines if _says_sent(action, said)]
    return bool(sent_at) and any(
        said.get("action") == "file_added" and at > max(sent_at)
        for _action, said, at in lines
    )


def _says_sent(action: str, said: Mapping[str, Any]) -> bool:
    """A person's press, or the status reaching sent (the mail having gone)."""
    if action == ACTION_EVENT:
        return said.get("action") in ("send", "confirm_sent", "arrived")
    return any(
        one.get("field") == "status" and one.get("new") == SENT
        for one in said.get("changes", ())
    )


def _done(
    db: Session,
    tenant_id: UUID,
    row: SentFile,
    actor_id: UUID | None,
    now: datetime,
) -> None:
    period = db.get(DutyPeriod, row.period_id)
    duty = None if period is None else db.get(ReportingObligation, period.obligation_id)
    if duty is not None and duty.proof_needed:
        return  # still to be done: the filing's reference and proof
    if period is not None and period.status == "open" and row.sent_on:
        calendar.mark_done(
            db,
            tenant_id=tenant_id,
            actor_id=actor_id,
            period_id=row.period_id,
            proof=f"sent {row.sent_on.isoformat()}, file {row.number}",
            now=now,
        )


def send(
    ctx: ListContext,
    row: SentFile,
    *,
    sent_on: date | None,
    sent_how: str,
) -> None:
    """A person records that it went."""
    how = sent_how.strip()
    if sent_on is None or not how:
        raise BadRequestError("Say when it was sent and how.")
    if sent_on > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise BadRequestError("It was not sent after today.")
    if not row.looked_files or _files(ctx, row) != row.looked_files:
        raise BadRequestError(
            "The files are not the ones looked at, or you may not open them: "
            "change the file and look again."
        )
    actor = UUID(ctx.actor_id)
    row.status = SENT
    row.sent_on, row.sent_how = sent_on, how[:500]
    row.sent_by = actor
    row.sent_by_name = _name(ctx.db, ctx.tenant_id, actor)
    _done(ctx.db, ctx.tenant_id, row, actor, ctx.now)


__all__ = [
    "KEPT_FILES",
    "LOOKED",
    "ON_ITS_WAY",
    "PREPARING",
    "RECORD_TYPE",
    "SENT",
    "arrived",
    "back",
    "look",
    "not_arrived",
    "proof_added",
    "queue",
    "said_it_did_not_go",
    "said_it_went",
    "send",
    "start",
    "withdrawn",
]
