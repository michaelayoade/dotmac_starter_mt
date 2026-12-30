"""Taking somebody on, standing them down, leave days and leaving: questions on
the staff list, the staff record and the suspension, over the module's own
commands."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Party, PartyPerson
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select, text

from dotmac_people import (
    ending,
    final_papers,
    handover,
    own_details,
    rota,
    service,
    work,
)
from dotmac_people.contracts import (
    CreateEmployee,
    PeopleError,
    PositionAssignmentCommand,
)
from dotmac_people.leaving import (
    ADDRESS_RECORDED,
    HIRED_HERE,
    NEW_PERSON,
    NewStaffPerson,
)
from dotmac_people.models import (
    Department,
    Designation,
    Employee,
    EmploymentType,
    PositionAssignment,
)
from dotmac_people.records import Cause, Ending, LeaveType, RotaPattern

_MOST = 500


def _guarded(run: Callable[[], Any]) -> Any:
    try:
        return run()
    except PeopleError as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    except (InvalidOperation, ValueError):
        raise ConflictError("Check what was entered.", code="blocked") from None


def _ask(
    name: str, label: str, kind: str = "text", required: bool = True, **how: Any
) -> ActionField:
    return ActionField(
        name, T(f"people.field.{name}", label), kind, required=required, **how
    )


def _named(model: Any) -> Callable[[ListContext], list[tuple[str, str]]]:
    def options(ctx: ListContext) -> list[tuple[str, str]]:
        rows = ctx.db.execute(
            select(model.id, model.name)
            .where(model.tenant_id == ctx.tenant_id, model.is_active.is_(True))
            .order_by(model.name)
            .limit(_MOST)
        ).all()
        return [(str(row[0]), row[1]) for row in rows]

    return options


HIRE_ASK = (
    # somebody already here is found by their own phone or e-mail, never picked
    # from a list of everybody; neither gets a sign-in
    _ask("contact", "Their phone or e-mail", "text", False, max_length=254),
    _ask("use_them", "Use this person", "checkbox", False, from_file=False),
    _ask("first_name", "Or somebody new: first name", "text", False, max_length=80),
    _ask("last_name", "Last name", "text", False, max_length=80),
    _ask(
        "somebody_else",
        "Somebody else with the same name",
        "checkbox",
        False,
        from_file=False,
    ),
    _ask("work_email", "Work e-mail", "email", False, max_length=254),
    _ask(
        "their_mailbox", "It is their work mailbox", "checkbox", False, from_file=False
    ),
    _ask("staff_number", "Staff number", max_length=30),
    _ask("joined_on", "Started", "date"),
    _ask(
        "in_department",
        "Department",
        "select",
        False,
        options=_named(Department),
        from_file=True,
    ),
    _ask(
        "as_title",
        "Job title",
        "select",
        False,
        options=_named(Designation),
        from_file=True,
    ),
    _ask(
        "on_terms",
        "Employment type",
        "select",
        False,
        options=_named(EmploymentType),
        from_file=True,
    ),
)

_TICKED = (True, "true", "on")


def _by_email(ctx: ListContext, contact: str) -> list[tuple[UUID, str]]:
    """Without Party only the sign-in address is known."""
    rows = ctx.db.execute(
        select(Party.id, Party.display_name)
        .join(PartyPerson, PartyPerson.party_id == Party.id)
        .where(
            Party.tenant_id == ctx.tenant_id,
            Party.is_active.is_(True),
            Party.email == contact.lower(),
        )
    )
    return [(row[0], row[1]) for row in rows]


def _ways() -> list[NewStaffPerson]:
    return [
        w for w in active_contributions(NEW_PERSON) if isinstance(w, NewStaffPerson)
    ]


def find_people(ctx: ListContext, contact: str) -> Sequence[tuple[UUID, str]]:
    """``(party id, name)`` of who is known by this phone or e-mail."""
    if not contact:
        return ()
    ways = _ways()
    find = (ways[0].find if ways else None) or _by_email
    return find(ctx, contact)


def name_rights() -> set[str]:
    """What a page that adds staff asks, so that a name can be said to whoever
    may read it."""
    given = {right for way in _ways() for right in way.asks_rights}
    return {"people.employee.read"} | given


def _may_name(ctx: ListContext, on_staff: bool) -> bool:
    """Who may read people, or who reads the staff record it is about."""
    if on_staff and ctx.can("people.employee.read"):
        return True
    return any(ctx.can(right) for way in _ways() for right in way.asks_rights)


def _on_staff(ctx: ListContext, person: UUID) -> bool:
    return (
        ctx.db.scalar(
            select(Employee.id).where(
                Employee.tenant_id == ctx.tenant_id, Employee.party_id == person
            )
        )
        is not None
    )


def _the_person(ctx: ListContext, values: Mapping[str, Any]) -> UUID:
    contact, first, last, email = (
        str(values.get(name) or "").strip()
        for name in ("contact", "first_name", "last_name", "work_email")
    )
    use = values.get("use_them") in _TICKED
    if use and not contact:
        raise PeopleError("Type their phone or e-mail.")
    if use and (first or last or email):
        raise PeopleError("Use the person, or name somebody new: not both.")
    ways = _ways()
    found = find_people(ctx, contact)
    if len(found) > 1:
        raise PeopleError("More than one person has that: type another of theirs.")
    if found:
        person, name = found[0]
        if _on_staff(ctx, person):
            if not _may_name(ctx, True):
                name = "Somebody with that phone or e-mail"
            raise PeopleError(f"{name} is already on the staff record.")
        if not use:
            said = (
                f"That is {name}."
                if _may_name(ctx, False)
                else "Somebody here has that phone or e-mail."
            )
            raise PeopleError(f"{said} Tick 'Use this person'.")
        return person
    if use:
        raise PeopleError("Nobody has that phone or e-mail: name somebody new.")
    if not (first and last):
        raise PeopleError("Say the first and last name.")
    if not ways:
        raise PeopleError("People are added elsewhere here.")
    if email and email.lower() != contact.lower():
        for owner, name in (ways[0].find or _by_email)(ctx, email):
            if _may_name(ctx, _on_staff(ctx, owner)):
                raise PeopleError(f"That work e-mail is {name}'s.")
            raise PeopleError("Somebody here has that work e-mail.")
    reach = []
    if contact:
        reach.append(("email" if "@" in contact else "phone", contact))
    if email and email.lower() != contact.lower():
        reach.append(("email", email))
    made = ways[0].make(
        ctx, first, last, tuple(reach), values.get("somebody_else") in _TICKED
    )
    if email and values.get("their_mailbox") in _TICKED:
        confirm = ways[0].confirm
        if confirm is not None:
            confirm(ctx, made, email)
    return made


def joining_list_due(key: str, joins: date, today: date) -> bool:
    """A file brings in people who already work here: the joining tasks are
    only for who starts on the day of the import or later."""
    return not key.startswith("import:") or joins >= today


def _one_at_a_time(ctx: ListContext) -> None:
    """On PostgreSQL a company's new staff members queue until each is saved. A
    person another desk is adding at this moment can't be found yet, and no
    index refuses the second: a phone or e-mail may be shared."""
    if ctx.db.get_bind().dialect.name == "postgresql":
        ctx.db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"{ctx.tenant_id}:people.new_staff_member"},
        )


def hire(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    def run() -> UUID:
        ticked = values.get("their_mailbox") in _TICKED
        if ticked and not str(values.get("work_email") or "").strip():
            # or the hired event would ask for a second mailbox
            raise ConflictError(
                "Type the work e-mail that is their mailbox.", code="blocked"
            )
        optional = {
            name: UUID(str(values[name])) if values.get(name) else None
            for name in ("in_department", "as_title", "on_terms")
        }
        _one_at_a_time(ctx)
        made = service.create_employee(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateEmployee(
                party_id=_the_person(ctx, values),
                employee_code=str(values["staff_number"]),
                date_of_joining=date.fromisoformat(str(values["joined_on"])),
                department_id=optional["in_department"],
                designation_id=optional["as_title"],
                employment_type_id=optional["on_terms"],
            ),
        )
        own_details.make_private_row(ctx.db, ctx.tenant_id, made.id)
        # a file of people who already work here asks nothing for them
        newcomer = joining_list_due(
            ctx.key, made.date_of_joining, company_day(ctx.db, ctx.tenant_id, ctx.now)
        )
        for heard in active_contributions(HIRED_HERE) if newcomer else ():
            heard.heard(  # type: ignore[attr-defined]
                ctx,
                made.id,
                str(values.get("contact") or "").strip(),
                str(values.get("work_email") or "").strip(),
                values.get("their_mailbox") in _TICKED,
            )
        if values.get("work_email") and values.get("their_mailbox") in _TICKED:
            # their mailbox was said at hiring: whoever hears of it asks now
            for told in active_contributions(ADDRESS_RECORDED):
                told.heard(ctx, made.id)  # type: ignore[attr-defined]
        if joining_list_due(
            ctx.key, made.date_of_joining, company_day(ctx.db, ctx.tenant_id, ctx.now)
        ):
            work.start_list(
                ctx.db,
                ctx.tenant_id,
                UUID(ctx.actor_id),
                made.id,
                "joining",
                made.date_of_joining,
            )
        return made.id

    return _guarded(run)


def _who(ctx: ListContext) -> dict[str, Any]:
    return {"tenant_id": ctx.tenant_id, "actor": UUID(ctx.actor_id)}


def _day_or_none(values: Mapping[str, Any], name: str) -> date | None:
    said = str(values.get(name) or "")
    return date.fromisoformat(said) if said else None


def _leaving(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    _guarded(
        lambda: work.end_employment(
            ctx.db,
            employee_id=UUID(str(record_id)),
            last_day=_day_or_none(values, "last_day"),
            how=Ending(str(values["how"])) if values.get("how") else None,
            reason=str(values.get("why") or ""),
            close_now=values.get("close_now") in _TICKED,
            did_not_start=values.get("did_not_start") in _TICKED,
            **_who(ctx),
        )
    )


def _change_ending(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    def run() -> None:
        why = str(values.get("why") or "")
        who = {**_who(ctx), "employee_id": UUID(str(record_id)), "why": why}
        if values.get("ending_change") == "take_back":
            ending.take_back(ctx.db, **who)
        else:
            ending.move(
                ctx.db,
                last_day=_day_or_none(values, "last_day"),
                close_now=values.get("close_now") in _TICKED,
                **who,
            )

    _guarded(run)


def _ending_changes(ctx: ListContext) -> list[tuple[str, str]]:
    return [("move", "Move the last day"), ("take_back", "Take the ending back")]


def _leave_days(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    amount = str(values.get("day_count") or "").strip()
    _guarded(
        lambda: work.move_days(
            ctx.db,
            employee_id=UUID(str(record_id)),
            leave_type_id=UUID(str(values["leave_kind"])),
            year=int(str(values["leave_year"])),
            days=Decimal(amount) if amount else None,
            cause=Cause(str(values["cause"])),
            note=str(values.get("note") or ""),
            **_who(ctx),
        )
    )


def _plan_shifts(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    def run() -> None:
        first, last = _day_or_none(values, "first"), _day_or_none(values, "last")
        if first is None or last is None:
            raise PeopleError("Say from when to when.")
        rota.plan_shifts(
            ctx.db,
            tenant_id=ctx.tenant_id,
            employee_id=UUID(str(record_id)),
            pattern_id=UUID(str(values["pattern"])),
            first=first,
            last=last,
        )

    _guarded(run)


def _patterns(ctx: ListContext) -> list[tuple[str, str]]:
    return _named(RotaPattern)(ctx)


def _leave_kinds(ctx: ListContext) -> list[tuple[str, str]]:
    return _named(LeaveType)(ctx)


def _endings(ctx: ListContext) -> list[tuple[str, str]]:
    return [(e.value, e.value.capitalize()) for e in Ending]


def _causes(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (c.value, c.value.capitalize())
        for c in (Cause.GRANT, Cause.BROUGHT, Cause.CORRECTION, Cause.ENDED)
    ]


def _rehire(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    def run() -> None:
        back = date.fromisoformat(str(values["back_on"]))
        work.take_on_again(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            employee_id=UUID(str(record_id)),
            back_on=back,
            may_end=ctx.can("people.employee.end"),
        )

    _guarded(run)


def _take_back_return(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    def run() -> None:
        work.take_back_return(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            employee_id=UUID(str(record_id)),
        )

    _guarded(run)


EMPLOYEE_ACTIONS = (
    action(
        "rehire",
        T("people.action.rehire", "Take on again"),
        "people.employee.change",
        _rehire,
        ask=(_ask("back_on", "Starts again", "date"),),
    ),
    action(
        "take_back_return",
        T("people.action.take_back_return", "Take back the return"),
        "people.employee.change",
        _take_back_return,
        confirm=T(
            "people.confirm.take_back_return",
            "They are not taken on again. Their joining tasks are cancelled.",
        ),
    ),
    action(
        "end_employment",
        T("people.action.end_employment", "End employment"),
        "people.employee.end",
        _leaving,
        # it warns; it never refuses
        shows=handover.still_held,
        ask=(
            _ask("last_day", "Last day", "date", False),
            _ask("how", "Kind of leaving", "select", False, options=_endings),
            _ask("why", "Reason", "textarea", False),
            _ask("close_now", "Close access now", "checkbox", False),
            _ask("did_not_start", "Did not start", "checkbox", False),
        ),
    ),
    action(
        "change_ending",
        T("people.action.change_ending", "Change or take back the ending"),
        "people.employee.end",
        _change_ending,
        shows=handover.said_at_the_change,
        ask=(
            _ask("ending_change", "Change", "select", options=_ending_changes),
            _ask("last_day", "Last day", "date", False),
            _ask("why", "Reason", "textarea"),
            _ask("close_now", "Close access now", "checkbox", False),
        ),
    ),
    action(
        "send_final_papers",
        T("people.action.send_final_papers", "Send final papers"),
        "people.employee.end",
        final_papers.send,
        # asked, so that the form stands and shows where it goes
        ask=(
            ActionField(
                "checked",
                T("people.field.checked", "The address shown is theirs"),
                "checkbox",
                required=True,
            ),
        ),
        shows=final_papers.preview,
        refusals=final_papers.REFUSALS,
    ),
    action(
        "take_back_final_papers",
        T("people.action.take_back_final_papers", "Take back final papers"),
        "people.employee.end",
        final_papers.take_back,
        confirm=T(
            "people.action.take_back_final_papers.effect",
            "The links stop working.",
        ),
        refusals=final_papers.REFUSALS,
    ),
    action(
        "plan_shifts",
        T("people.action.plan_shifts", "Plan shifts"),
        "people.rota_shift.change",
        _plan_shifts,
        ask=(
            _ask("pattern", "Shift pattern", "select", options=_patterns),
            _ask("first", "From", "date"),
            _ask("last", "To", "date"),
        ),
        # ticked on the staff list: the same pattern and days for each
        bulk=True,
        confirm=T("people.action.plan_shifts.effect", "Draft shifts are made."),
    ),
    action(
        "leave_days",
        T("people.action.leave_days", "Give or correct leave days"),
        "people.leave.grant",
        _leave_days,
        ask=(
            _ask("leave_kind", "Kind of leave", "select", options=_leave_kinds),
            _ask("leave_year", "Year", "number", value_type="integer"),
            _ask("day_count", "Days", "number", False, value_type="decimal"),
            _ask("cause", "Why", "select", options=_causes),
            _ask("note", "Note", "textarea", False),
        ),
        # ticked on the staff list: the same answers for each, days left empty
        # for each one's yearly days
        bulk=True,
        confirm=T(
            "people.action.leave_days.effect",
            "Leave days are added to each balance.",
        ),
    ),
)


def suspend(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    def run() -> UUID:
        until = values.get("until_day")
        return work.suspend(
            ctx.db,
            employee_id=UUID(str(values["employee_id"])),
            from_day=date.fromisoformat(str(values["from_day"])),
            until_day=date.fromisoformat(str(until)) if until else None,
            with_pay=str(values.get("with_pay", "")).lower() in ("1", "true", "on"),
            explanation=str(values["explanation"]),
            **_who(ctx),
        ).id

    return _guarded(run)


def _lift(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    _guarded(
        lambda: work.lift_suspension(
            ctx.db,
            suspension_id=UUID(str(record_id)),
            last_day=date.fromisoformat(str(values["last_held_day"])),
            reason=str(values.get("why_lifted") or ""),
            **_who(ctx),
        )
    )


SUSPENSION_ACTIONS = (
    action(
        "lift",
        T("people.action.lift", "Lift"),
        "people.suspension.change",
        _lift,
        ask=(
            _ask("last_held_day", "Last day it holds", "date"),
            _ask("why_lifted", "Why lifted", "text"),
        ),
    ),
)


# ── who holds a position ────────────────────────────────────────────────────


def _staff(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        select(Employee.id, Employee.employee_name)
        .where(Employee.tenant_id == ctx.tenant_id)
        .order_by(Employee.employee_name)
        .limit(_MOST)
    ).all()
    return [(str(row[0]), row[1]) for row in rows]


def hold(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    return _guarded(
        lambda: service.assign_position(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=PositionAssignmentCommand(
                employee_id=values["employee_id"],
                position_id=values["position_id"],
                assignment_type=values["assignment_type"],
                start_date=values["start_date"],
                end_date=values.get("end_date"),
            ),
        ).id
    )


def _end_holding(ctx: ListContext, record_id: UUID | str, values: Any) -> None:
    def run() -> None:
        last = date.fromisoformat(str(values["last_held"]))
        held = ctx.db.get(PositionAssignment, UUID(str(record_id)))
        if held is not None and held.end_date is not None and last > held.end_date:
            # A later end could overlap the next holder; make a new one instead.
            raise ConflictError("It ends earlier than that.", code="blocked")
        service.end_assignment(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            assignment_id=UUID(str(record_id)),
            end_date=last,
        )

    _guarded(run)


HOLD_ACTIONS = (
    action(
        "end",
        T("people.action.end_holding", "End"),
        "people.position_assignment.change",
        _end_holding,
        ask=(_ask("last_held", "Last day", "date"),),
    ),
)
