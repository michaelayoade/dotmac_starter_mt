"""The walk of ``erp_people``: a company, its staff, their roles and sign-in, by
the pages of the smallest application with People.

    python -m tests.scenarios.erp_people_road <phase> <state.json>

Run by ``test_company_and_staff``. Each phase is a process of its own on the same
database, so each one is a restart too. Everything is a page and a button, but
what a server's operator types, and the day's job, which is run at the moment the
walk names.
"""

from __future__ import annotations

import html
import re
from datetime import UTC, date, datetime, time, timedelta
from threading import Event, Thread
from types import ModuleType
from typing import TYPE_CHECKING, NamedTuple
from uuid import UUID
from zoneinfo import ZoneInfo

from dotmac_kernel import module_choice
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.models import Party, Role, RoleRight
from dotmac_kernel.role_rights import held_codes
from dotmac_kernel.settings_pages import field_token
from dotmac_kernel.testing.commands import planted, tenant_session
from dotmac_people import own_details, service, work
from dotmac_people.contracts import EmployeeStatus
from dotmac_people.models import Employee
from dotmac_people.records import EmploymentPeriod
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.scenarios.browser_forms import pressed
from tests.scenarios.erp_people import ADDED, assembly, people_party, staff_people
from tests.scenarios.small_application import day_job, modules_page, walk
from tests.scenarios.staff_road import (
    ADMIN,
    API_USERS,
    BRAND,
    HELD,
    HISTORY,
    LOGIN,
    USERS,
    USERS_PAGE,
    Installation,
    company_details,
    csrf,
    made_key,
    new_user,
    posts_to,
)

if TYPE_CHECKING:
    from httpx import Response
    from sqlalchemy.orm import Session

COMPANY = "Made-up Ltd"
OFFICER = "hana@example.test"
SECOND = "ola@example.test"
MANAGER = "mary@example.test"
CLEO = "cleo@example.test"

STAFF = "/admin/lists/people.employee"
STAFF_PAGE = "/admin/people/employees"
ENDINGS_PAGE = "/admin/people/employment-periods"
PEOPLE_PAGE = "/admin/party/people"
HOME = "/admin/"
PACK = "/admin/access/role-pack"
REGIONAL = "/admin/settings/page/settings.regional"

#: An hour before world time: a day judged by world time is seen at midnight.
ZONE = "Africa/Lagos"

