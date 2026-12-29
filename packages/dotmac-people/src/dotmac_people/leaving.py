"""What closes a leaver's access, and what tells approvals who manages whom.

The people directory owns neither sign-in nor approvals: the module that owns
sign-in adds its road to ``people.leaver_roads``.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.models import ExternalIdentityBinding, UserCredential
from sqlalchemy import select
from sqlalchemy.orm import Session

LEAVER_ROADS: Final = "people.leaver_roads"


@dataclass(frozen=True, slots=True)
class LeaverRoad:
    code: str
    #: ``(db, tenant_id, ordered_by_party, leaver_party)``; raises if it fails.
    run: Callable[[Session, UUID, UUID, UUID], None]
    #: ``(db, tenant_id, leaver_party, period)``, after ``run`` failed on the
    #: daily round and was rolled back: tell whoever can clear the way.
    stuck: Callable[[Session, UUID, UUID, UUID], None] | None = None


LEAVE_ROADS: Final = "people.leave_roads"

ROTA_ROADS: Final = "people.rota_roads"

FINAL_PAY_ROADS: Final = "people.final_pay_roads"

LEAVER_DUES: Final = "people.leaver_dues"

#: The one line a viewer gets instead of payroll's own, where they lack its
#: right: no kind, number or amount.
PAYROLL_HAS_SOMETHING: Final = "Payroll still has something to settle with them."

LETTERS: Final = "people.letters"

PAID_ROADS: Final = "people.paid_roads"


@dataclass(frozen=True, slots=True)
class PaidRoad:
    """Who knows which days were paid already. Its words carry no amount."""

    code: str
    #: ``(db, tenant_id, person_party, first_day, last_day, decided)`` -> ""
    #: where none of those days was paid (and, once decided, where the change
    #: moves no pay); else one sentence a month.
    words: Callable[[Session, UUID, UUID, date, date, bool], str]
    #: ``(db, tenant_id, person_party, first_day, last_day, key, now)``: after a
    #: decision, tells the person, once per ``key`` and month.
    tell: Callable[[Session, UUID, UUID, date, date, str, datetime], None]


@dataclass(frozen=True, slots=True)
class Letters:
    """Letters to a staff member from a template, kept as issued."""

    code: str
    #: ``(ctx)`` -> ``(value, name)`` of each letter that can be made.
    templates: Callable[[Any], Sequence[tuple[str, str]]]
    #: ``(ctx, employee_id, template)``; raises why it cannot.
    make: Callable[[Any, UUID, str], None]
    #: ``(db, tenant_id, employee_id)`` -> ``(document_id, words, when)``.
    issued: Callable[[Session, UUID, UUID], Sequence[tuple[UUID, str, datetime]]]
    #: The same three for a discipline case, kept on the case and seen only by
    #: those who see cases.
    case_templates: Callable[[Any], Sequence[tuple[str, str]]]
    #: The last is why, asked where the letter is about its own writer.
    case_make: Callable[[Any, UUID, str, str], None]
    case_issued: Callable[[Session, UUID, UUID], Sequence[tuple[UUID, str, datetime]]]


@dataclass(frozen=True, slots=True)
class FinalPayRoad:
    """Who makes the last pay of somebody who is leaving."""

    code: str
    #: ``(db, tenant_id, actor, employee_id)``; raises why it cannot.
    make: Callable[[Session, UUID, UUID, UUID], None]
    #: ``(ctx, person_party)``: pay already worked out or posted on days that
    #: are no longer theirs, in words, as far as the viewer may read it.
    stale: Callable[[Any, UUID], Sequence[str]] | None = None
    #: ``(db, tenant_id, person_party)``: what is due to somebody who has left
    #: and no payslip has paid, in words; shown to who holds ``owed_right``.
    owed: Callable[[Session, UUID, UUID], Sequence[str]] | None = None
    owed_right: str = ""
    #: The rights ``stale`` asks, so that the page knows who holds them.
    asks_rights: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class LeaverDues:
    """What a leaver still owes, from a module that knows."""

    code: str
    #: ``(ctx, person_party)`` -> one line for each thing owed. The giver asks
    #: its own right for what it says.
    owing: Callable[[Any, UUID], Sequence[str]]
    asks_rights: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RotaRoad:
    """Who else must know when somebody is planned to work."""

    code: str
    #: ``(db, tenant_id, person_party, starts_at, ends_at, source)``
    planned: Callable[[Session, UUID, UUID, datetime, datetime, str], None]
    #: ``(db, tenant_id, source)``: that shift does not happen.
    dropped: Callable[[Session, UUID, str], None]


@dataclass(frozen=True, slots=True)
class LeaveRoad:
    """Who else must know that somebody is away."""

    code: str
    #: ``(db, tenant_id, person_party, first_day, last_day, source)``
    away: Callable[[Session, UUID, UUID, date, date, str], None]
    #: ``(db, tenant_id, source)``: that absence does not happen.
    back: Callable[[Session, UUID, str], None]


SIGN_IN_ROADS: Final = "people.sign_in_roads"


@dataclass(frozen=True, slots=True)
class SignInRoad:
    """Closes a person's sign-in without ending their access for good."""

    code: str
    #: ``(db, tenant_id, ordered_by_party, person_party)``; raises if it fails.
    close: Callable[[Session, UUID, UUID, UUID], None]
    #: ``(ctx, person_party, address)``: invites somebody who has no sign-in;
    #: raises in words.
    invite: Callable[[Any, UUID, str], None] | None = None
    #: ``(db, tenant_id)``: ``(code, name)`` of the roles a job may propose.
    roles: Callable[[Session, UUID], Sequence[tuple[str, str]]] | None = None
    #: ``(db, tenant_id, person_party)``: the codes of the roles they hold.
    held: Callable[[Session, UUID, UUID], Collection[str]] | None = None
    #: ``(ctx, person_party, role_codes)``: give them as the person asking,
    #: with every check of giving a role; raises in words.
    give: Callable[[Any, UUID, Sequence[str]], None] | None = None
    #: ``(db, tenant_id, person_party, role_codes)``: in words, the pairs of
    #: roles that don't usually go together, were these given.
    warns: Callable[[Session, UUID, UUID, Sequence[str]], Sequence[str]] | None = None


