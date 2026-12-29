"""The dates of staff that are told before or on the day. Birthdays and
anniversaries need Party's dates and are left out without them. Which days is a
setting; who is told is each message's own rule. No message says anybody's year
of birth or age. What a day without the job missed is sent when it runs again,
except greetings: one later than the company's number of days is not sent, and
that is written in the history. Endings are always told, once for each matter
however many days were missed.

Somebody who switched off that colleagues hear their dates still gets their own
greeting; nobody else is told of their birthday or anniversary."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime, timedelta
from typing import Any, Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel import role_rights
from dotmac_kernel.display import company_day, falls_on
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.notice_road import (
    NoticeDeclaration,
    raise_notice,
)
from dotmac_kernel.settings_resolver import resolve
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.coming_up import LEAP, Birthdays, birthdays
from dotmac_people.models import DateRun, Employee
from dotmac_people.records import (
    Competency,
    DisciplineCase,
    EmploymentContract,
    PersonCompetency,
    Qualification,
)
from dotmac_people.settings import (
    CASE_ANSWER_DAYS,
    DATE_DAYS,
    GREETING_LATE_DAYS,
)
from dotmac_people.still_here import still_employed

_HR: Final = "people.employee.change"


def _declared(
    code: str,
    label: str,
    audiences: tuple[str, ...],
    *variables: str,
    channels: tuple[str, ...] = ("email",),
    way_in: bool = False,
    about: str = "",
) -> NoticeDeclaration:
    said = ("name", "day", *variables)
    sample = {
        "name": "A. Person",
        "day": "3 March",
        "what": "Made up",
        "years": "2",
        "when": "today",
    }
    return NoticeDeclaration(
        code=f"people.{code}",
        label=label,
        variables=said,
        audiences=audiences,
        outside=(),
        channels=channels,
        way_in=way_in,
        sample={name: sample[name] for name in said},
        # about a private record: the message list shows it by that record's
        # rule, and never says who was told
        about=about,
        hides_recipient=bool(about),
    )


BIRTHDAY: Final = _declared("birthday", "Birthday", ("person", "manager", "hr"), "when")
ANNIVERSARY: Final = _declared(
    "work_anniversary", "Work anniversary", ("person", "manager", "hr"), "when"
)
#: The years are said to the person alone.
OWN_ANNIVERSARY: Final = _declared(
    "own_work_anniversary",
    "Your work anniversary",
    ("person",),
    "years",
    "when",
)
PROBATION: Final = _declared("probation_ending", "Probation ending", ("manager", "hr"))
CONTRACT: Final = _declared("contract_ending", "Contract ending", ("manager", "hr"))
QUALIFICATION: Final = _declared(
    "qualification_ending",
    "Certificate or qualification ending",
    ("person", "manager", "hr"),
    "what",
)
WELCOME: Final = _declared("welcome", "Welcome", ("person",))
CASE_ANSWER_DUE: Final = _declared(
    "case_answer_due", "Answer still awaited", ("person",)
)
#: Sent by ``checklists``, where projects are composed.
TASK_OVERDUE: Final = NoticeDeclaration(
    code="people.task_overdue",
    label="Joining or leaving task overdue",
    variables=("name", "day", "what"),
    audiences=("person",),
    outside=(),
    else_right="projects.task.change",
    sample={"name": "A. Person", "day": "3 March", "what": "Made up"},
)
#: Sent when a case is opened to its person.
CASE_TO_ANSWER: Final = _declared(
    "case_to_answer",
    "Something to answer",
    ("person",),
    channels=("email", "screen"),
    way_in=True,
    about="people.discipline_case",
)
#: Sent when a decision on the person's case is withdrawn. It says neither the
#: matter nor the word "discipline": mail is read elsewhere.
DECISION_WITHDRAWN: Final = _declared(
    "decision_withdrawn",
    "Something on your page changed",
    ("person",),
    way_in=True,
    about="people.discipline_case",
)
#: A case's messages say neither the matter nor the word: mail is read elsewhere.
TEXTS: Final = (
    *(
        MessageText(notice.code, subject, body, channel)
        for notice, subject, body in (
            (BIRTHDAY, "Birthday: {name}", "{name} has a birthday {when}, on {day}."),
            (
                ANNIVERSARY,
                "Work anniversary: {name}",
                "{name} has a work anniversary {when}, on {day}.",
            ),
            (
                OWN_ANNIVERSARY,
                "Your work anniversary",
                "{name}, your anniversary is {when}, on {day}. Years with us: {years}.",
            ),
            (
                PROBATION,
                "Probation ending: {name}",
                "The probation of {name} ends on {day}.",
            ),
            (
                CONTRACT,
                "Contract ending: {name}",
                "The contract of {name} ends on {day}.",
            ),
            (QUALIFICATION, "Ending: {what}", "{what} of {name} ends on {day}."),
            (WELCOME, "Welcome, {name}", "{name}, welcome. Your first day is {day}."),
            (
                CASE_TO_ANSWER,
                "Something to answer",
                "{name}, something waits for your answer until {day}. "
                "It is under My work.",
            ),
            (
                CASE_ANSWER_DUE,
                "Answer still awaited",
                "An answer from {name} is awaited until {day}.",
            ),
            (TASK_OVERDUE, "Overdue: {what}", "{what} for {name} was due on {day}."),
        )
        for channel in notice.channels
    ),
    MessageText(
        DECISION_WITHDRAWN.code,
        "Something on your page changed",
        "{name}, something on your own page was changed on {day}. Sign in to read it.",
    ),
)
NOTICES: Final = (
    BIRTHDAY,
    ANNIVERSARY,
    OWN_ANNIVERSARY,
    PROBATION,
    CONTRACT,
    QUALIFICATION,
    WELCOME,
    CASE_TO_ANSWER,
    CASE_ANSWER_DUE,
    TASK_OVERDUE,
    DECISION_WITHDRAWN,
)


def days_said(said: str) -> tuple[int, ...]:
    """``"14,7,0"``: so many days before. Empty: not told."""
    return tuple(
        sorted({int(p) for p in said.split(",") if p.strip().isdigit()}, reverse=True)
    )


def _days(db: Session, tenant_id: UUID, code: str) -> tuple[int, ...]:
    return days_said(str(resolve(db, DATE_DAYS[code], tenant_id=tenant_id) or ""))


def _hr(db: Session, tenant_id: UUID) -> list[UUID]:
    """Who holds the right now."""
    held = role_rights.current_staff(db, tenant_id, code=_HR)
    return [row[0] for row in db.execute(held)]


def _staff(
    db: Session, tenant_id: UUID, day: date, *wanted: object
) -> Sequence[Employee]:
    """Who is employed on ``day``, the day of the date told: nothing is said of
    a date after somebody's last day (D-1725)."""
    return db.scalars(
        sa.select(Employee).where(
            Employee.tenant_id == tenant_id,
            still_employed(day),
            *wanted,
        )
    ).all()


