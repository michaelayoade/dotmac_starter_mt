"""What another module may ask about staff: queries and shapes, never a row.

Who counts as employed (`employed`): joined, and the last day not past.

Who leads whom: somebody leads you when they hold the nearest held post above a
post of yours, on that day. To hold a post there, as a leader or between, the
holding runs that day, `holds_post` is true and they haven't left; on leave
still counts. An empty post is passed over unless it says to block. Whether a
post is still in use isn't asked.

Only your highest post in a branch says who leads you; a post you hold below it
says nothing, except that while you only stand in there from below, the one
whose main post it is leads you too. So nobody leads themselves.

Not upside down: a holding that isn't the main one gives the person no leader
whose own main post stands below theirs (`_not_upside_down`)."""

from __future__ import annotations

from collections.abc import Collection, Iterator
from datetime import date
from typing import Any
from uuid import UUID

import sqlalchemy as sa
from dotmac_kernel.dataset_query import company_today
from sqlalchemy import Select, select
from sqlalchemy.orm import Session, aliased

from dotmac_people import work
from dotmac_people.contracts import (
    EmployeePerson,
    EmployeeStatus,
    VacancyRoutingPolicy,
)
from dotmac_people.employed import counting, left
from dotmac_people.models import (
    Department,
    Employee,
    Position,
    PositionAssignment,
    holds_post,
)
from dotmac_people.service import _assignment_priority


def _company_of(person_id: UUID) -> Any:
    """Asked inside a list's filter: the company is the asker's."""
    return (
        select(Employee.tenant_id)
        .where(Employee.party_id == person_id)
        .limit(1)
        .scalar_subquery()
    )


def _runs(day: date) -> sa.ColumnElement[bool]:
    return sa.and_(
        PositionAssignment.start_date <= day,
        sa.or_(
            PositionAssignment.end_date.is_(None),
            PositionAssignment.end_date >= day,
        ),
    )


def _holdings(company: Any, day: date) -> Select[tuple[UUID, UUID, UUID]]:
    """``(position, employee, person)`` of everybody who holds a post that day."""
    return (
        select(
            PositionAssignment.position_id,
            PositionAssignment.employee_id,
            Employee.party_id,
        )
        .join(Employee, Employee.id == PositionAssignment.employee_id)
        .where(
            _runs(day),
            holds_post(day),
            Employee.party_id.not_in(left(None, company, day)),
        )
    )


def _main_post(holding: Any, employee_id: Any, day: date) -> Select[tuple[UUID]]:
    """The post of the main holding of ``employee_id``, else the acting, else the
    interim one; the latest start. ``holding``: the assignments read, an alias."""
    return (
        select(holding.position_id)
        .where(
            holding.employee_id == employee_id,
            holding.start_date <= day,
            sa.or_(holding.end_date.is_(None), holding.end_date >= day),
        )
        .order_by(_assignment_priority(holding), holding.start_date.desc())
        .limit(1)
    )


def _not_upside_down(leader_person_id: UUID, day: date) -> sa.ColumnElement[bool]:
    """Over the led person's holding (a ``PositionAssignment`` row): whether this
    person counts as a leader of it. Somebody who steps in below isn't led there
    by one whose own main post stands below their main post."""
    theirs = (
        _main_post(aliased(PositionAssignment), PositionAssignment.employee_id, day)
        .correlate(PositionAssignment)
        .scalar_subquery()
    )
    own = aliased(Position)
    leader = select(Employee.id).where(Employee.party_id == leader_person_id)
    above = (
        select(own.parent_id.label("id"))
        .where(
            own.id
            == _main_post(
                aliased(PositionAssignment), leader.scalar_subquery(), day
            ).scalar_subquery(),
            own.parent_id.is_not(None),
        )
        .cte("above_leader", recursive=True)
    )
    further = aliased(Position)
    above = above.union(
        select(further.parent_id)
        .select_from(above)
        .join(further, further.id == above.c.id)
        .where(further.parent_id.is_not(None))
    )
    return sa.or_(
        PositionAssignment.position_id == theirs,
        theirs.not_in(select(above.c.id)),
    )


