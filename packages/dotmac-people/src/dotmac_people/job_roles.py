"""The roles that go with a job, proposed when somebody joins.

A proposal only: nobody has a sign-in or a role until a person with the right
confirms, and giving a role keeps every check it has elsewhere. Closing on the
last day is the leaver road, not here."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from types import SimpleNamespace
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError, DomainError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.message_texts import MessageText
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.notice_road import NoticeDeclaration, raise_notice
from dotmac_kernel.record_kind import action
from dotmac_kernel.records import EntriesSection, Entry
from dotmac_kernel.role_rights import active_with, is_super_administrator
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_people import work
from dotmac_people.leaving import SIGN_IN_ROADS, SignInRoad, signs_in
from dotmac_people.models import Employee
from dotmac_people.records import JobRole, RoleConfirmation
from dotmac_people.settings import ROLES_BEFORE_START
from dotmac_people.still_here import is_gone

#: Giving a role asks this wherever it is done.
RIGHT: Final = "access_admin.grants.manage"


def _road() -> SignInRoad | None:
    return next(
        (
            road
            for road in active_contributions(SIGN_IN_ROADS)
            if road.roles and road.held and road.give and road.invite
        ),
        None,
    )


def role_options(ctx: ListContext) -> list[tuple[str, str]]:
    road = _road()
    if road is None or road.roles is None:
        return []
    return list(road.roles(ctx.db, ctx.tenant_id))


ASK: Final = (
    ActionField(
        "role_code",
        T("people.field.role_code", "Role"),
        "select",
        required=True,
        options=role_options,
    ),
)


def add(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    role = str(values["role_code"])
    if role not in {code for code, _ in role_options(ctx)}:
        raise ConflictError("There is no such role to propose.", code="blocked")
    ctx.db.add(
        JobRole(
            id=record_id,
            tenant_id=ctx.tenant_id,
            designation_id=UUID(str(values["designation_id"])),
            role=role,
        )
    )
    ctx.db.flush()
    return record_id


def _standing(day: date) -> Any:
    """Not ended, or ending on a day still to come."""
    return or_(JobRole.ended_on.is_(None), JobRole.ended_on > day)


def left_over(
    ctx: ListContext, road: SignInRoad, employee: Employee
) -> list[tuple[str, str]]:
    """Roles held that go with another job title and not with this one. Said
    only: taking a role away stays a person's act."""
    if road.roles is None or road.held is None:
        return []
    named: set[str] = set()
    current: set[str] = set()
    for title, role in ctx.db.execute(
        select(JobRole.designation_id, JobRole.role).where(
            JobRole.tenant_id == ctx.tenant_id,
            _standing(work.day_of(ctx.db, ctx.tenant_id)),
        )
    ):
        named.add(role)
        if title == employee.designation_id:
            current.add(role)
    held = road.held(ctx.db, ctx.tenant_id, employee.party_id)
    return [
        (code, name)
        for code, name in road.roles(ctx.db, ctx.tenant_id)
        if code in held and code in named - current
    ]


def to_give(
    ctx: ListContext, road: SignInRoad, employee: Employee
) -> list[tuple[str, str]]:
    """``(role, name)`` of the job's roles this person does not hold."""
    if employee.designation_id is None or road.roles is None or road.held is None:
        return []
    wanted = set(
        ctx.db.scalars(
            select(JobRole.role).where(
                JobRole.tenant_id == ctx.tenant_id,
                JobRole.designation_id == employee.designation_id,
                _standing(work.day_of(ctx.db, ctx.tenant_id)),
            )
        )
    )
    held = road.held(ctx.db, ctx.tenant_id, employee.party_id)
    return [
        (code, name)
        for code, name in road.roles(ctx.db, ctx.tenant_id)
        if code in wanted and code not in held
    ]


def _later(ctx: ListContext, employee: Employee) -> date | None:
    """The start day, when it is to come and roles wait for it."""
    start = employee.date_of_joining
    if start is None or start <= work.day_of(ctx.db, ctx.tenant_id):
        return None
    if resolve(ctx.db, ROLES_BEFORE_START, tenant_id=ctx.tenant_id):
        return None
    return start


def _open(tenant_id: UUID) -> Any:
    return select(RoleConfirmation).where(
        RoleConfirmation.tenant_id == tenant_id,
        RoleConfirmation.given_on.is_(None),
        RoleConfirmation.withdrawn_on.is_(None),
        RoleConfirmation.not_given.is_(None),
    )


def _confirmed(ctx: ListContext, employee_id: UUID) -> set[str]:
    query = _open(ctx.tenant_id).where(RoleConfirmation.employee_id == employee_id)
    return {row.role for row in ctx.db.scalars(query)}


def _waiting(
    ctx: ListContext, road: SignInRoad, employee: Employee
) -> list[tuple[str, str]]:
    """Proposed roles nobody has confirmed yet."""
    confirmed = _confirmed(ctx, employee.id)
    return [
        (code, name)
        for code, name in to_give(ctx, road, employee)
        if code not in confirmed
    ]