#: To the person these are a greeting, said on the day and not before it.
_GREETINGS: Final = (BIRTHDAY, ANNIVERSARY, OWN_ANNIVERSARY)
#: Worthless when old, unlike a notice that something ends.
_NOT_SENT_LATE: Final = (*_GREETINGS, WELCOME)
AUDIT_SKIPPED: Final = "people.dates.not_sent_late"


class _Telling:
    def __init__(self, db: Session, tenant_id: UUID, now: datetime) -> None:
        self.db, self.tenant_id, self.now = db, tenant_id, now
        self._hr: list[UUID] | None = None
        #: The day whose run this is: today, or one that was missed.
        self.on = company_day(db, tenant_id, now)
        #: What is told at the end, the latest said of each matter.
        self._held: dict[tuple[str, UUID, str], dict] = {}

    def tell(
        self,
        notice: NoticeDeclaration,
        employee: Employee,
        key: str,
        day: date,
        *,
        colleagues: bool = True,
        **values: str,
    ) -> None:
        if notice in _NOT_SENT_LATE and (
            company_day(self.db, self.tenant_id, self.now) - self.on
        ).days > int(resolve(self.db, GREETING_LATE_DAYS, tenant_id=self.tenant_id)):
            work._record(
                self.db,
                self.tenant_id,
                None,
                AUDIT_SKIPPED,
                "employee",
                employee.id,
                message=notice.code,
                day=day.isoformat(),
            )
            return
        if self._hr is None:
            self._hr = _hr(self.db, self.tenant_id)
        audiences: dict[str, list[UUID]] = {}
        if "person" in notice.audiences and (
            notice not in _GREETINGS or day == self.on
        ):
            audiences["person"] = [employee.party_id]
        if colleagues and "manager" in notice.audiences:
            manager = work.manager_to_ask(self.db, self.tenant_id, employee.party_id)
            audiences["manager"] = [manager] if manager else []
        if colleagues and "hr" in notice.audiences:
            # nobody is told twice about themselves
            audiences["hr"] = [p for p in self._hr if p != employee.party_id]
        if not audiences:
            return
        if "when" in notice.variables:
            today = day == company_day(self.db, self.tenant_id, self.now)
            values["when"] = "today" if today else f"on {day:%-d %B}"
        message = {
            "key": f"{notice.code}:{employee.id}:{key}",
            "values": {
                "name": employee.employee_name,
                "day": f"{day:%-d %B}",
                **values,
            },
            "audiences": audiences,
            "now": self.now,
        }
        if notice in _NOT_SENT_LATE:
            raise_notice(self.db, self.tenant_id, notice.code, **message)
        else:
            # the key ends with the days before: without it, it names the matter
            matter = (notice.code, employee.id, key.rsplit(":", 1)[0])
            self._held[matter] = message

    def send_held(self) -> None:
        for (code, _, _), message in self._held.items():
            raise_notice(self.db, self.tenant_id, code, **message)
        self._held.clear()