#: Everything a role holds, whole. A right more or less is a decision about the
#: standard pack, not a detail of this walk.
RIGHTS_OF = {
    "team_lead": """
        audit_history.read_record party.party.read people.attendance.approve
        people.employee.read people.leave.approve people.staff_department.read
    """,
    "hr_officer": """
        people.absence_proposal.change people.absence_proposal.decide
        people.absence_proposal.read people.attendance.change people.attendance.read
        people.attendance_correction.change people.attendance_correction.read
        people.company_event.change people.company_event.read
        people.competency.change people.competency.read people.contract.change
        people.contract.read people.dates.read people.employee.change
        people.employee.read people.employment_period.change
        people.employment_period.read people.employment_type.read
        people.event_invitation.change people.event_invitation.read
        people.grade.read people.handbook_acknowledgement.change
        people.handbook_acknowledgement.read people.handbook_document.change
        people.handbook_document.publish people.handbook_document.read
        people.interview.change people.interviewer.change
        people.job_application.change people.job_description.change
        people.job_description.publish people.job_description.read
        people.job_description_read.change people.job_description_read.read
        people.job_offer.change people.job_offer.read people.job_opening.change
        people.job_opening.read people.job_role.read people.job_title.read
        people.last_day.read people.leave.change people.leave.read
        people.leave_encashment.change people.leave_encashment.read
        people.leave_movement.change people.leave_movement.read
        people.leave_type.read people.leaving_notice.change
        people.leaving_notice.read people.opening_recruiter.change
        people.opening_recruiter.read people.person_competency.change
        people.person_competency.read people.position.read
        people.position_assignment.change people.position_assignment.read
        people.qualification.change people.qualification.read
        people.recruitment.read_all people.required_course.change
        people.required_course.read people.role_competency.change
        people.role_competency.read people.role_confirmation.change
        people.role_confirmation.read people.rota_pattern.change
        people.rota_pattern.read people.rota_shift.change
        people.rota_shift.publish people.rota_shift.read people.rota_swap.change
        people.rota_swap.decide people.rota_swap.read
        people.staff_department.change people.staff_department.read
        people.work_place.change people.work_place.read
    """,
    "hr_manager": """
        audit_history.read_record company_calendar.change party.identity.count
        people.attendance.approve people.attendance.decide people.attendance.read
        people.attendance_correction.change people.attendance_correction.read
        people.company_event.read people.competency.read people.contract.change
        people.contract.read people.dates.read people.dependant.change
        people.dependant.read people.discipline_case.change
        people.discipline_case.decide people.discipline_case.read
        people.employee.change people.employee.end people.employee.read
        people.employment_period.change people.employment_period.read
        people.employment_type.change people.employment_type.read
        people.event_invitation.read people.final_papers.change
        people.grade.change people.grade.read people.hour_rate.change
        people.hour_rate.read people.job_description.read
        people.job_description_read.read people.job_offer.read
        people.job_opening.publish people.job_opening.read people.job_role.change
        people.job_role.read people.job_title.change people.job_title.read
        people.last_day.read people.leave.approve people.leave.change
        people.leave.decide people.leave.grant people.leave.read
        people.leave_encashment.approve people.leave_encashment.read
        people.leave_movement.change people.leave_movement.read
        people.leave_type.change people.leave_type.read
        people.leaving_notice.change people.leaving_notice.read
        people.medical.show people.number_change.change
        people.number_change.decide people.number_change.read
        people.person_competency.read people.position.change people.position.read
        people.position_assignment.change people.position_assignment.read
        people.private.change people.private.read people.private.show
        people.qualification.change people.qualification.read
        people.recruitment.read_all people.required_course.change
        people.required_course.read people.role_competency.read
        people.staff_change.change people.staff_change.read
        people.staff_department.change people.staff_department.read
        people.suspension.change people.suspension.read people.work_place.read
    """,
    # what everybody who is invited gets
    "staff": """
        company_calendar.read people.interview.read people.interviewer.note
        people.interviewer.read people.job_application.read
        people.who_is_away.read place.read records.mentions.own region.read
        staff_workspace.access staff_workspace.work.read
    """,
}


# -- what is kept -----------------------------------------------------------


def _today(here: Installation) -> date:
    with tenant_session(here.engine, here.organisation()) as db:
        return work.day_of(db, here.organisation())


def _rights(here: Installation, email: str) -> set[str]:
    """Every right this person holds now, asked as a page asks it."""
    (person,) = here.person(email)
    with tenant_session(here.engine, here.organisation()) as db:
        return set(held_codes(db, here.organisation(), person))


def _stored(here: Installation, role: str) -> set[str]:
    return {
        row[0]
        for row in here.read(
            select(RoleRight.code)
            .join(Role, Role.id == RoleRight.role_id)
            .where(Role.slug == role)
        )
    }


def _named(here: Installation, name: str) -> list[UUID]:
    """The persons of this name, on the staff or not."""
    return [
        row[0] for row in here.read(select(Party.id).where(Party.display_name == name))
    ]


def _staff_numbers(here: Installation) -> set[str]:
    return {row[0] for row in here.read(select(Employee.employee_code))}


class _Kept(NamedTuple):
    """One ended employment as it stands."""

    id: UUID
    ended_on: date
    closed_at: datetime | None


def _endings(here: Installation) -> list[_Kept]:
    kept = EmploymentPeriod
    return [
        _Kept(*row)
        for row in here.read(
            select(kept.id, kept.ended_on, kept.closed_at).where(
                kept.employee_id == UUID(here.state["cleo"])
            )
        )
    ]


