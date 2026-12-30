"""Grievances: who may know of one, and what is done with one.

One rule, on every road (:func:`hidden_from`): a Super administrator; or a
handler who was given this one, is not shut out of it, did not raise it, and
only once it was sent. The writer sees their own by their own road. What is
not known to a viewer is not listed, counted or named to them.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any, Final, Literal
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import access_holds, person_now, role_rights
from dotmac_kernel.datasets import STAFF, Viewer
from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import OwnDetail
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.notice_road import raise_notice
from dotmac_kernel.records import Entry
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy.orm import Session

from dotmac_people import grievance_notices as notices
from dotmac_people import work
from dotmac_people.models import Designation, Employee
from dotmac_people.records import Grievance, GrievancePerson
from dotmac_people.settings import GRIEVANCE_MATTERS
from dotmac_people.still_here import still_employed

HANDLE: Final = "people.grievance.handle"
_UNSENT: Final = ("draft", "removed")
_OPEN: Final = ("raised", "being_handled")
_READ: Final = "reader"
_SHUT: Final = "shut"
#: Somebody it is about who took a step on it because nobody else could.
_ALONE: Final = "alone"
#: Somebody it is about who passed it on, to everybody who may handle it.
_PASSED: Final = "passed"
_EVERYBODY: Final = "everybody"
_STAFF_LIST: Final = "people.employee.read"
_NOBODY: Final = "none"


def _refused(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


# ── who may know of one ──────────────────────────────────────────────────────


def hidden_from(viewer: Viewer) -> Any:
    """``barred=``: the grievances this member of staff may know of."""
    return known_to(
        viewer,
        Grievance,
        GrievancePerson,
        GrievancePerson.grievance_id,
        HANDLE,
    )


def known_to(
    viewer: Viewer, record: Any, people: Any, record_of: Any, handle: str
) -> Any:
    """The rule of a private case (grievances, appeals): the rows of ``record``
    this member of staff may know of, by its table of readers and shut people.
    No right lifts it; only the Super administrator role itself does."""
    every = sa.exists(
        sa.select(PartyRoleGrant.id)
        .join(
            Role,
            sa.and_(
                Role.tenant_id == PartyRoleGrant.tenant_id,
                Role.id == PartyRoleGrant.role_id,
            ),
        )
        .where(
            PartyRoleGrant.tenant_id == record.tenant_id,
            PartyRoleGrant.party_id == viewer.person_id,
            Role.slug == role_rights.SUPER_ROLE,
        )
    ).correlate(record)
    if not viewer.holds(handle):
        return every
    mine = sa.select(Employee.id).where(Employee.party_id == viewer.person_id)

    def named_as(role: str) -> Any:
        return sa.exists(
            sa.select(people.id).where(
                people.tenant_id == record.tenant_id,
                record_of == record.id,
                people.role == role,
                people.employee_id.in_(mine),
            )
        ).correlate(record)

    return sa.or_(
        every,
        sa.and_(
            record.status.not_in(_UNSENT),
            named_as(_READ),
            ~named_as(_SHUT),
            record.employee_id.not_in(mine),
        ),
    )


def _people(db: Session, case: Any, role: str) -> dict[UUID, GrievancePerson]:
    return {
        row.employee_id: row
        for row in db.scalars(
            sa.select(GrievancePerson).where(
                GrievancePerson.tenant_id == case.tenant_id,
                GrievancePerson.grievance_id == case.id,
                GrievancePerson.role == role,
            )
        )
    }


def _add(
    db: Session, case: Any, employee_id: UUID, role: str, why: str, by: UUID
) -> None:
    if employee_id in _people(db, case, role):
        return
    db.add(
        GrievancePerson(
            id=uuid4(),
            tenant_id=case.tenant_id,
            grievance_id=case.id,
            employee_id=employee_id,
            role=role,
            why=why,
            added_by_party_id=by,
        )
    )
    db.flush()


def _supers(db: Session, tenant_id: UUID) -> list[Party]:
    ids = role_rights.super_administrators(db, tenant_id)
    return list(
        db.scalars(
            sa.select(Party)
            .where(Party.tenant_id == tenant_id, Party.id.in_(ids))
            .order_by(Party.display_name, Party.id)
        )
    )


def handlers(db: Session, tenant_id: UUID, right: str = HANDLE) -> list[Employee]:
    """Who handles such a case at this moment: active, holding both the handle
    right and the read right the page asks, through a role, with a staff
    record. Super administrators are said apart."""
    above = role_rights.super_administrators(db, tenant_id)
    read = f"{right.rsplit('.', 1)[0]}.read"
    ids = [
        person.id
        for person in person_now.holders(db, tenant_id, right)
        if person.id not in above and read in person.permissions
    ]
    return list(
        db.scalars(
            sa.select(Employee)
            .where(Employee.tenant_id == tenant_id, Employee.party_id.in_(ids))
            .order_by(Employee.employee_name, Employee.id)
        )
    )


def _named(db: Session, case: Any, person: Employee) -> bool:
    """The typed words are their name or their sign-in address, exactly."""
    typed = " ".join((case.about_words or "").split()).casefold()
    if not typed:
        return False
    party = db.get(Party, person.party_id)
    said = (person.employee_name, party.email if party else None)
    return any(typed == " ".join((s or "").split()).casefold() for s in said if s)


def _would_read(db: Session, case: Any) -> list[Employee]:
    """The handlers who would read it if it were sent now."""
    shut = _people(db, case, _SHUT)
    return [
        person
        for person in handlers(db, case.tenant_id)
        if person.id != case.employee_id
        and person.id not in shut
        and not _named(db, case, person)
    ]


def _readers_now(db: Session, case: Any) -> list[Employee]:
    readers, shut = _people(db, case, _READ), _people(db, case, _SHUT)
    return [
        person
        for person in handlers(db, case.tenant_id)
        if person.id in readers
        and person.id not in shut
        and person.id != case.employee_id
    ]


# ── somebody it is about, who has every right ────────────────────────────────


def _about(db: Session, case: Any, person: Employee) -> bool:
    return person.id in _people(db, case, _SHUT) or _named(db, case, person)


def _above_staff(db: Session, case: Any) -> list[tuple[Party, Employee | None]]:
    return [
        (party, work.staff_of(db, case.tenant_id, party.id))
        for party in _supers(db, case.tenant_id)
    ]


def _about_above(db: Session, case: Any) -> list[Employee]:
    return [
        mine
        for _, mine in _above_staff(db, case)
        if mine is not None and _about(db, case, mine)
    ]


def _free_above(db: Session, case: Any) -> list[Party]:
    """Super administrators who can act now (no leave or suspension) and
    neither raised it nor are who it is about."""
    return [
        party
        for party, mine in _above_staff(db, case)
        if access_holds.current(db, case.tenant_id, party.id) is None
        and (
            mine is None or (mine.id != case.employee_id and not _about(db, case, mine))
        )
    ]


def _another_can(db: Session, case: Any) -> bool:
    """Whether a handler or a Super administrator it is not about can act, at
    once or once it is given to them."""
    return bool(_would_read(db, case) or _free_above(db, case))


def _about_sentence(db: Session, case: Any) -> str:
    about = _about_above(db, case)
    if not about:
        return ""
    names = _names(about, "employee_name")
    if _another_can(db, case):
        return (
            "It is about them: they can read it, and don't handle it while "
            f"somebody else can: {names}."
        )
    return (
        "It is about them and nobody else can handle it, so they may decide "
        f"it, and you are told: {names}."
    )


# ── who the writer may tick ──────────────────────────────────────────────────


def _offered(db: Session, case: Any) -> list[Employee]:
    """The colleagues the writer may tick as who it is about. Handlers and
    Super administrators are named to them on this page already; all active
    staff only where they may read the staff list."""
    writer = db.get(Employee, case.employee_id)
    seen = (
        None
        if writer is None
        else person_now.person_now(db, case.tenant_id, writer.party_id, STAFF)
    )
    if seen is not None and (seen.all_permissions or _STAFF_LIST in seen.permissions):
        found = list(
            db.scalars(
                sa.select(Employee)
                .where(
                    Employee.tenant_id == case.tenant_id,
                    still_employed(work.day_of(db, case.tenant_id)),
                )
                .order_by(Employee.employee_name, Employee.id)
            )
        )
    else:
        found = handlers(db, case.tenant_id)
        held = {p.id for p in found}
        found += [
            mine
            for _, mine in _above_staff(db, case)
            if mine is not None and mine.id not in held
        ]
    # who the writer has ticked on this case stays there, whatever became of them
    held = {p.id for p in found}
    found += db.scalars(
        sa.select(Employee).where(
            Employee.tenant_id == case.tenant_id,
            Employee.id.in_(
                sa.select(GrievancePerson.employee_id).where(
                    GrievancePerson.tenant_id == case.tenant_id,
                    GrievancePerson.grievance_id == case.id,
                    GrievancePerson.role == _SHUT,
                    GrievancePerson.why == "ticked",
                )
            ),
            Employee.id.not_in(held),
        )
    ).all()
    return [person for person in found if person.id != case.employee_id]


def _label(db: Session, case: Any, person: Employee) -> str:
    title = (
        None
        if person.designation_id is None
        else db.get(Designation, person.designation_id)
    )
    words = person.employee_name or ""
    if title is not None:
        words = f"{words}, {title.name}"
    if role_rights.has_super_role(db, case.tenant_id, person.party_id):
        words = f"{words} (has every right and can still read it)"
    return words


def _typed_unknown(db: Session, case: Any) -> str:
    """Said before sending; matched only against those the writer may tick, so
    it tells nothing they could not see."""
    if not (case.about_words or "").strip():
        return ""
    if any(_named(db, case, person) for person in _offered(db, case)):
        return ""
    return (
        "The name you typed matches nobody you can tick, so it shuts nobody out "
        "by itself: tick them if they are listed, or a handler links them."
    )


def _names(people: list[Any], attribute: str) -> str:
    return ", ".join(getattr(p, attribute) or "" for p in people) or "nobody"


def _who_words(db: Session, case: Any, read: list[Employee]) -> str:
    above = _supers(db, case.tenant_id)
    words = (
        f"Handlers: {_names(read, 'employee_name')}. These people have every "
        f"right and can read this case: {_names(above, 'display_name')}."
    )
    said = (words, _about_sentence(db, case), _typed_unknown(db, case))
    return " ".join(part for part in said if part)


def _mark(words: str) -> str:
    return sha256(words.encode()).hexdigest()[:32]


def _case(ctx: ListContext, record_id: UUID) -> Any:
    case = ctx.db.get(Grievance, record_id)
    return case if case is not None and case.tenant_id == ctx.tenant_id else None


def _writes(db: Session, case: Any, actor: UUID) -> bool:
    mine = work.staff_of(db, case.tenant_id, actor)
    return mine is not None and mine.id == case.employee_id


def _may_handle(db: Session, case: Any, actor: UUID) -> bool:
    """The rule of :func:`hidden_from`, asked again before anything is done or
    a list of colleagues is offered."""
    if role_rights.is_super_administrator(db, case.tenant_id, actor):
        return True
    if case.status in _UNSENT:
        return False
    return any(p.party_id == actor for p in _readers_now(db, case))


def _actor(ctx: ListContext) -> UUID:
    return UUID(ctx.actor_id)


# ── what the questions offer ─────────────────────────────────────────────────


def about_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    case = _case(ctx, record_id)
    if case is None or not _writes(ctx.db, case, _actor(ctx)):
        return []
    return [Suggestion(_NOBODY, "None of them")] + [
        Suggestion(str(person.id), _label(ctx.db, case, person))
        for person in _offered(ctx.db, case)
    ]


def send_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    """One choice that names who will read it. Its value is a mark of those
    names: where they changed since the page was drawn, it is refused."""
    case = _case(ctx, record_id)
    if case is None or not _writes(ctx.db, case, _actor(ctx)):
        return []
    read = _would_read(ctx.db, case)
    if not read and not _supers(ctx.db, ctx.tenant_id):
        return []
    words = _who_words(ctx.db, case, read)
    return [Suggestion(_mark(words), words)]


def give_choices(ctx: ListContext, record_id: UUID) -> list[Suggestion]:
    case = _case(ctx, record_id)
    if (
        case is None
        or not _may_handle(ctx.db, case, _actor(ctx))
        or _may_not_give(ctx.db, case, _actor(ctx))
    ):
        return []
    if _is_about_actor(ctx.db, case, _actor(ctx)):
        # they choose nobody: it goes to all, or to none
        eligible = _would_read(ctx.db, case)
        if not eligible:
            return []
        words = f"Everybody who may handle it now: {_names(eligible, 'employee_name')}"
        return [Suggestion(_EVERYBODY, words)]
    readers, shut = _people(ctx.db, case, _READ), _people(ctx.db, case, _SHUT)
    return [
        Suggestion(str(person.id), person.employee_name)
        for person in handlers(ctx.db, ctx.tenant_id)
        if person.id not in readers
        and person.id not in shut
        and person.id != case.employee_id
        and not _named(ctx.db, case, person)
    ]


# ── making one ───────────────────────────────────────────────────────────────


def matters(db: Session, tenant_id: UUID) -> list[str]:
    said = str(resolve(db, GRIEVANCE_MATTERS, tenant_id=tenant_id) or "")
    return [m.strip()[:120] for m in said.split(";") if m.strip()]


def own_matters(ctx: ListContext) -> tuple[tuple[str, str], ...]:
    return tuple((m, m) for m in matters(ctx.db, ctx.tenant_id))


def _made(
    ctx: ListContext,
    record_id: UUID,
    values: Mapping[str, Any],
    employee_id: UUID,
    *,
    status: Literal["draft", "raised"] = "draft",
    sent_at: datetime | None = None,
    entered_why: str | None = None,
) -> Any:
    matter = str(values.get("matter") or "").strip()
    if matter not in matters(ctx.db, ctx.tenant_id):
        raise _refused("Choose the matter from the list.")
    happened = str(values.get("happened") or "").strip()
    if not happened:
        raise _refused("Say what happened.")
    case = Grievance(
        id=record_id,
        tenant_id=ctx.tenant_id,
        employee_id=employee_id,
        matter=matter,
        about_words=str(values.get("about_words") or "").strip() or None,
        happened=happened,
        status="raised" if status == "raised" else "draft",
        sent_at=sent_at,
        entered_why=entered_why,
    )
    ctx.db.add(case)
    ctx.db.flush()
    return case


def new_own(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """The person's own: a draft that only they (and every right) read."""
    _made(ctx, record_id, values, UUID(str(values["employee_id"])))
    return record_id