def _tell_party_dates(
    db: Session, tenant_id: UUID, today: date, say: _Telling, kept: Birthdays
) -> None:
    for before in _days(db, tenant_id, "birthday"):
        day = today + timedelta(days=before)
        born = kept.on(tenant_id, [day], leap=LEAP, living=True)
        for employee in _staff(db, tenant_id, day, Employee.party_id.in_(born)):
            say.tell(
                BIRTHDAY,
                employee,
                f"{day}:{before}",
                day,
                colleagues=not employee.dates_quiet,
            )

    for before in _days(db, tenant_id, "anniversary"):
        day = today + timedelta(days=before)
        for employee in _staff(
            db,
            tenant_id,
            day,
            falls_on(Employee.date_of_joining, day, LEAP),
            Employee.date_of_joining < date(day.year, 1, 1),
        ):
            years = day.year - employee.date_of_joining.year
            say.tell(
                OWN_ANNIVERSARY,
                employee,
                f"{day}:{before}",
                day,
                years=str(years),
            )
            if not employee.dates_quiet:
                say.tell(ANNIVERSARY, employee, f"{day}:{before}", day)


def tell_dates(db: Session, tenant_id: UUID, now: datetime) -> None:
    """What is due today, after every day since the last one done. Told once:
    the key names the person, date and day."""
    say = _Telling(db, tenant_id, now)
    today = company_day(db, tenant_id, now)
    run = db.scalar(sa.select(DateRun).where(DateRun.tenant_id == tenant_id))
    day = today if run is None else min(run.done_on + timedelta(days=1), today)
    while day <= today:
        say.on = day
        _tell_day(db, tenant_id, day, say)
        day += timedelta(days=1)
    say.send_held()
    if run is None:
        db.add(DateRun(tenant_id=tenant_id, done_on=today))
    else:
        run.done_on = today
    db.flush()