NOT_GIVEN: Final = NoticeDeclaration(
    code="people.role_not_given",
    label="A confirmed role was not given",
    variables=("name", "role"),
    audiences=("person",),
    outside=(),
    sample={"name": "A. Person", "role": "Buyer"},
)
NOT_GIVEN_TEXT: Final = MessageText(
    NOT_GIVEN.code,
    "A confirmed role was not given: {role}",
    "The role {role} was confirmed for {name} and not given. "
    "The reason is on their page.",
)


def _not_given(db: Session, row: Any, employee: Any, why: str, now: datetime) -> None:
    """Says why, and tells who confirmed and whoever may give roles."""
    row.not_given = why[:200]
    person = None if employee is None else db.get(Party, employee.party_id)
    raise_notice(
        db,
        row.tenant_id,
        NOT_GIVEN.code,
        key=f"{NOT_GIVEN.code}:{row.id}",
        values={
            "name": "a leaver" if person is None else person.display_name,
            "role": row.role,
        },
        audiences={
            "person": sorted(active_with(db, row.tenant_id, RIGHT) | {row.confirmed_by})
        },
        now=now,
    )


def give_confirmed(db: Session, tenant_id: UUID, now: datetime) -> None:
    """On the start day: each confirmed role, as who confirmed it, with every
    check made again. What can no longer be given says why and is left."""
    road = _road()
    if road is None or road.give is None:
        return
    tenant = db.get(Tenant, tenant_id)
    for row in db.scalars(_open(tenant_id).with_for_update()):
        employee = db.get(Employee, row.employee_id)
        if tenant is None or employee is None or is_gone(db, employee):
            _not_given(db, row, employee, "They are not on the staff.", now)
            continue
        if employee.date_of_joining > company_day(db, tenant_id, now):
            continue
        confirmer = db.get(Party, row.confirmed_by)
        if (
            confirmer is None
            or not confirmer.is_active
            or not authorize_party(db, tenant=tenant, party=confirmer, code=RIGHT)
        ):
            _not_given(
                db, row, employee, "Who confirmed may no longer give roles.", now
            )
            continue
        ctx: Any = SimpleNamespace(
            db=db, tenant_id=tenant_id, actor_id=str(confirmer.id), now=now
        )
        held = road.held(db, tenant_id, employee.party_id) if road.held else ()
        if row.role in held:
            row.given_on = company_day(db, tenant_id, now)
        elif row.role not in {code for code, _ in to_give(ctx, road, employee)}:
            _not_given(db, row, employee, "The job no longer proposes it.", now)
        else:
            try:
                with conflict_savepoint(db):
                    road.give(ctx, employee.party_id, [row.role])
            except DomainError as exc:
                _not_given(db, row, employee, str(exc), now)
            else:
                row.given_on = company_day(db, tenant_id, now)
    db.flush()