def _under_own(held: Any) -> Any:
    """``(employee_id, post, top)``: ``post`` stands somewhere under ``top``, a
    post that employee holds. ``held``: who holds what, from `_holdings`."""
    child = aliased(Position)
    under = (
        select(
            held.c.employee_id,
            child.id.label("post"),
            held.c.position_id.label("top"),
        )
        .select_from(held)
        .join(child, child.parent_id == held.c.position_id)
        .where(child.id != held.c.position_id)
        .cte("under_own", recursive=True)
    )
    further = aliased(Position)
    return under.union(
        select(under.c.employee_id, further.id, under.c.top)
        .select_from(under)
        .join(further, further.parent_id == under.c.post)
        .where(further.id != under.c.top)
    )


def _says_who_leads(under: Any, employee_id: Any, post: Any) -> sa.ColumnElement[bool]:
    """Does this holding count: no post this person holds stands above it.
    ``under``: from `_under_own`. Both directions ask it here."""
    return ~(
        select(under.c.post)
        .where(under.c.employee_id == employee_id, under.c.post == post)
        .exists()
    )


def left_of(person_id: UUID, day: date) -> Select[tuple[UUID]]:
    """The staff ids of those past their last working day, in the person's
    company.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    gone = left(None, _company_of(person_id), day)  # type: ignore[arg-type]
    return select(Employee.id).where(Employee.party_id.in_(gone))


def team_of(person_id: UUID, day: date) -> Select[tuple[UUID]]:
    """The staff ids of the people this person leads on that day: never
    themselves, and nobody past their last working day. Somebody suspended or
    gone leads nobody.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    company = _company_of(person_id)
    held = _holdings(company, day).cte("who_holds")
    mine = select(held.c.position_id).where(held.c.party_id == person_id)
    own = _under_own(held)
    under = (
        select(Position.id.label("id"), Position.vacancy_routing_policy.label("policy"))
        .where(Position.parent_id.in_(mine))
        .cte("led_posts", recursive=True)
    )
    child = aliased(Position)
    under = under.union(
        select(child.id, child.vacancy_routing_policy)
        .select_from(under)
        .join(child, child.parent_id == under.c.id)
        .outerjoin(held, held.c.position_id == under.c.id)
        .where(
            held.c.employee_id.is_(None),
            under.c.policy != VacancyRoutingPolicy.BLOCK,
        )
    )
    below = (
        select(PositionAssignment.employee_id)
        .join(Employee, Employee.id == PositionAssignment.employee_id)
        .join(under, under.c.id == PositionAssignment.position_id)
        .where(
            _runs(day),
            Employee.party_id != person_id,
            PositionAssignment.employee_id.not_in(left_of(person_id, day)),
            _says_who_leads(
                own, PositionAssignment.employee_id, PositionAssignment.position_id
            ),
            _not_upside_down(person_id, day),
        )
    )
    # Beside them: who stands in at the asker's main post from below.
    asker = aliased(Employee)
    main = _main_post(
        aliased(PositionAssignment),
        select(asker.id).where(asker.party_id == person_id).scalar_subquery(),
        day,
    ).scalar_subquery()
    beneath = (
        select(Position.id.label("id"))
        .where(Position.parent_id == main)
        .cte("under_main", recursive=True)
    )
    lower = aliased(Position)
    beneath = beneath.union(
        select(lower.id)
        .select_from(beneath)
        .join(lower, lower.parent_id == beneath.c.id)
    )
    theirs = (
        _main_post(aliased(PositionAssignment), held.c.employee_id, day)
        .correlate(held)
        .scalar_subquery()
    )
    beside = select(held.c.employee_id).where(
        held.c.position_id == main,
        main.in_(mine),  # the asker holds it: suspended or gone leads nobody
        held.c.party_id != person_id,
        theirs.in_(select(beneath.c.id)),
        _says_who_leads(own, held.c.employee_id, held.c.position_id),
    )
    found = sa.union(below, beside).subquery("team")
    return select(found.c.employee_id)


def open_departments(db: Session, tenant_id: UUID) -> list[tuple[UUID, str]]:
    """The departments in use, by name: ``(id, name)``.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    rows = db.execute(
        select(Department.id, Department.name)
        .where(Department.tenant_id == tenant_id, Department.is_active.is_(True))
        .order_by(Department.name)
    )
    return [(r[0], r[1]) for r in rows]


def employed_in(
    db: Session, tenant_id: UUID, department_ids: Collection[UUID]
) -> list[UUID]:
    """The persons employed now in one of these departments.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    return list(
        db.scalars(
            select(Employee.party_id).where(
                Employee.tenant_id == tenant_id,
                Employee.department_id.in_(department_ids),
                *counting(work.day_of(db, tenant_id)),
            )
        )
    )