def _unanswered(db: Session, tenant_id: UUID) -> Sequence[DisciplineCase]:
    """Cases opened to their person and not yet answered or decided."""
    return db.scalars(
        sa.select(DisciplineCase).where(
            DisciplineCase.tenant_id == tenant_id,
            DisciplineCase.status == "opened",
            DisciplineCase.opened_at.is_not(None),
        )
    ).all()


def _tell_day(db: Session, tenant_id: UUID, today: date, say: _Telling) -> None:
    if kept := birthdays():
        _tell_party_dates(db, tenant_id, today, say, kept)

    for notice, code, column in (
        (PROBATION, "probation", Employee.probation_end_date),
        (WELCOME, "welcome", Employee.date_of_joining),
    ):
        for before in _days(db, tenant_id, code):
            day = today + timedelta(days=before)
            for employee in _staff(db, tenant_id, day, column == day):
                say.tell(notice, employee, f"{day}:{before}", day)

    for before in _days(db, tenant_id, "contract"):
        day = today + timedelta(days=before)
        ending = sa.select(EmploymentContract.employee_id).where(
            EmploymentContract.tenant_id == tenant_id,
            EmploymentContract.ends_on == day,
        )
        for employee in _staff(db, tenant_id, day, Employee.id.in_(ending)):
            say.tell(CONTRACT, employee, f"{day}:{before}", day)

    answer_days = resolve(db, CASE_ANSWER_DAYS, tenant_id=tenant_id)
    steps = _days(db, tenant_id, "case_reminder") if answer_days else ()
    for case in _unanswered(db, tenant_id) if steps else ():
        day = company_day(db, tenant_id, case.opened_at) + timedelta(
            days=int(answer_days)
        )
        before = (day - today).days
        if before not in steps:
            continue
        for employee in _staff(db, tenant_id, day, Employee.id == case.employee_id):
            say.tell(CASE_ANSWER_DUE, employee, f"{case.id}:{before}", day)

    for before in _days(db, tenant_id, "qualification"):
        day = today + timedelta(days=before)
        for had, competency in db.execute(
            sa.select(PersonCompetency, Competency.name)
            .join(
                Competency,
                (Competency.tenant_id == PersonCompetency.tenant_id)
                & (Competency.id == PersonCompetency.competency_id),
            )
            .where(
                PersonCompetency.tenant_id == tenant_id,
                PersonCompetency.ends_on == day,
                PersonCompetency.ended_on.is_(None),
            )
        ):
            for employee in _staff(db, tenant_id, day, Employee.id == had.employee_id):
                say.tell(
                    QUALIFICATION,
                    employee,
                    f"{had.id}:{day}:{before}",
                    day,
                    what=competency,
                )

    for before in _days(db, tenant_id, "qualification"):
        day = today + timedelta(days=before)
        for held in db.scalars(
            sa.select(Qualification).where(
                Qualification.tenant_id == tenant_id, Qualification.ends_on == day
            )
        ):
            for employee in _staff(db, tenant_id, day, Employee.id == held.employee_id):
                say.tell(
                    QUALIFICATION,
                    employee,
                    f"{held.id}:{day}:{before}",
                    day,
                    what=held.subject,
                )


def _anniversaries(db: Session, tenant_id: UUID, day: date, leap: str) -> dict:
    return {
        e.party_id: e.date_of_joining
        for e in _staff(
            db,
            tenant_id,
            day,
            falls_on(Employee.date_of_joining, day, leap),
            Employee.date_of_joining < date(day.year, 1, 1),
        )
    }


def offer_dates(dates: Any) -> None:
    """Offered to whatever else acts on a date of each person: a campaign.
    ``dates`` is Party's list of them (``party_link``)."""
    dates.offer(
        dates.PersonDate(
            "work_anniversary", "Work anniversary", _anniversaries, private=True
        )
    )


__all__ = ["NOTICES", "days_said", "offer_dates", "tell_dates"]