def _status(here: Installation) -> EmployeeStatus:
    employee = UUID(here.state["cleo"])
    ((status,),) = here.read(select(Employee.status).where(Employee.id == employee))
    return EmployeeStatus(status)


def _back(here: Installation, email: str) -> TestClient:
    """The session this person left open in the phase before."""
    return here.browser(here.state["cookies"][email])


def _keep(here: Installation, **clients: TestClient) -> None:
    emails = {"admin": ADMIN, "officer": OFFICER, "second": SECOND}
    emails |= {"manager": MANAGER, "cleo": CLEO}
    held = here.state.setdefault("cookies", {})
    held.update({emails[who]: dict(client.cookies) for who, client in clients.items()})


def _says(answer: Response, words: str) -> None:
    assert words in html.unescape(answer.text), (words, answer.status_code)


def _signed_out(answer: Response) -> None:
    assert answer.status_code in (302, 303), answer.status_code
    assert LOGIN in answer.headers["location"]


def _key(here: Installation) -> int:
    answer = here.browser().get(API_USERS, headers={"X-Api-Key": here.state["key"]})
    return int(answer.status_code)


# -- the company and the desk -------------------------------------------------


def company(here: Installation) -> None:
    """The first administrator starts the company, applies the standard pack and
    makes the accounts of the HR desk."""
    admin = here.first_sign_in(ADMIN, here.state["link"])
    company_details(here, admin, COMPANY, publish=True)
    assert here.legal_name() == COMPANY
    assert COMPANY in here.open(admin, HOME).text, "the page doesn't say whose"
    applied = here.send(
        admin,
        here.open(admin, PACK),
        PACK,
        pressing="Apply",
        own_code=here.code(ADMIN),
    )
    assert applied.status_code == 303, "the pack was not applied"
    for role, rights in RIGHTS_OF.items():
        assert _stored(here, role) == set(rights.split()), role

    box = "v_" + field_token("display", "timezone")
    zone = here.send(
        admin,
        here.open(admin, REGIONAL),
        REGIONAL,
        **{box: ZONE, "reason": "Where we are"},
    )
    assert zone.status_code == 303, "the time zone was not saved"

    clients = {"admin": admin}
    for who, email, first, role in (
        ("officer", OFFICER, "Hana", "hr_officer"),
        ("second", SECOND, "Ola", "hr_officer"),
        ("manager", MANAGER, "Mary", "hr_manager"),
    ):
        assert new_user(here, admin, email, first).status_code == 303
        (person,) = here.person(email)
        given = here.press(
            admin,
            f"{USERS}/form/give_role/{person}",
            own=ADMIN,
            role=str(here.role(role)),
            reason="Their work",
        )
        assert given.status_code == 303, f"{role} was not given"
        link = here.server("password-link", email).split("#", 1)[1]
        clients[who] = here.first_sign_in(email, link)
        assert clients[who].get(STAFF_PAGE).status_code == 200, who
    _keep(here, **clients)


# -- Cleo -----------------------------------------------------------------------


def _new_staff(here: Installation, first: str, contact: str) -> dict[str, str]:
    return {
        "contact": contact,
        "first_name": first,
        "last_name": "Clerk",
        "joined_on": _today(here).isoformat(),
    }


def _broken(*_given: object, **_more: object) -> None:
    raise RuntimeError("interrupted")


