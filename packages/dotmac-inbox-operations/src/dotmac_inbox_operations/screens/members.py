"""Who may claim from a queue: the people, roles, departments and teams it
names. A queue that names nobody is open to everybody with the right."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Protocol
from uuid import UUID

import sqlalchemy as sa
from dotmac_inbox import bind_who
from dotmac_kernel.contributions import ContributionError, active_contributions
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party, PartyRoleGrant, Role
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy.orm import Session

from dotmac_inbox_operations.contracts import MemberKind
from dotmac_inbox_operations.models import InboxQueue, InboxQueueMember
from dotmac_inbox_operations.screens.assignment import KEEPING, MEMBERSHIP, _team, staff
from dotmac_inbox_operations.screens.points import HEADS_POINT, TEAM_POINT
from dotmac_inbox_operations.service import active_assignment

ONE_OF = T(
    "inbox.refused.member", "Name one person, role, department or team of this app."
)
ALREADY = T("inbox.refused.member_twice", "The queue already names them.")


class DepartmentPort(Protocol):
    """Departments are another module's; with none installed a queue names
    people and roles only, and a department named earlier lets nobody in."""

    def choices(self, db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]: ...

    def of_person(self, db: Session, tenant_id: UUID, person: UUID) -> UUID | None: ...


_departments: DepartmentPort | None = None


def install_department_port(port: DepartmentPort | None) -> None:
    global _departments
    _departments = port


def people(ctx: ListContext) -> list[tuple[str, str]]:
    return [(str(i), name) for i, name in staff(ctx.db, ctx.tenant_id)]


def roles(ctx: ListContext) -> list[tuple[str, str]]:
    rows = ctx.db.execute(
        sa.select(Role.id, Role.name)
        .where(Role.tenant_id == ctx.tenant_id)
        .order_by(Role.name)
    )
    return [(str(i), name) for i, name in rows]


def departments(ctx: ListContext) -> list[tuple[str, str]]:
    if _departments is None:
        return []
    found = _departments.choices(ctx.db, ctx.tenant_id)
    return [(str(i), name) for i, name in found]


def _teams() -> tuple[Any, ...]:
    """Who keeps teams and is on; none: a queue names its persons."""
    try:
        said: Any = active_contributions(TEAM_POINT)
    except ContributionError:
        return ()
    return tuple(one.target for one in said)


def teams(ctx: ListContext) -> list[tuple[str, str]]:
    return [
        (str(i), name)
        for keeper in _teams()
        for i, name in keeper.choices(ctx.db, ctx.tenant_id)
    ]


def add(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    named = [
        (kind, str(values[kind.value]), options)
        for kind, options in (
            (MemberKind.PERSON, people),
            (MemberKind.ROLE, roles),
            (MemberKind.DEPARTMENT, departments),
            (MemberKind.TEAM, teams),
        )
        if values.get(kind.value)
    ]
    queue = ctx.db.get(InboxQueue, UUID(str(values["queue"])))
    if len(named) != 1 or queue is None or queue.tenant_id != ctx.tenant_id:
        raise ActionRefused(ONE_OF)
    kind, chosen, options = named[0]
    name = dict(options(ctx)).get(chosen)
    if name is None:
        raise ActionRefused(ONE_OF)
    if any(m.member_kind == kind and str(m.member_id) == chosen for m in queue.members):
        raise ActionRefused(ALREADY)
    member = InboxQueueMember(
        tenant_id=ctx.tenant_id,
        queue_id=queue.id,
        member_kind=kind,
        member_id=UUID(chosen),
        member_name=name[:160],
    )
    ctx.db.add(member)
    ctx.db.flush()
    return member.id


def remove(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    member = ctx.db.get(InboxQueueMember, record_id)
    if member is None or member.tenant_id != ctx.tenant_id:
        raise ActionRefused(ONE_OF)
    # what they held from the queue goes back by the job (`due.hand_back`)
    ctx.db.delete(member)
    ctx.db.flush()


def cannot_say(db: Session, tenant_id: UUID, queue: UUID) -> bool:
    """The queue names a team or department nobody can answer for now: the module
    that keeps them is switched off, or none is here. Not knowing is not "no"."""
    kinds = set(
        db.scalars(
            sa.select(InboxQueueMember.member_kind).where(
                InboxQueueMember.tenant_id == tenant_id,
                InboxQueueMember.queue_id == queue,
            )
        )
    )
    return (MemberKind.TEAM in kinds and not _teams()) or (
        MemberKind.DEPARTMENT in kinds and _departments is None
    )


def heads(
    db: Session, tenant_id: UUID, departments: set[UUID], keepers: Any = None
) -> set[UUID]:
    """The heads of these departments; a department without one adds nobody."""
    if keepers is None:
        try:
            said: Any = active_contributions(HEADS_POINT)
        except ContributionError:
            said = ()
        keepers = tuple(one.target for one in said)
    found = {
        keeper.head(db, tenant_id, one) for keeper in keepers for one in departments
    }
    return found - {None}


def named(
    db: Session, tenant_id: UUID, queue: UUID
) -> tuple[tuple[UUID, ...], tuple[UUID, ...]]:
    """The persons a queue names, directly, by role or by team, and its teams.
    Of a department, its head."""
    kinds: dict[MemberKind, set[UUID]] = {}
    for kind, member in db.execute(
        sa.select(InboxQueueMember.member_kind, InboxQueueMember.member_id).where(
            InboxQueueMember.tenant_id == tenant_id,
            InboxQueueMember.queue_id == queue,
        )
    ):
        kinds.setdefault(kind, set()).add(member)
    persons = set(kinds.get(MemberKind.PERSON, set()))
    if held := kinds.get(MemberKind.ROLE):
        persons.update(
            db.scalars(
                sa.select(PartyRoleGrant.party_id).where(
                    PartyRoleGrant.tenant_id == tenant_id,
                    PartyRoleGrant.role_id.in_(held),
                )
            )
        )
    teams = kinds.get(MemberKind.TEAM, set())
    for keeper in _teams():
        for team in teams:
            persons.update(keeper.members(db, tenant_id, team))
    persons.update(heads(db, tenant_id, kinds.get(MemberKind.DEPARTMENT, set())))
    return tuple(sorted(persons)), tuple(sorted(teams))


def who(
    db: Session, tenant_id: UUID, conversation_id: UUID
) -> tuple[UUID | None, tuple[UUID, ...], tuple[UUID, ...]]:
    held = active_assignment(db, tenant_id, str(conversation_id))
    queue = _team(db, tenant_id, conversation_id)
    persons, teams = ((), ()) if queue is None else named(db, tenant_id, queue)
    return UUID(held.agent_reference) if held else None, persons, teams


def open_to(db: Session, tenant_id: UUID, queue: UUID, person: UUID) -> bool:
    """Whether this active person may claim from the queue."""
    named: dict[MemberKind, set[UUID]] = {}
    for kind, member in db.execute(
        sa.select(InboxQueueMember.member_kind, InboxQueueMember.member_id).where(
            InboxQueueMember.tenant_id == tenant_id,
            InboxQueueMember.queue_id == queue,
        )
    ):
        named.setdefault(kind, set()).add(member)
    if not named:
        return True
    if (
        db.scalar(
            sa.select(Party.id).where(
                Party.tenant_id == tenant_id,
                Party.id == person,
                Party.is_active.is_(True),
            )
        )
        is None
    ):
        return False
    if person in named.get(MemberKind.PERSON, set()):
        return True
    if (held := named.get(MemberKind.ROLE)) and db.scalar(
        sa.select(PartyRoleGrant.id)
        .where(
            PartyRoleGrant.tenant_id == tenant_id,
            PartyRoleGrant.party_id == person,
            PartyRoleGrant.role_id.in_(held),
        )
        .limit(1)
    ):
        return True
    if any(
        person in keeper.members(db, tenant_id, team)
        for keeper in _teams()
        for team in named.get(MemberKind.TEAM, set())
    ):
        return True
    wanted = named.get(MemberKind.DEPARTMENT)
    if not wanted or _departments is None:
        return False
    return _departments.of_person(db, tenant_id, person) in wanted


def _active(db: Session, tenant_id: UUID, person: UUID) -> bool:
    return (
        db.scalar(
            sa.select(Party.id).where(
                Party.tenant_id == tenant_id,
                Party.id == person,
                Party.is_active.is_(True),
            )
        )
        is not None
    )


def in_queue(db: Session, tenant_id: UUID, queue: UUID, person: UUID) -> bool:
    """Whether they are in the queue today: switched on, and let in by what it
    names now (person, role, team or department). Asked before giving."""
    return _active(db, tenant_id, person) and open_to(db, tenant_id, queue, person)


def keeps(db: Session, tenant_id: UUID, queue: UUID, person: UUID) -> bool:
    """Whether what they hold stays theirs: as `in_queue`, and also while nobody
    can say who the queue's team or department is."""
    return _active(db, tenant_id, person) and (
        open_to(db, tenant_id, queue, person) or cannot_say(db, tenant_id, queue)
    )


bind_who(who)
MEMBERSHIP[:] = [in_queue]
KEEPING[:] = [keeps]

__all__ = [
    "add",
    "cannot_say",
    "in_queue",
    "keeps",
    "install_department_port",
    "open_to",
    "remove",
]