def enter_for(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A handler writes it down for somebody who is suspended and can't, with a
    reason. It is read by that handler alone until they give it on, after
    linking whom it is about."""
    employee = ctx.db.get(Employee, UUID(str(values["employee_id"])))
    if employee is None or employee.tenant_id != ctx.tenant_id:
        raise _refused("The person is not there.")
    mine = work.staff_of(ctx.db, ctx.tenant_id, _actor(ctx))
    handles = mine is not None and any(
        p.id == mine.id for p in handlers(ctx.db, ctx.tenant_id)
    )
    above = role_rights.is_super_administrator(ctx.db, ctx.tenant_id, _actor(ctx))
    if not (handles or above):
        raise _refused("Only a handler enters a grievance for somebody.")
    if mine is not None and mine.id == employee.id:
        raise _refused("Write your own from My grievances.")
    if access_holds.current(ctx.db, ctx.tenant_id, employee.party_id) is None:
        raise _refused("A person who can sign in raises their own.")
    why = str(values.get("why_entered") or "").strip()
    if not why:
        raise _refused("Say why you enter it for them.")
    case = _made(
        ctx,
        record_id,
        values,
        employee.id,
        status="raised",
        sent_at=ctx.now,
        entered_why=why,
    )
    if mine is not None:
        _add(ctx.db, case, mine.id, _READ, "", _actor(ctx))
    ctx.db.flush()
    _tell_person(ctx.db, case, "received", ctx.now)
    return record_id


def not_by_staff(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    """The writer's words are changed by their writer, on their own road."""
    raise _refused("Only the person who wrote it changes it.")


# ── what each action does ────────────────────────────────────────────────────


def _mine(db: Session, case: Any, actor: UUID) -> None:
    if not _writes(db, case, actor):
        raise _refused("Only the person who raised it does that.")


def _theirs_to_handle(db: Session, case: Any, actor: UUID) -> None:
    if not _may_handle(db, case, actor):
        raise _refused("The record is not there.")
    if _writes(db, case, actor):
        raise _refused("Nobody handles their own grievance.")
    mine = work.staff_of(db, case.tenant_id, actor)
    # only a Super administrator comes this far on a case about themself
    if mine is not None and _about(db, case, mine):
        if _another_can(db, case):
            raise _refused("It is about you: somebody else handles it.")
        _alone(db, case, mine, actor)


def _alone(db: Session, case: Any, mine: Employee, actor: UUID) -> None:
    """Recorded on the case, and its writer has news of it."""
    if mine.id in _people(db, case, _ALONE):
        return
    _add(db, case, mine.id, _ALONE, "", actor)
    _tell_person(db, case, "alone", datetime.now(UTC))


def _is_about_actor(db: Session, case: Any, actor: UUID) -> bool:
    mine = work.staff_of(db, case.tenant_id, actor)
    return mine is not None and _about(db, case, mine)


def _may_not_give(db: Session, case: Any, actor: UUID) -> bool:
    """Somebody it is about hands it on only when nobody else can."""
    if not _is_about_actor(db, case, actor):
        return False
    return bool(_readers_now(db, case) or _free_above(db, case))


def say_about(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _mine(db, case, actor)
    chosen = [v for v in value.values.get("about") or () if v != _NOBODY]
    offered = {str(p.id): p.id for p in _offered(db, case)}
    if unknown := [v for v in chosen if v not in offered]:
        raise _refused(f"{len(unknown)} of those can no longer be ticked.")
    db.execute(
        sa.delete(GrievancePerson).where(
            GrievancePerson.tenant_id == case.tenant_id,
            GrievancePerson.grievance_id == case.id,
            GrievancePerson.role == _SHUT,
            GrievancePerson.why == "ticked",
        )
    )
    for chosen_id in chosen:
        _add(db, case, offered[chosen_id], _SHUT, "ticked", actor)


def send(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _mine(db, case, actor)
    read = _would_read(db, case)
    if not read and not _supers(db, case.tenant_id):
        raise _refused(
            "Nobody is left who may read it: every person who handles grievances "
            "is one you said it is about, and there is no Super administrator."
        )
    if value.values.get("to") != _mark(_who_words(db, case, read)):
        raise _refused("Who can read it has changed. Look again and send.")
    for person in [
        *handlers(db, case.tenant_id),
        *(mine for _, mine in _above_staff(db, case) if mine is not None),
    ]:
        if _named(db, case, person):
            _add(db, case, person.id, _SHUT, "named", actor)
    for person in read:
        _add(db, case, person.id, _READ, "", actor)
    case.sent_at = datetime.now(UTC)
    _tell_handlers(db, case, read, case.sent_at)
    if not read:
        _tell_unread(db, case, case.sent_at)


def _nothing_but_mine(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _mine(db, case, actor)


def take(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    _tell_person(db, case, "handled", datetime.now(UTC))


def link_person(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    person = db.get(Employee, UUID(str(value.values.get("person"))))
    if person is None or person.tenant_id != case.tenant_id:
        raise _refused("The person is not there.")
    _add(db, case, person.id, _SHUT, "linked", actor)
    if not _readers_now(db, case):
        _tell_unread(db, case, datetime.now(UTC))


def give(db: Session, case: Any, value: Any, actor: UUID) -> None:
    if not _may_handle(db, case, actor) or _writes(db, case, actor):
        raise _refused("The record is not there.")
    if _may_not_give(db, case, actor):
        raise _refused("It is about you: somebody else handles it.")
    chosen = str(value.values.get("handler") or "")
    mine = work.staff_of(db, case.tenant_id, actor)
    if mine is not None and _about(db, case, mine):
        _pass_on(db, case, mine, chosen, actor)
        return
    person = next(
        (p for p in handlers(db, case.tenant_id) if str(p.id) == chosen), None
    )
    if (
        person is None
        or person.id == case.employee_id
        or person.id in _people(db, case, _SHUT)
        or _named(db, case, person)
    ):
        raise _refused("They can't be given this one.")
    _add(db, case, person.id, _READ, "", actor)
    _tell_handlers(db, case, [person], datetime.now(UTC))


def _pass_on(db: Session, case: Any, mine: Employee, chosen: str, actor: UUID) -> None:
    """To everybody who may handle it now, never one of their choosing; on the
    case, and the writer has news of it."""
    eligible = _would_read(db, case)
    if chosen != _EVERYBODY or not eligible:
        raise _refused("It is about you: it goes to everybody or to nobody.")
    for person in eligible:
        _add(db, case, person.id, _READ, "", actor)
    _add(db, case, mine.id, _PASSED, "", actor)
    now = datetime.now(UTC)
    _tell_handlers(db, case, eligible, now)
    _tell_person(db, case, "passed", now)


def _append(db: Session, case: Any, actor: UUID, words: str) -> None:
    party = db.get(Party, actor)
    name = party.display_name if party else ""
    line = (
        f"{company_day(db, case.tenant_id, datetime.now(UTC)):%Y-%m-%d} {name}: {words}"
    )
    held = f"{case.notes}\n{line}" if case.notes else line
    if len(held) > 20000:
        raise _refused("The notes are full.")
    case.notes = held


def note(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    words = str(value.values.get("note") or "").strip()
    if not words:
        raise _refused("Write the note.")
    _append(db, case, actor, words)


def decide(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    words = str(value.values.get("outcome") or "").strip()
    if not words:
        raise _refused("Write the decision.")
    case.decision, case.decided_at = words, datetime.now(UTC)
    _tell_person(db, case, "decided", case.decided_at)


def close(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)


def reopen(db: Session, case: Any, value: Any, actor: UUID) -> None:
    _theirs_to_handle(db, case, actor)
    _tell_person(db, case, "reopened", datetime.now(UTC))


OWN_RULES: Final = {
    "say_about": say_about,
    "send": send,
    "remove": _nothing_but_mine,
    "restore": _nothing_but_mine,
    "take_back": _nothing_but_mine,
}
STAFF_RULES: Final = {
    "take": take,
    "link_person": link_person,
    "give": give,
    "note": note,
    "decide": decide,
    "close": close,
    "reopen": reopen,
}


# ── messages: none says anything of the case ─────────────────────────────────


def _tell(
    db: Session, case: Any, code: str, who: str, to: list[UUID], key: str, now: datetime
) -> None:
    if not to:
        return
    raise_notice(
        db,
        case.tenant_id,
        code,
        # the record's id stands in the key: who may not know the record is
        # not shown the message
        key=f"{code}:{case.id}:{key}",
        values={"day": company_day(db, case.tenant_id, now).isoformat()},
        audiences={who: to},
        now=now,
    )


def _tell_person(db: Session, case: Any, step: str, now: datetime) -> None:
    person = db.get(Employee, case.employee_id)
    if person is not None:
        _tell(
            db,
            case,
            notices.UPDATE.code,
            "person",
            [person.party_id],
            f"{step}:{now.isoformat()}",
            now,
        )


def _tell_handlers(
    db: Session, case: Any, people: list[Employee], now: datetime
) -> None:
    for person in people:
        _tell(
            db,
            case,
            notices.WAITING.code,
            "handler",
            [person.party_id],
            str(person.id),
            now,
        )


def _tell_unread(db: Session, case: Any, now: datetime) -> None:
    for party in _supers(db, case.tenant_id):
        _tell(
            db,
            case,
            notices.UNREAD.code,
            "administrator",
            [party.id],
            str(party.id),
            now,
        )


def tell_unread(db: Session, tenant_id: UUID, now: datetime) -> None:
    """Open cases no active handler may read are told to the Super
    administrators (once each)."""
    for case in db.scalars(
        sa.select(Grievance).where(
            Grievance.tenant_id == tenant_id, Grievance.status.in_(_OPEN)
        )
    ):
        if not _readers_now(db, case):
            _tell_unread(db, case, now)


# ── what the pages say ───────────────────────────────────────────────────────


def own_record(ctx: ListContext, record_id: UUID) -> OwnDetail:
    """By name, who can read it: what would happen on sending, then what is."""
    case = _case(ctx, record_id)
    if case is None or not _writes(ctx.db, case, _actor(ctx)):
        return OwnDetail()
    db = ctx.db
    above = (
        "Have every right and can read it",
        _names(_supers(db, ctx.tenant_id), "display_name"),
    )
    shut = _people(db, case, _SHUT)
    ticked = [
        p
        for p in (db.get(Employee, i) for i, r in shut.items() if r.why == "ticked")
        if p is not None
        # given that role since: they read it, and are named above
        and not role_rights.has_super_role(db, ctx.tenant_id, p.party_id)
    ]
    if case.status in _UNSENT:
        figures = [
            (
                "Not sent",
                "Nobody who handles grievances sees this until you send it. A "
                "Super administrator can.",
            ),
            (
                "Handlers who will read it",
                _names(_would_read(db, case), "employee_name"),
            ),
            above,
        ]
    else:
        figures = [
            (
                "Handlers who can read it",
                _names(_readers_now(db, case), "employee_name"),
            ),
            above,
        ]
    if ticked:
        figures.append(("Never see it", _names(ticked, "employee_name")))
    if about := _about_sentence(db, case):
        figures.append(("Somebody with every right", about))
    passed = [db.get(Employee, i) for i in _people(db, case, _PASSED)]
    if passed:
        figures.append(
            (
                "Passed on by somebody it is about, to everybody who may handle it",
                _names([p for p in passed if p], "employee_name"),
            )
        )
    alone = [db.get(Employee, i) for i in _people(db, case, _ALONE)]
    if alone:
        figures.append(
            (
                "Handled by somebody it is about, as nobody else could",
                _names([p for p in alone if p], "employee_name"),
            )
        )
    return OwnDetail(figures=tuple(figures))


def people_of(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """Who was given it and who is shut out, on the record's page."""
    case = _case(ctx, UUID(record_id))
    if case is None or not _may_handle(ctx.db, case, _actor(ctx)):
        return []
    rows = ctx.db.scalars(
        sa.select(GrievancePerson)
        .where(
            GrievancePerson.tenant_id == ctx.tenant_id,
            GrievancePerson.grievance_id == case.id,
        )
        .order_by(GrievancePerson.added_at, GrievancePerson.id)
        .limit(limit)
        .offset(offset)
    ).all()
    out = []
    for row in rows:
        person = ctx.db.get(Employee, row.employee_id)
        if row.role == _PASSED:
            words = "Passed it on to everybody who may handle it: it is about them"
        elif row.role == _ALONE:
            words = "Took a step on it though it is about them: nobody else could"
        elif row.role == _READ:
            words = "Given to them"
        elif person is not None and role_rights.has_super_role(
            ctx.db, ctx.tenant_id, person.party_id
        ):
            words = "It is about them; they can read it"
        else:
            words = "Shut out"
        out.append(
            Entry(
                str(row.id),
                row.added_at,
                "",
                f"{person.employee_name if person else ''}: {words}",
            )
        )
    return out