def _hired(here: Installation, officer: TestClient) -> str:
    """Cleo on the staff record: refused, broken off, saved, pressed again."""
    new = f"{STAFF}/form/create"
    said = _new_staff(here, "Cleo", CLEO)
    nobody = here.press(officer, new, staff_number="S-1", **(said | {"first_name": ""}))
    assert nobody.status_code == 409, nobody.status_code
    _says(nobody, "Say the first and last name.")

    # stopped after the person, after the staff record and at the last step
    steps: tuple[tuple[ModuleType, str], ...] = (
        (service, "create_employee"),
        (own_details, "make_private_row"),
        (work, "start_list"),
    )
    for owner, step in steps:
        with planted(owner, step, _broken):
            stopped = here.press(officer, new, staff_number="S-1", **said)
        assert stopped.status_code == 500, (step, stopped.status_code)
        assert not _named(here, "Cleo Clerk"), f"{step}: a person was left"
        assert not _staff_numbers(here), f"{step}: a staff record was left"

    form = here.open(officer, new)
    first, again = (
        here.send(officer, form, posts_to(form, new), staff_number="S-1", **said)
        for _ in range(2)
    )
    assert first.status_code == again.status_code == 303
    assert first.headers["location"] == again.headers["location"]
    twice = here.press(officer, new, staff_number="S-2", **said)
    assert twice.status_code == 409, twice.status_code
    _says(twice, "Cleo Clerk is already on the staff record.")
    assert _staff_numbers(here) == {"S-1"}
    assert len(_named(here, "Cleo Clerk")) == 1
    record = str(first.headers["location"]).split("?")[0].rsplit("/", 1)[1]
    assert here.open(officer, f"{STAFF_PAGE}/{record}").status_code == 200
    return record


def cleo(here: Installation) -> None:
    """Taken on by the HR officer; invited and given a role by the
    administrator; what she opens, and what she no longer opens."""
    admin, officer = _back(here, ADMIN), _back(here, OFFICER)
    here.state["cleo"] = record = _hired(here, officer)
    (person,) = _named(here, "Cleo Clerk")
    assert not here.person(CLEO), "an account came with the staff record"

    invite = f"{STAFF}/form/invite/{record}"
    assert officer.get(invite).status_code == 404, "the HR desk makes accounts"
    odd = new_user(here, admin, "ada@intranet", "Ada")
    assert odd.status_code == 400, odd.status_code
    _says(odd, "That is not an e-mail address")
    # a second person with the account would stay when the first one leaves
    second = new_user(here, admin, CLEO, "Cleo")
    assert second.status_code == 409, second.status_code
    _says(second, "Already here: invite them from their record")
    assert not here.person(CLEO), "an account beside her staff record"
    assert _named(here, "Cleo Clerk") == [person]
    sent = here.press(admin, invite, own=ADMIN, invite_to=CLEO)
    assert sent.status_code == 303, "no invitation was sent"
    assert here.person(CLEO) == [person], "the account is somebody else's"
    lead = here.role("team_lead")
    give = f"{USERS}/form/give_role/{person}"
    given = here.press(admin, give, own=ADMIN, role=str(lead))
    assert given.status_code == 303, "the role was not given"
    her = here.first_sign_in(CLEO, here.mailed_link(CLEO))

    staff = set(RIGHTS_OF["staff"].split())
    hers = staff | set(RIGHTS_OF["team_lead"].split())
    # who may approve leave may read it
    assert _rights(here, CLEO) == hers | {"people.leave.read"}
    for page in (HOME, STAFF_PAGE, PEOPLE_PAGE):
        assert her.get(page).status_code == 200, page
    for page in (USERS_PAGE, BRAND, HISTORY, ENDINGS_PAGE):
        assert her.get(page).status_code == 403, page
    for form in ("create", f"end_employment/{record}", f"invite/{record}"):
        assert her.get(f"{STAFF}/form/{form}").status_code == 404, form

    # taken away while she is signed in: her next press
    taken = here.press(admin, f"{HELD}/form/take_role/{person}:{lead}")
    assert taken.status_code == 303, "the role was not taken away"
    for page in (STAFF_PAGE, PEOPLE_PAGE):
        assert her.get(page).status_code == 403, page
    assert her.get(HOME).status_code == 200, "the session ended with the role"
    assert _rights(here, CLEO) == staff

    # given back, and Administrator beside it: only that role makes API keys. It
    # holds sensitive rights, so she signs in anew, with a second step
    for role in ("team_lead", "admin"):
        given = here.press(admin, give, own=ADMIN, role=str(here.role(role)))
        assert given.status_code == 303, f"{role} was not given"
    link = here.server("password-link", CLEO).split("#", 1)[1]
    her = here.first_sign_in(CLEO, link)
    assert her.get(STAFF_PAGE).status_code == 200
    here.state["key"] = made_key(here, her, CLEO)
    _keep(here, admin=admin, officer=officer, cleo=her)