def department_of(person_id: UUID) -> Select[tuple[UUID | None]]:
    """The department a person is employed in now, for the condition of a list.
    The company is the row level's: the asker has no id of it to give.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    return select(Employee.department_id).where(
        Employee.party_id == person_id, *counting(company_today())
    )


def staff_seen(tenant_id: UUID) -> Select[Any]:
    """Everybody who ever had a staff record in one company: ``tenant_id, id,
    person_id, name, department_id, job_title_id, joined, last_day, status,
    probation_until, confirmed_on``. No code, grade, address or pay.

    ``last_day``, ``status``, ``probation_until`` and ``confirmed_on`` are for
    conditions: shown only behind ``people.employee.read`` or the right the
    place has today.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    e = Employee
    return select(
        e.tenant_id,
        e.id,
        e.party_id.label("person_id"),
        e.employee_name.label("name"),
        e.department_id,
        e.designation_id.label("job_title_id"),
        e.date_of_joining.label("joined"),
        e.date_of_leaving.label("last_day"),
        e.status,
        e.probation_end_date.label("probation_until"),
        e.confirmation_date.label("confirmed_on"),
    ).where(e.tenant_id == tenant_id)


def staff_ids_of(who: UUID | Select[Any]) -> Select[tuple[UUID]]:
    """The staff records of one person, or of the persons a query picks; for
    the condition of a list that has only the person at hand. The company is
    the row level's.

    Asks no right: the caller asks it, and gives nothing of it to a page without.
    """
    theirs = (
        Employee.party_id == who
        if isinstance(who, UUID)
        else Employee.party_id.in_(who)
    )
    return select(Employee.id).where(theirs)


def _holders(db: Session, tenant_id: UUID, position_id: UUID, day: date) -> list[Any]:
    """Who holds the post that day: the main, then acting, then interim holder;
    the latest start."""
    rows = db.scalars(
        select(Employee)
        .join(PositionAssignment, PositionAssignment.employee_id == Employee.id)
        .where(
            Employee.tenant_id == tenant_id,
            PositionAssignment.tenant_id == tenant_id,
            PositionAssignment.position_id == position_id,
            _runs(day),
            holds_post(day),
            Employee.party_id.not_in(left(db, tenant_id, day)),
        )
        .order_by(
            _assignment_priority(), PositionAssignment.start_date.desc(), Employee.id
        )
    )
    return list(dict.fromkeys(rows))


def _counts(
    db: Session,
    tenant_id: UUID,
    employee_id: UUID,
    post: UUID,
    leader_person_id: UUID,
    day: date,
) -> bool:
    """Whether that person counts as a leader of the employee's holding of
    ``post``: the same rule as `team_of` holds."""
    return (
        db.scalar(
            select(PositionAssignment.id)
            .where(
                PositionAssignment.tenant_id == tenant_id,
                PositionAssignment.employee_id == employee_id,
                PositionAssignment.position_id == post,
                _runs(day),
                _not_upside_down(leader_person_id, day),
            )
            .limit(1)
        )
        is not None
    )


def _highest_held_above(
    db: Session, tenant_id: UUID, employee_id: UUID, post: UUID, day: date
) -> UUID | None:
    """The post the employee holds above ``post`` that counts; None: none."""
    held = _holdings(tenant_id, day).cte("who_holds")
    under = _under_own(held)
    return db.scalar(
        select(held.c.position_id)
        .where(
            held.c.employee_id == employee_id,
            held.c.position_id.in_(
                select(under.c.top).where(
                    under.c.employee_id == employee_id, under.c.post == post
                )
            ),
            _says_who_leads(under, held.c.employee_id, held.c.position_id),
        )
        .limit(1)
    )