def take_back(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    rows = list(
        ctx.db.scalars(
            _open(ctx.tenant_id)
            .where(RoleConfirmation.employee_id == UUID(str(record_id)))
            .with_for_update()
        )
    )
    if not rows:
        raise ConflictError("Nothing is confirmed ahead.", code="blocked")
    for row in rows:
        row.withdrawn_on = work.day_of(ctx.db, ctx.tenant_id)
    ctx.db.flush()


def _proposal(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    road = _road()
    employee = ctx.db.get(Employee, UUID(record_id))
    if (
        road is None
        or employee is None
        or employee.tenant_id != ctx.tenant_id
        or is_gone(ctx.db, employee)
    ):
        return []
    said = []
    if not signs_in(ctx.db, ctx.tenant_id, employee.party_id):
        said.append(("sign-in", "No sign-in yet: an invitation is proposed"))
    said += [
        (code, f"Role proposed, not given: {name}")
        for code, name in _waiting(ctx, road, employee)
    ]
    names = dict(road.roles(ctx.db, ctx.tenant_id)) if road.roles else {}
    for row in ctx.db.scalars(
        select(RoleConfirmation).where(
            RoleConfirmation.tenant_id == ctx.tenant_id,
            RoleConfirmation.employee_id == employee.id,
            RoleConfirmation.given_on.is_(None),
            RoleConfirmation.withdrawn_on.is_(None),
        )
    ):
        name = names.get(row.role, row.role)
        words = (
            f"Confirmed, not given: {name}. {row.not_given}"
            if row.not_given
            else f"Confirmed, begins on {employee.date_of_joining}: {name}"
        )
        said.append((f"ahead:{row.id}", words))
    said += [
        (f"old:{code}", f"Goes with another job title, still held: {name}")
        for code, name in left_over(ctx, road, employee)
    ]
    return [Entry(key, ctx.now, "", words) for key, words in said][
        offset : offset + limit
    ]


def _proposed(ctx: ListContext, record_id: UUID) -> tuple[bool, list[tuple[str, str]]]:
    """Whether they would be invited, and the roles they would be given."""
    road = _road()
    employee = ctx.db.get(Employee, record_id)
    if road is None or employee is None or employee.tenant_id != ctx.tenant_id:
        return False, []
    return (
        not signs_in(ctx.db, ctx.tenant_id, employee.party_id),
        _waiting(ctx, road, employee),
    )


def shown(ctx: ListContext, record_id: str) -> list[tuple[T, str | None]]:
    """The question names what will happen."""
    invite, roles = _proposed(ctx, UUID(record_id))
    said: list[tuple[T, str | None]] = []
    if invite:
        said.append((T("people.account.invite", "Sign-in"), "they are invited"))
    said.append(
        (
            T("people.account.roles", "Roles given"),
            ", ".join(name for _, name in roles) or "none",
        )
    )
    road = _road()
    employee = ctx.db.get(Employee, UUID(record_id))
    if employee is not None and employee.date_of_joining > work.day_of(
        ctx.db, ctx.tenant_id
    ):
        when = (
            "roles begin that day; an invitation and the role Staff count now"
            if _later(ctx, employee)
            else "roles count at once, before that day"
        )
        said.append(
            (
                T("people.account.starts", "Starts on"),
                f"{employee.date_of_joining}: {when}",
            )
        )
    if road is not None and road.warns is not None and employee is not None and roles:
        pairs = road.warns(
            ctx.db, ctx.tenant_id, employee.party_id, [code for code, _ in roles]
        )
        if pairs:
            said.append(
                (
                    T("people.account.pairs", "Roles that don't usually go together"),
                    "; ".join(pairs),
                )
            )
    return said


def covered(ctx: ListContext, record_id: UUID) -> dict[str, str]:
    """A proposal that changed since it was shown is asked again."""
    invite, roles = _proposed(ctx, record_id)
    employee = ctx.db.get(Employee, record_id)
    later = None if employee is None else _later(ctx, employee)
    return {
        "proposed_start": later.isoformat() if later else "",
        "proposed_invite": "yes" if invite else "",
        "proposed_roles": " ".join(sorted(code for code, _ in roles)),
    }


SECTION: Final = EntriesSection(
    "account",
    T("people.section.account", "Account to set up"),
    _proposal,
    read=RIGHT,
    needs_module="staff_workspace",
)


def set_up(ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    """The confirmation: invite who has no sign-in, then give the job's roles."""
    road = _road()
    employee = ctx.db.get(Employee, UUID(str(record_id)), with_for_update=True)
    if (
        road is None
        or road.invite is None
        or road.give is None
        or employee is None
        or employee.tenant_id != ctx.tenant_id
        or is_gone(ctx.db, employee)
    ):
        raise ConflictError("They are not on the staff.", code="blocked")
    actor = UUID(ctx.actor_id)
    if employee.party_id == actor and not is_super_administrator(
        ctx.db, ctx.tenant_id, actor
    ):
        raise ConflictError("Somebody else sets up your account.", code="blocked")
    roles = [code for code, _ in _waiting(ctx, road, employee)]
    invite = not signs_in(ctx.db, ctx.tenant_id, employee.party_id)
    if not invite and not roles:
        raise ConflictError("There is nothing to set up.", code="blocked")
    # inviting opens a sign-in: the right that "Invite to sign in" asks
    if invite and not ctx.can("access_admin.users.manage"):
        raise ConflictError(
            "They have no sign-in, and you may not invite people.", code="blocked"
        )
    if invite:
        person = ctx.db.get(Party, employee.party_id)
        address = str(values.get("account_address") or "").strip()
        road.invite(ctx, employee.party_id, address or (person and person.email) or "")
    if not roles:
        return
    if _later(ctx, employee) is None:
        road.give(ctx, employee.party_id, roles)
        return
    # tried and undone, so whoever may not give them hears it now
    probe = ctx.db.begin_nested()
    try:
        road.give(ctx, employee.party_id, roles)
    finally:
        probe.rollback()
    for role in roles:
        ctx.db.add(
            RoleConfirmation(
                tenant_id=ctx.tenant_id,
                employee_id=employee.id,
                role=role,
                confirmed_by=actor,
                confirmed_on=work.day_of(ctx.db, ctx.tenant_id),
            )
        )
    ctx.db.flush()


def _possible(ctx: ListContext) -> bool:
    return _road() is not None


ACTIONS: Final = (
    action(
        "set_up_account",
        T("people.action.set_up_account", "Set up account"),
        RIGHT,
        set_up,
        # its right is the staff workspace's
        needs_module="staff_workspace",
        ask=(
            ActionField(
                "account_address",
                T("people.field.account_address", "Invite at (empty: known e-mail)"),
                "email",
                required=False,
            ),
        ),
        when=_possible,
        shows=shown,
        covers=covered,
        # it opens a sign-in and gives roles: the presser's own code
        confirm_self=True,
        confirm=T(
            "people.action.set_up_account.effect",
            "They are invited if they have no sign-in, and given the roles proposed, "
            "on their start day where that is to come.",
        ),
    ),
    action(
        "take_back_roles",
        T("people.action.take_back_roles", "Take back confirmed roles"),
        RIGHT,
        take_back,
        needs_module="staff_workspace",
        when=_possible,
        confirm=T(
            "people.action.take_back_roles.effect",
            "What was confirmed ahead is not given on the start day.",
        ),
    ),
)