def at_once(here: Installation) -> None:
    """Two HR officers save the same new person at the same moment, each with a
    staff number of their own: the second waits, then is told."""
    new = f"{STAFF}/form/create"
    said = _new_staff(here, "Dan", "dan@example.test")
    saved, let_go = Event(), Event()
    whole = own_details.make_private_row

    def held(db: Session, tenant_id: UUID, employee_id: UUID) -> None:
        """The first stands here with everything written and nothing saved."""
        whole(db, tenant_id, employee_id)
        if not saved.is_set():
            saved.set()
            let_go.wait(60)

    answers: dict[str, Response] = {}

    def press(email: str, number: str) -> Thread:
        client = _back(here, email)
        form = here.open(client, new)

        def send() -> None:
            answers[email] = here.send(
                client, form, posts_to(form, new), staff_number=number, **said
            )

        return Thread(target=send, daemon=True)

    first, second = press(OFFICER, "S-10"), press(SECOND, "S-11")
    with planted(own_details, "make_private_row", held):
        first.start()
        assert saved.wait(60), "the first was never saved"
        second.start()
        second.join(2)
        waited = second.is_alive()
        let_go.set()
        first.join(60)
        second.join(60)
    assert waited, "the second did not wait for the first"
    assert answers[OFFICER].status_code == 303
    assert answers[SECOND].status_code == 409, answers[SECOND].status_code
    _says(answers[SECOND], "Dan Clerk is already on the staff record.")
    assert _staff_numbers(here) == {"S-1", "S-10"}
    assert len(_named(here, "Dan Clerk")) == 1


# -- the last day ------------------------------------------------------------


def _last_day(here: Installation) -> date:
    """The next 31 January, so that the day after is the first of a month."""
    today = _today(here)
    this = date(today.year, 1, 31)
    return this if this > today else date(today.year + 1, 1, 31)


def ordered(here: Installation) -> None:
    """The ending: refused without the right, broken off, pressed twice. Until
    the last day has ended everything of hers works. Nobody waited yet when the
    choice to switch People off was saved; it counts from the next start."""
    assert modules_page(here, WITHOUT_PEOPLE).status_code == 303
    officer, manager = _back(here, OFFICER), _back(here, MANAGER)
    end = f"{STAFF}/form/end_employment/{here.state['cleo']}"
    last = _last_day(here)
    leaving = {"last_day": last.isoformat(), "how": "resigned", "why": "Made up"}
    record = f"{STAFF_PAGE}/{here.state['cleo']}"
    form, other = here.open(manager, end), here.open(manager, end)

    # the HR officer: not offered, no form, and not with the manager's own form
    assert end in here.open(manager, record).text
    assert end not in here.open(officer, record).text
    assert officer.get(end).status_code == 404
    address, data, files = pressed(
        form.text, str(form.url), posts_to(form, end), {**leaving}
    )
    sent = {name: value for name, value in data.items() if isinstance(value, str)}
    assert len(sent) == len(data), "a box of this form sends more than one value"
    sent["csrf_token"] = csrf(officer)
    refused = officer.post(address, data=sent, files=files or None)
    assert refused.status_code == 404, refused.status_code
    assert not _endings(here), "ended without the right"

    with planted(work, "start_list", _broken):
        stopped = here.press(manager, end, **leaving)
    assert stopped.status_code == 500, stopped.status_code
    assert not _endings(here), "a broken save left an ending"
    assert _status(here) is EmployeeStatus.ACTIVE

    for _ in range(2):
        done = here.send(manager, form, posts_to(form, end), **leaving)
        assert done.status_code == 303, done.status_code
    # a second page of it that was still open
    late = here.send(manager, other, posts_to(other, end), **leaving)
    assert late.status_code == 409, late.status_code
    _says(late, "This record changed since you opened the form.")
    (ending,) = _endings(here)
    assert (ending.ended_on, ending.closed_at) == (last, None)
    assert _status(here) is EmployeeStatus.RESIGNED
    said = here.read(
        select(AuditEvent.actor_party_id).where(
            AuditEvent.action == work.AUDIT_ENDED,
            AuditEvent.entity_id == str(ending.id),
        )
    )
    assert [row[0] for row in said] == here.person(MANAGER)
    here.state["last_day"] = last.isoformat()
    _still_in(here)


