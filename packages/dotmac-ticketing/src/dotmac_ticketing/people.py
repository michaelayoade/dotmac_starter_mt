"""The people on a ticket: one main assignee and any number of helpers.

The main assignee is the ticket's own ``assigned_to_id`` (one, set by ``assign``).
Everyone else is a row here in a role the application declared: any number of
helpers, technicians and so on. Every function runs in the CALLER's save (flush
only, never commit or open a savepoint) and takes ``scope`` as a keyword, like
the commands in ``actions.py``. A change that changes nothing writes nothing:
no version, no history line, no event.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from dotmac_ticketing import actions, service
from dotmac_ticketing.contracts import (
    AssignCheck,
    Holds,
    PersonRole,
    TicketActor,
    TicketNotAssignable,
)
from dotmac_ticketing.lifecycle import LifecycleClass, Status
from dotmac_ticketing.models import TenantTicket, TicketPerson
from dotmac_ticketing.ports import TicketingPorts, ticketing_ports
from dotmac_ticketing.rights import refuse_rule_over_person


def _live(db: Session, scope: TenantScope, ticket_id: UUID) -> list[TicketPerson]:
    return list(
        db.scalars(
            select(TicketPerson)
            .where(
                TicketPerson.tenant_id == scope.tenant_id,
                TicketPerson.ticket_id == ticket_id,
                TicketPerson.left_at.is_(None),
            )
            .order_by(TicketPerson.added_at, TicketPerson.id)
        ).all()
    )


def _roles(rows: Sequence[TicketPerson]) -> tuple[PersonRole, ...]:
    return tuple(PersonRole(r.role, r.person_id, r.source) for r in rows)


def _declared(ports: TicketingPorts, role: str) -> None:
    if role not in set(ports.roles):
        raise BadRequestError(f"role {role!r} is not declared")


def _text(role: str, person_id: UUID) -> str:
    return f"{role}:{person_id}"


def _change(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    role: str,
    add: Sequence[UUID],
    remove: Sequence[UUID],
    ports: TicketingPorts | None,
    replace_chosen: bool = False,
) -> tuple[PersonRole, ...]:
    actions._may(actor, holds, actions.WORK)
    ports = ports or ticketing_ports()
    _declared(ports, role)
    ticket = actions._not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    live = _live(db, scope, ticket_id)
    have = {r.person_id: r for r in live if r.role == role}
    adding = [p for p in dict.fromkeys(add) if p not in have]
    removing = [p for p in dict.fromkeys(remove) if p in have]
    lines: list[tuple[str, object, object]] = [
        ("people", None, _text(role, p)) for p in adding
    ] + [("people", _text(role, p), None) for p in removing]
    if not lines:
        return _roles(live)
    for person in removing:
        refuse_rule_over_person(actor, have[person].source, replace=replace_chosen)
    source = {"rule": "rule", "system": "rule", "import": "import"}.get(
        actor.kind, "person"
    )
    for person in adding:
        # The application says who may be put on a ticket, as for an assignment.
        if not ports.people.can_be_assigned(
            db,
            scope,
            AssignCheck(
                person_id=person,
                team_id=None,
                ticket_id=ticket_id,
                actor=actor,
                source="rule" if source == "rule" else "person",
            ),
        ):
            raise TicketNotAssignable(
                "the application says this person cannot be put on the ticket"
            )
    at = actions._now()
    actions.record_part(
        ports,
        db,
        scope,
        actor,
        ticket,
        expected_version=expected_version,
        part="people",
        lines=lines,
        at=at,
    )
    for person in removing:
        have[person].left_at = at
    for person in adding:
        db.add(
            TicketPerson(
                id=uuid4(),
                tenant_id=scope.tenant_id,
                ticket_id=ticket_id,
                person_id=person,
                role=role,
                source=source,
                added_at=at,
            )
        )
    db.flush()
    return _roles(_live(db, scope, ticket_id))


def set_people(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    role: str,
    person_ids: Sequence[UUID],
    ports: TicketingPorts | None = None,
    replace_chosen: bool = False,
) -> tuple[PersonRole, ...]:
    """Make exactly ``person_ids`` the people in ``role`` (one new version)."""
    wanted = list(dict.fromkeys(person_ids))
    current = [r.person_id for r in _live(db, scope, ticket_id) if r.role == role]
    return _change(
        db,
        scope=scope,
        actor=actor,
        holds=holds,
        ticket_id=ticket_id,
        expected_version=expected_version,
        role=role,
        add=wanted,
        remove=[p for p in current if p not in set(wanted)],
        ports=ports,
        replace_chosen=replace_chosen,
    )


def set_roles(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    roles: Sequence[PersonRole],
    ports: TicketingPorts | None = None,
    replace_chosen: bool = False,
) -> tuple[PersonRole, ...]:
    """Make exactly ``roles`` the people on the ticket, across every role: one
    command, one new version, one audit line and event. An empty list clears
    them all. Setting what is already there changes nothing. A role not declared
    by the application is refused."""
    actions._may(actor, holds, actions.WORK)
    ports = ports or ticketing_ports()
    wanted = list(dict.fromkeys((r.role, r.person_id) for r in roles))
    for role, _ in wanted:
        _declared(ports, role)
    ticket = actions._not_merged(
        service.get_ticket(db, scope=scope, ticket_id=ticket_id)
    )
    live = _live(db, scope, ticket_id)
    have = {(r.role, r.person_id): r for r in live}
    adding = [x for x in wanted if x not in have]
    removing = [x for x in have if x not in set(wanted)]
    if not adding and not removing:
        return _roles(live)
    lines: list[tuple[str, object, object]] = [
        ("people", None, _text(r, p)) for r, p in adding
    ] + [("people", _text(r, p), None) for r, p in removing]
    source = {"rule": "rule", "system": "rule", "import": "import"}.get(
        actor.kind, "person"
    )
    for key in removing:
        refuse_rule_over_person(actor, have[key].source, replace=replace_chosen)
    for _, person in adding:
        if not ports.people.can_be_assigned(
            db,
            scope,
            AssignCheck(
                person_id=person,
                team_id=None,
                ticket_id=ticket_id,
                actor=actor,
                source="rule" if source == "rule" else "person",
            ),
        ):
            raise TicketNotAssignable(
                "the application says this person cannot be put on the ticket"
            )
    at = actions._now()
    actions.record_part(
        ports,
        db,
        scope,
        actor,
        ticket,
        expected_version=expected_version,
        part="people",
        lines=lines,
        at=at,
    )
    for key in removing:
        have[key].left_at = at
    for role, person in adding:
        db.add(
            TicketPerson(
                id=uuid4(),
                tenant_id=scope.tenant_id,
                ticket_id=ticket_id,
                person_id=person,
                role=role,
                source=source,
                added_at=at,
            )
        )
    db.flush()
    return _roles(_live(db, scope, ticket_id))


def add_person(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    role: str,
    person_id: UUID,
    ports: TicketingPorts | None = None,
    replace_chosen: bool = False,
) -> tuple[PersonRole, ...]:
    return _change(
        db,
        scope=scope,
        actor=actor,
        holds=holds,
        ticket_id=ticket_id,
        expected_version=expected_version,
        role=role,
        add=[person_id],
        remove=[],
        ports=ports,
        replace_chosen=replace_chosen,
    )


def remove_person(
    db: Session,
    *,
    scope: TenantScope,
    actor: TicketActor,
    holds: Holds,
    ticket_id: UUID,
    expected_version: int,
    role: str,
    person_id: UUID,
    ports: TicketingPorts | None = None,
    replace_chosen: bool = False,
) -> tuple[PersonRole, ...]:
    return _change(
        db,
        scope=scope,
        actor=actor,
        holds=holds,
        ticket_id=ticket_id,
        expected_version=expected_version,
        role=role,
        add=[],
        remove=[person_id],
        ports=ports,
        replace_chosen=replace_chosen,
    )


def people_on(
    db: Session, *, scope: TenantScope, ticket_ids: Sequence[UUID]
) -> dict[UUID, tuple[PersonRole, ...]]:
    """The people now on each ticket, helpers and the like (not the main assignee,
    which is the ticket's own ``assigned_to_id``)."""
    out: dict[UUID, list[PersonRole]] = {t: [] for t in ticket_ids}
    if not ticket_ids:
        return {}
    rows = db.scalars(
        select(TicketPerson)
        .where(
            TicketPerson.tenant_id == scope.tenant_id,
            TicketPerson.ticket_id.in_(list(ticket_ids)),
            TicketPerson.left_at.is_(None),
        )
        .order_by(TicketPerson.added_at, TicketPerson.id)
    ).all()
    for row in rows:
        out[row.ticket_id].append(PersonRole(row.role, row.person_id, row.source))
    return {t: tuple(v) for t, v in out.items()}


_WORKING = tuple(
    s.value
    for s in Status
    if s.lifecycle_class in (LifecycleClass.OPEN, LifecycleClass.WAITING)
)


def open_counts_by_person(
    db: Session, *, scope: TenantScope, person_ids: Sequence[UUID]
) -> dict[UUID, int]:
    """Tickets still in work (open or waiting) per person: as the main assignee or
    in any role. A ticket counts once for a person."""
    if not person_ids:
        return {}
    wanted = list(dict.fromkeys(person_ids))
    main = select(
        TenantTicket.assigned_to_id.label("person_id"),
        TenantTicket.id.label("ticket_id"),
    ).where(
        TenantTicket.tenant_id == scope.tenant_id,
        TenantTicket.status.in_(_WORKING),
        TenantTicket.assigned_to_id.in_(wanted),
    )
    helpers = (
        select(TicketPerson.person_id, TicketPerson.ticket_id)
        .join(
            TenantTicket,
            (TenantTicket.tenant_id == TicketPerson.tenant_id)
            & (TenantTicket.id == TicketPerson.ticket_id),
        )
        .where(
            TicketPerson.tenant_id == scope.tenant_id,
            TicketPerson.left_at.is_(None),
            TicketPerson.person_id.in_(wanted),
            TenantTicket.status.in_(_WORKING),
        )
    )
    pairs = main.union(helpers).subquery()
    rows = db.execute(
        select(pairs.c.person_id, func.count()).group_by(pairs.c.person_id)
    ).all()
    counts = {p: 0 for p in wanted}
    counts.update({p: n for p, n in rows})
    return counts


def open_counts_by_team(db: Session, *, scope: TenantScope) -> dict[UUID, int]:
    """Tickets still in work per assigned team (teams with none are not listed)."""
    rows = db.execute(
        select(TenantTicket.assigned_team_id, func.count())
        .where(
            TenantTicket.tenant_id == scope.tenant_id,
            TenantTicket.status.in_(_WORKING),
            TenantTicket.assigned_team_id.is_not(None),
        )
        .group_by(TenantTicket.assigned_team_id)
    ).all()
    return {team: n for team, n in rows if team is not None}