def _above(
    db: Session,
    tenant_id: UUID,
    employee_id: UUID,
    post: UUID,
    day: date,
    unheld: list[Position] | None = None,
) -> Iterator[list[EmployeePerson]]:
    """Each held post above ``post``, nearest first: those of its holders who
    lead the employee through it. Where the employee holds a post above
    ``post``, it begins at the highest of them: that one's main holder, if the
    employee only stands in there from below, and then upwards. A post nobody
    else holds is passed over; an empty one that says to block ends the line.
    ``unheld`` collects the empty ones that say to notify HR, as they are
    passed."""
    top = _highest_held_above(db, tenant_id, employee_id, post, day)
    if top is not None:
        post = top
        main = _main_of(db, tenant_id, employee_id, day)
        if _highest_held_above(db, tenant_id, employee_id, main, day) == top:
            beside = [
                EmployeePerson(one.id, one.party_id, EmployeeStatus(one.status))
                for one in _holders(db, tenant_id, top, day)
                if one.id != employee_id and _main_of(db, tenant_id, one.id, day) == top
            ]
            if beside:
                yield beside
    row = db.get(Position, post)
    seen = {post}
    next_id = None if row is None else row.parent_id
    while next_id is not None and next_id not in seen:
        seen.add(next_id)
        above = db.get(Position, next_id)
        if above is None or above.tenant_id != tenant_id:
            return
        holders = _holders(db, tenant_id, above.id, day)
        found = [
            EmployeePerson(one.id, one.party_id, EmployeeStatus(one.status))
            for one in holders
            if one.id != employee_id
            and _counts(db, tenant_id, employee_id, post, one.party_id, day)
        ]
        if found:
            yield found
        elif not holders:
            if above.vacancy_routing_policy == VacancyRoutingPolicy.BLOCK:
                return
            if (
                unheld is not None
                and above.vacancy_routing_policy
                == VacancyRoutingPolicy.NOTIFY_HR_THEN_SKIP
            ):
                unheld.append(above)
        next_id = above.parent_id


def _main_of(db: Session, tenant_id: UUID, employee_id: UUID, day: date) -> Any:
    return db.scalar(
        _main_post(aliased(PositionAssignment), employee_id, day)
        .join(Employee, Employee.id == employee_id)
        .where(Employee.tenant_id == tenant_id)
    )


def posts_passed(
    db: Session, tenant_id: UUID, employee_id: UUID, day: date, upto: UUID | None
) -> tuple[tuple[UUID, str], ...]:
    """``(post, name)`` of the empty "notify HR" posts between the employee and
    the person ``upto``; None: of the whole line.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    post = _main_of(db, tenant_id, employee_id, day)
    if post is None:
        return ()
    unheld: list[Position] = []
    found: list[Position] = []
    for level in _above(db, tenant_id, employee_id, post, day, unheld):
        found = list(unheld)
        if upto is not None and upto in {one.party_id for one in level}:
            break
    else:
        found = unheld
    return tuple((one.id, one.name) for one in found)


def line_above(
    db: Session, tenant_id: UUID, employee_id: UUID, day: date
) -> tuple[EmployeePerson, ...]:
    """The people above on that day, nearest first, one for each held post, by
    the posts and from the main post on. Empty: nobody.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    post = _main_of(db, tenant_id, employee_id, day)
    if post is None:
        return ()
    found = (level[0] for level in _above(db, tenant_id, employee_id, post, day))
    return tuple(dict.fromkeys(found))


def leader_to_ask(
    db: Session, tenant_id: UUID, employee_id: UUID, day: date
) -> EmployeePerson | None:
    """Who is asked: the first of `line_above`.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    line = line_above(db, tenant_id, employee_id, day)
    return line[0] if line else None


def leaders_of(
    db: Session, tenant_id: UUID, employee_id: UUID, day: date
) -> tuple[EmployeePerson, ...]:
    """Everybody who leads this employee on that day: the holders of the nearest
    held post above each of their posts, each only if `team_of` of that one has
    the employee, so that the two directions agree.

    Asks no right: the caller asks it, and gives nothing of it to a page without."""
    posts = db.scalars(
        select(PositionAssignment.position_id)
        .where(
            PositionAssignment.tenant_id == tenant_id,
            PositionAssignment.employee_id == employee_id,
            _runs(day),
        )
        .order_by(PositionAssignment.position_id)
    )
    found = dict.fromkeys(
        one
        for post in posts.all()
        for one in next(_above(db, tenant_id, employee_id, post, day), [])
    )
    return tuple(
        one
        for one in found
        if db.scalar(
            select(Employee.id).where(
                Employee.tenant_id == tenant_id,
                Employee.id == employee_id,
                Employee.id.in_(team_of(one.party_id, day)),
            )
        )
        is not None
    )


__all__ = [
    "department_of",
    "employed_in",
    "leader_to_ask",
    "leaders_of",
    "left_of",
    "line_above",
    "open_departments",
    "staff_ids_of",
    "staff_seen",
    "team_of",
]