def _still_in(here: Installation) -> None:
    assert _back(here, CLEO).get(STAFF_PAGE).status_code == 200
    assert _key(here) == 200


def _is_out(here: Installation) -> None:
    """Nothing of hers opens anything; the record and its one ending stay."""
    _signed_out(_back(here, CLEO).get(HOME))
    assert _key(here) == 401
    client, asked = here.asked_for_the_step(CLEO)
    assert asked.status_code != 303, "a leaver signed in"
    _says(asked, "Invalid e-mail or password")
    _signed_out(client.get(HOME))
    (person,) = here.person(CLEO)
    assert not here.grants(person), "a leaver keeps a role"
    (ending,) = _endings(here)
    assert ending.ended_on == date.fromisoformat(here.state["last_day"])
    assert ending.closed_at is not None
    assert _status(here) is EmployeeStatus.RESIGNED


def _midnight(here: Installation, minutes: int) -> datetime:
    """So many minutes from the end of her last day, on the company's clock."""
    day = date.fromisoformat(here.state["last_day"]) + timedelta(days=1)
    ends = datetime.combine(day, time(), ZoneInfo(ZONE))
    return ends.astimezone(UTC) + timedelta(minutes=minutes)


def _the_first(here: Installation) -> None:
    """The day's job on the 1st closes her access."""
    found = day_job(here, "people", "people_leavers", _midnight(here, 0))
    assert found == "closed 1, failed 0, back 0"
    _is_out(here)


def left(here: Installation) -> None:
    """The day's job in the last minute of the 31st, then on the 1st."""
    assert not module_choice.applied_off(), "a refused choice was kept"
    assert day_job(here, "people", "people_leavers", _midnight(here, -1)) == (
        "closed 0, failed 0, back 0"
    )
    _still_in(here)

    # broken off once her access was closed: whole, or not at all
    with planted(work, "tell_left", _broken):
        said = day_job(here, "people", "people_leavers", _midnight(here, 0))
    assert said == "closed 0, failed 1, back 0"
    _still_in(here)

    for said in ("closed 1, failed 0, back 0", "closed 0, failed 0, back 0"):
        found = day_job(here, "people", "people_leavers", _midnight(here, 0))
        assert found == said
    _is_out(here)
    officer = _back(here, OFFICER)
    shown = here.open(officer, f"{STAFF_PAGE}/{here.state['cleo']}")
    assert "Cleo Clerk" in shown.text

    # who ended it stands in the history
    (ending,) = _endings(here)
    asked = f"action={work.AUDIT_ENDED}&record_id={ending.id}"
    lines = here.open(_back(here, ADMIN), f"{HISTORY}?{asked}").text
    rows = re.findall(r"<tr\b.*?</tr>", lines, re.DOTALL)
    assert any("Mary" in row for row in rows), rows


# -- People switched off ------------------------------------------------------

#: People can't go off without its two links, nor they alone: all three.
WITHOUT_PEOPLE = frozenset(one.code for one in ADDED)


def left_on(here: Installation) -> None:
    """The choice was saved before her ending was ordered: the start leaves
    People on, and with it the link that closes her access. Only what neither
    needs goes off."""
    assert module_choice.applied_off() == {people_party.code}
    _still_in(here)