#: Work of a bridge, done with the hourly leaver job.
HOURLY_WORK: Final = "people.hourly_work"


@dataclass(frozen=True, slots=True)
class HourlyWork:
    code: str
    #: ``(db, tenant_id, now)``; does nothing twice.
    run: Callable[[Session, UUID, datetime], None]


def signs_in(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    """By a password here, or through an outside provider."""
    return any(
        db.scalar(
            select(model.id)
            .where(model.tenant_id == tenant_id, model.party_id == party_id)
            .limit(1)
        )
        for model in (UserCredential, ExternalIdentityBinding)
    )


#: The papers in a person's joining and leaving steps, for their record page.
STEP_PAPERS: Final = "people.step_papers"


@dataclass(frozen=True, slots=True)
class StepPapers:
    code: str
    #: ``(db, tenant_id, employee_id)``: ``(record type, record id, file id,
    #: step, file name, when)``. Who may see them is asked by the page.
    listed: Callable[
        [Session, UUID, UUID], Sequence[tuple[str, UUID, UUID, str, str, datetime]]
    ]


#: Told when the employer records somebody's work address.
ADDRESS_RECORDED: Final = "people.work_address_recorded"


@dataclass(frozen=True, slots=True)
class AddressRecorded:
    code: str
    #: ``(ctx, employee_id)``, inside the command that recorded it.
    heard: Callable[[Any, UUID], None]


#: Heard at the hiring press, which alone knows what HR typed and who did it.
HIRED_HERE: Final = "people.hired_here"


@dataclass(frozen=True, slots=True)
class HiredHere:
    code: str
    #: ``(ctx, employee_id, contact, work_email, their_mailbox)``, inside the
    #: hiring command.
    heard: Callable[[Any, UUID, str, str, bool], None]


#: Somebody not known here yet, for a new staff record.
NEW_PERSON: Final = "people.new_person"


@dataclass(frozen=True, slots=True)
class NewStaffPerson:
    code: str
    #: ``(ctx, first_name, last_name, reach, somebody_else)`` -> the person's id,
    #: without a sign-in; ``reach`` is ``(channel, value)``. Raises in words. The
    #: staff record is written in the same save.
    make: Callable[[Any, str, str, Sequence[tuple[str, str]], bool], UUID]
    #: ``(ctx, person_party, address)``: this is their work mailbox.
    confirm: Callable[[Any, UUID, str], None] | None = None
    #: ``(ctx, phone_or_email)`` -> ``(id, name)`` of the persons with exactly it.
    #: The name is said only to a holder of one of ``asks_rights``.
    find: Callable[[Any, str], Sequence[tuple[UUID, str]]] | None = None
    #: The rights that let somebody read who is known here.
    asks_rights: tuple[str, ...] = ()


MY_LISTS: Final = "people.my_lists"


@dataclass(frozen=True, slots=True)
class MyList:
    """A short list on "My work", from a module that works beside the staff."""

    code: str
    title: str
    #: ``(db, tenant_id, person_party)`` -> ``(words, path from the staff pages
    #: beside "staff-work", or "")``; the person's own only, and no amounts.
    rows: Callable[[Session, UUID, UUID], Sequence[tuple[str, str]]]


STAFF_LISTS: Final = "people.staff_lists"


@dataclass(frozen=True, slots=True)
class StaffList:
    """What is to be done when somebody joins or leaves, made as their tasks."""

    code: str
    #: ``(db, tenant_id, ordered_by_party, employee_id, what, first_day)``, with
    #: ``what`` "joining" or "leaving". Raises in words if it can't be made.
    start: Callable[[Session, UUID, UUID, UUID, str, date], None]
    #: ``(db, tenant_id, employee_id, what="leaving")``: an ordered ending, or
    #: an ordered return ("joining"), was taken back, so the tasks of that list
    #: not done yet are not to be done.
    stop: Callable[..., None] | None = None


AWAY_WORK: Final = "people.away_work"


@dataclass(frozen=True, slots=True)
class AwayWork:
    """One sort of work that can fall in somebody's absence."""

    code: str
    label: str
    #: Its planner: who holds this right is told.
    right: str
    #: ``(db, tenant_id, person_party, first_day, last_day)`` -> how many.
    count: Callable[[Session, UUID, UUID, date, date], int]


COURSES: Final = "people.courses"


@dataclass(frozen=True, slots=True)
class CoursesDone:
    """A person's certificates, from the module that keeps courses."""

    code: str
    #: ``(db, tenant_id, person_party)`` -> ``(title, slug, issued, expires)``.
    of: Callable[[Session, UUID, UUID], Sequence[tuple[str, str, date, date | None]]]


__all__ = [
    "AWAY_WORK",
    "COURSES",
    "HIRED_HERE",
    "HOURLY_WORK",
    "LEAVER_ROADS",
    "LEAVE_ROADS",
    "MY_LISTS",
    "NEW_PERSON",
    "ROTA_ROADS",
    "SIGN_IN_ROADS",
    "STAFF_LISTS",
    "STEP_PAPERS",
    "AwayWork",
    "CoursesDone",
    "HiredHere",
    "HourlyWork",
    "LeaveRoad",
    "LeaverRoad",
    "MyList",
    "NewStaffPerson",
    "RotaRoad",
    "SignInRoad",
    "StaffList",
    "StepPapers",
    "signs_in",
]