def closed_all_the_same(here: Installation) -> None:
    """In a copy, still with that choice: the 1st comes, and she is out."""
    assert module_choice.applied_off() == {people_party.code}
    _the_first(here)


def all_on_again(here: Installation) -> None:
    assert modules_page(here, frozenset()).status_code == 303


def still_waiting(here: Installation) -> None:
    """While she waits for her last day People can't be switched off, nor the
    link that closes her access alone. The page says so, and she works on."""
    assert not module_choice.applied_off(), "a module stayed off"
    for off in (WITHOUT_PEOPLE, frozenset({staff_people.code})):
        refused = modules_page(here, off)
        assert refused.status_code == 422, refused.status_code
        for code in off - {people_party.code}:
            _says(refused, f"{code} cannot be switched off yet: 1 leavers whose")
    _still_in(here)


def put_back_before(here: Installation) -> None:
    """Put back from a backup made while she waited: she signs in again like
    everybody, and the day's job ends it on the 1st."""
    client, asked = here.asked_for_the_step(CLEO)
    done = here.send(client, asked, LOGIN, code=here.code(CLEO))
    assert done.status_code == 303, done.status_code
    assert client.get(STAFF_PAGE).status_code == 200
    _keep(here, cleo=client)
    _the_first(here)


def switched_off(here: Installation) -> None:
    """She has left: nothing waits, and People may go."""
    assert modules_page(here, WITHOUT_PEOPLE).status_code == 303


def without_people(here: Installation) -> None:
    """People off: its pages are gone, everybody's account works as before, and
    the leaver stays out. Her record waits in the database."""
    assert module_choice.applied_off() == WITHOUT_PEOPLE
    for email in (OFFICER, MANAGER):
        client = _back(here, email)
        assert client.get(HOME).status_code == 200, email
        assert client.get(STAFF_PAGE).status_code == 404, email
    client, asked = here.asked_for_the_step(OFFICER)
    done = here.send(client, asked, LOGIN, code=here.code(OFFICER))
    assert done.status_code == 303, "the account went with the module"
    _is_out(here)
    assert modules_page(here, frozenset()).status_code == 303


def with_people_again(here: Installation) -> None:
    """Switched on again: the record and the ending are as they were."""
    assert not module_choice.applied_off()
    officer = _back(here, OFFICER)
    shown = here.open(officer, f"{STAFF_PAGE}/{here.state['cleo']}")
    assert "Cleo Clerk" in shown.text
    _is_out(here)


# -- a restore ------------------------------------------------------------------


def after_restore(here: Installation) -> None:
    """Put back from a backup made after she left, and not confirmed yet:
    everybody else signs in again, she stays out."""
    from dotmac_kernel.app_keys import outside_paused

    with tenant_session(here.engine, here.organisation()) as db:
        assert outside_paused(db), "nothing knows of the restore"
    for email in (ADMIN, OFFICER, SECOND, MANAGER):
        _signed_out(_back(here, email).get(STAFF_PAGE))
        client, asked = here.asked_for_the_step(email)
        done = here.send(client, asked, LOGIN, code=here.code(email))
        assert done.status_code == 303, (email, done.status_code)
        assert client.get(STAFF_PAGE).status_code == 200, email
    _is_out(here)


PHASES = {
    "company": company,
    "cleo": cleo,
    "at_once": at_once,
    "ordered": ordered,
    "left_on": left_on,
    "closed_all_the_same": closed_all_the_same,
    "all_on_again": all_on_again,
    "still_waiting": still_waiting,
    "put_back_before": put_back_before,
    "left": left,
    "switched_off": switched_off,
    "without_people": without_people,
    "with_people_again": with_people_again,
    "after_restore": after_restore,
}

#: Those that press the platform's Modules page.
PLATFORM = frozenset(
    {"ordered", "all_on_again", "still_waiting", "switched_off", "without_people"}
)

if __name__ == "__main__":
    walk("tests.scenarios.erp_people", assembly, PHASES, PLATFORM)
