"""Which role has which right: the one answer, and the commands that change it.

The code declares what a NEW role of a name starts with (`default_roles`); the
rows of `role_rights` are what counts afterwards. Every question "who holds
this" is answered here, so no caller keeps an older rule.

* The Super administrator has every right without rows: also sensitive ones,
  ones held by nobody, and those of a later version or module. Only an
  outsider's rights are left out (`PermissionSpec.audience`): they are not staff
  rights but being a customer or a reseller. A right is not a way round a rule:
  closed records, locks, switches and "only one's own" are checked where they
  always were.
* Staff is given with a staff account (`give_staff`) and ends with it, never by
  self-registration or a password link.
* A right that opens another gives it.
* Nobody changes a role that holds more than they do, unless they manage roles
  AND give them.
* The last Super administrator stays; until one is named, the last
  administrator (somebody who may manage roles and give them) stays.

Nothing here commits. The route guards decide who may call; the commands still
refuse what nobody may do.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from typing import Final
from uuid import UUID

from sqlalchemy import Select, delete, func, or_, select
from sqlalchemy.orm import Session

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.employment import employment_road
from dotmac_kernel.models import (
    AccessHold,
    Party,
    PartyRoleGrant,
    PartyType,
    Role,
    RoleRight,
)
from dotmac_kernel.permissions import (
    STAFF_ROLE,
    STAFF_ROLE_NAME,
    SUPER_ROLE,
    SUPER_ROLE_NAME,
    active_permissions,
)

MANAGE_ROLES: Final = "access_admin.roles.manage"
GIVE_ROLES: Final = "access_admin.grants.manage"
_ADMINISTERING: Final = frozenset({MANAGE_ROLES, GIVE_ROLES})


class RoleRightsRefusal(RuntimeError):
    """A command refused. Nothing it did is kept."""


class LastAdministratorRefusal(RoleRightsRefusal):
    """It would leave nobody to administer the company."""


# ── The answer ──────────────────────────────────────────────────────────────


def _every_right() -> frozenset[str]:
    catalogue = active_permissions()
    return frozenset(
        code for code in catalogue.codes() if not catalogue.require(code).outsiders
    )


def codes_of_roles(
    db: Session, tenant_id: UUID, slugs: Iterable[str]
) -> frozenset[str]:
    """Every right the roles named ``slugs`` give. THE answer: what holds,
    what is offered and what a person may give all come from here. Codes
    stored for a module that is not composed stay listed, so that giving such a
    role still asks for them."""
    wanted = set(slugs)
    if not wanted:
        return frozenset()
    held = set(
        db.scalars(
            select(RoleRight.code)
            .join(
                Role,
                (Role.tenant_id == RoleRight.tenant_id)
                & (Role.id == RoleRight.role_id),
            )
            .where(RoleRight.tenant_id == tenant_id, Role.slug.in_(wanted))
        )
    )
    catalogue = active_permissions()
    held |= {
        code
        for code in catalogue.codes()
        if not held.isdisjoint(catalogue.openers(code))
    }
    if SUPER_ROLE in wanted:
        held |= _every_right()
    return frozenset(held)


def role_slugs(db: Session, tenant_id: UUID, party_id: UUID) -> list[str]:
    """The roles of an ACTIVE person or party."""
    return list(
        db.scalars(
            select(Role.slug)
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.tenant_id == Role.tenant_id)
                & (PartyRoleGrant.role_id == Role.id),
            )
            .join(
                Party,
                (Party.tenant_id == PartyRoleGrant.tenant_id)
                & (Party.id == PartyRoleGrant.party_id),
            )
            .where(
                Role.tenant_id == tenant_id,
                PartyRoleGrant.party_id == party_id,
                Party.is_active.is_(True),
            )
        )
    )


def reads_own_only(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    """A hold is on them under which no right counts but the way in. No role is
    taken."""
    now = datetime.now(UTC)
    return (
        db.scalar(
            select(AccessHold.id)
            .where(
                AccessHold.tenant_id == tenant_id,
                AccessHold.party_id == party_id,
                AccessHold.own_only.is_(True),
                AccessHold.lifted_at.is_(None),
                AccessHold.starts_at <= now,
                or_(AccessHold.ends_at.is_(None), AccessHold.ends_at > now),
            )
            .limit(1)
        )
        is not None
    )


def held_codes(db: Session, tenant_id: UUID, party_id: UUID) -> frozenset[str]:
    suspended = reads_own_only(db, tenant_id, party_id)
    held = codes_of_roles(db, tenant_id, role_slugs(db, tenant_id, party_id))
    if not suspended:
        return held
    catalogue = active_permissions()
    return frozenset(
        code
        for code in held
        if catalogue.is_declared(code) and catalogue.require(code).way_in
    )


def holds(db: Session, tenant_id: UUID, party_id: UUID, code: str) -> bool:
    return code in held_codes(db, tenant_id, party_id)


def roles_with(db: Session, tenant_id: UUID, code: str) -> tuple[str, ...]:
    """The names of the roles that give ``code``, for "who can do this"."""
    catalogue = active_permissions()
    if not catalogue.is_declared(code):  # no module here has it: nobody does
        return ()
    by = {code, *catalogue.openers(code)}
    found = set(
        db.scalars(
            select(Role.slug)
            .join(
                RoleRight,
                (RoleRight.tenant_id == Role.tenant_id)
                & (RoleRight.role_id == Role.id),
            )
            .where(Role.tenant_id == tenant_id, RoleRight.code.in_(by))
        )
    )
    if code in _every_right():
        found |= set(
            db.scalars(
                select(Role.slug).where(
                    Role.tenant_id == tenant_id, Role.slug == SUPER_ROLE
                )
            )
        )
    return tuple(sorted(found))


def sensitive_roles(db: Session, tenant_id: UUID) -> frozenset[str]:
    """Roles that reach a sensitive right: they need the second step unless the
    role's own rule says otherwise. The Super administrator always does."""
    catalogue = active_permissions()
    sensitive = [c for c in catalogue.codes() if catalogue.require(c).sensitive]
    found = set(
        db.scalars(
            select(Role.slug)
            .join(
                RoleRight,
                (RoleRight.tenant_id == Role.tenant_id)
                & (RoleRight.role_id == Role.id),
            )
            .where(Role.tenant_id == tenant_id, RoleRight.code.in_(sensitive))
        )
    )
    return frozenset(found | {SUPER_ROLE})


def current_staff(
    db: Session, tenant_id: UUID, *, code: str = ""
) -> Select[tuple[UUID, str]]:
    """``(id, name)`` of the active persons who are staff, and with ``code``
    only those who hold that right. What a picker of colleagues offers: never
    every person of the company, whose customers are persons too."""

    def holding(slugs: Iterable[str]) -> Select[tuple[UUID]]:
        return (
            select(PartyRoleGrant.party_id)
            .join(
                Role,
                (Role.tenant_id == PartyRoleGrant.tenant_id)
                & (Role.id == PartyRoleGrant.role_id),
            )
            .where(PartyRoleGrant.tenant_id == tenant_id, Role.slug.in_(tuple(slugs)))
        )

    found = select(Party.id, Party.display_name).where(
        Party.tenant_id == tenant_id,
        Party.party_type == PartyType.person,
        Party.is_active.is_(True),
        Party.id.in_(holding((STAFF_ROLE,))),
    )
    if code:
        found = found.where(Party.id.in_(holding(roles_with(db, tenant_id, code))))
    return found


def employed_people(db: Session, tenant_id: UUID) -> Select[tuple[UUID, str]]:
    """``(id, name)`` of the persons employed here, with a sign-in or without:
    what a loan or pay offers. Without the module that knows employments,
    current staff by role."""
    road = employment_road()
    if road is None:
        return current_staff(db, tenant_id)
    return select(Party.id, Party.display_name).where(
        Party.tenant_id == tenant_id,
        Party.party_type == PartyType.person,
        Party.id.in_(road.employed(db, tenant_id)),
    )


# ── Who administers ─────────────────────────────────────────────────────────


def _active_holders(db: Session, tenant_id: UUID, slugs: Iterable[str]) -> set[UUID]:
    return set(
        db.scalars(
            select(PartyRoleGrant.party_id)
            .join(
                Role,
                (Role.tenant_id == PartyRoleGrant.tenant_id)
                & (Role.id == PartyRoleGrant.role_id),
            )
            .join(
                Party,
                (Party.tenant_id == PartyRoleGrant.tenant_id)
                & (Party.id == PartyRoleGrant.party_id),
            )
            .where(
                PartyRoleGrant.tenant_id == tenant_id,
                Role.slug.in_(tuple(slugs)),
                Party.is_active.is_(True),
            )
        )
    )


def active_with(db: Session, tenant_id: UUID, code: str) -> set[UUID]:
    """Active people with a role that gives ``code``, and every Super
    administrator. Who may have it; `person_now.holders` says who has it now."""
    slugs = (*roles_with(db, tenant_id, code), SUPER_ROLE)
    return _active_holders(db, tenant_id, slugs)


def super_administrators(db: Session, tenant_id: UUID) -> set[UUID]:
    """Active people who hold Super administrator."""
    return _active_holders(db, tenant_id, (SUPER_ROLE,))


def is_super_administrator(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    return party_id in super_administrators(db, tenant_id)


def has_super_role(db: Session, tenant_id: UUID, party_id: UUID) -> bool:
    """Has the role, active or not: who is protected from others."""
    return (
        db.scalar(
            select(PartyRoleGrant.id)
            .join(
                Role,
                (Role.tenant_id == PartyRoleGrant.tenant_id)
                & (Role.id == PartyRoleGrant.role_id),
            )
            .where(
                PartyRoleGrant.tenant_id == tenant_id,
                PartyRoleGrant.party_id == party_id,
                Role.slug == SUPER_ROLE,
            )
            .limit(1)
        )
        is not None
    )


def require_may_act_on_super(
    db: Session, tenant_id: UUID, actor_id: UUID | None, party_id: UUID
) -> None:
    """Only a Super administrator acts on a Super administrator's sign-in,
    address, holds or roles."""
    if not has_super_role(db, tenant_id, party_id):
        return
    if actor_id is None or not is_super_administrator(db, tenant_id, actor_id):
        raise RoleRightsRefusal("Only a Super administrator may do this to one.")


def administrators(db: Session, tenant_id: UUID) -> set[UUID]:
    """Active people who may manage roles and give them. In an app that
    declares neither right (it has no role pages), whoever holds a sensitive
    right through a role, as before."""
    catalogue = active_permissions()
    if all(catalogue.is_declared(code) for code in _ADMINISTERING):
        managing = _active_holders(
            db, tenant_id, roles_with(db, tenant_id, MANAGE_ROLES)
        )
        giving = _active_holders(db, tenant_id, roles_with(db, tenant_id, GIVE_ROLES))
        return managing & giving
    sensitive = [c for c in catalogue.codes() if catalogue.require(c).sensitive]
    # A role that is only one right by its own name administers nothing.
    slugs = set(
        db.scalars(
            select(Role.slug)
            .join(
                RoleRight,
                (RoleRight.tenant_id == Role.tenant_id)
                & (RoleRight.role_id == Role.id),
            )
            .where(
                Role.tenant_id == tenant_id,
                RoleRight.code.in_(sensitive),
                RoleRight.code != Role.slug,
            )
        )
    )
    return _active_holders(db, tenant_id, slugs | {SUPER_ROLE})


def _held_people(db: Session, tenant_id: UUID) -> set[UUID]:
    """On leave or suspended, now or later."""
    return set(
        db.scalars(
            select(AccessHold.party_id).where(
                AccessHold.tenant_id == tenant_id,
                AccessHold.lifted_at.is_(None),
                or_(
                    AccessHold.ends_at.is_(None), AccessHold.ends_at > datetime.now(UTC)
                ),
            )
        )
    )


def lock_access(db: Session, tenant_id: UUID) -> None:
    """One change of who may do what at a time, per company. Take it after any
    person locks, never before."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            select(
                func.pg_advisory_xact_lock(func.hashtext(f"role_rights:{tenant_id}"))
            )
        )


@contextmanager
def keeping_an_administrator(db: Session, tenant_id: UUID) -> Iterator[None]:
    """Undo what is done inside if it leaves no Super administrator, or, where
    none is named yet, no administrator."""
    lock_access(db, tenant_id)
    supers = super_administrators(db, tenant_id)
    of = super_administrators if supers else administrators
    before = of(db, tenant_id)
    unheld = before - _held_people(db, tenant_id)
    with db.begin_nested():
        yield
        db.flush()
        after = of(db, tenant_id)
        if (before and not after) or (
            unheld and not after - _held_people(db, tenant_id)
        ):
            raise LastAdministratorRefusal(
                "this would leave nobody to administer the company"
            )


# ── Changing a role ─────────────────────────────────────────────────────────


def require_may_change_role(
    db: Session, tenant_id: UUID, actor_id: UUID, slug: str, *, adding: str = ""
) -> frozenset[str]:
    """The actor's rights, when they may change the role named ``slug``."""
    mine = held_codes(db, tenant_id, actor_id)
    if slug == SUPER_ROLE:
        if not is_super_administrator(db, tenant_id, actor_id):
            raise RoleRightsRefusal("Only a Super administrator may change this role.")
    elif not _ADMINISTERING <= mine:
        conferred = codes_of_roles(db, tenant_id, (slug,))
        if not conferred | ({adding} if adding else set()) <= mine:
            raise RoleRightsRefusal("The role holds more than you do.")
    return mine


def _role(db: Session, tenant_id: UUID, role_id: UUID) -> Role:
    role = db.scalar(
        select(Role).where(Role.tenant_id == tenant_id, Role.id == role_id)
    )
    if role is None:
        raise RoleRightsRefusal("The role is not there.")
    if role.slug == SUPER_ROLE:
        raise RoleRightsRefusal(
            "The Super administrator has every right; none is added or taken."
        )
    return role


def _record(
    db: Session,
    tenant_id: UUID,
    actor_id: UUID,
    action: str,
    role: Role,
    code: str,
    reason: str,
) -> None:
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="user",
        actor_id=str(actor_id),
        actor_party_id=actor_id,
        action=action,
        entity_type="role",
        entity_id=str(role.id),
        details={"role": role.slug, "right": code, "reason": reason},
    )


def _stored(db: Session, tenant_id: UUID, role_id: UUID, code: str) -> bool:
    return (
        db.scalar(
            select(RoleRight.id).where(
                RoleRight.tenant_id == tenant_id,
                RoleRight.role_id == role_id,
                RoleRight.code == code,
            )
        )
        is not None
    )


def give_right(
    db: Session,
    *,
    tenant_id: UUID,
    role_id: UUID,
    code: str,
    actor_party_id: UUID,
    reason: str = "",
) -> bool:
    """Add one right to one role. False: it had it already."""
    lock_access(db, tenant_id)
    role = _role(db, tenant_id, role_id)
    spec = active_permissions().require(code)
    if spec.outsiders:
        raise RoleRightsRefusal("This right is an outsider's, given to no role.")
    if role.retired_at is not None:
        raise RoleRightsRefusal("A retired role is given nothing.")
    mine = require_may_change_role(
        db, tenant_id, actor_party_id, role.slug, adding=code
    )
    if MANAGE_ROLES not in mine:
        raise RoleRightsRefusal("Only somebody who manages roles changes them.")
    reason = reason.strip()[:400]
    if spec.nobodys and not reason:
        raise RoleRightsRefusal("This right is given only with a reason.")
    if _stored(db, tenant_id, role_id, code):
        return False
    db.add(RoleRight(tenant_id=tenant_id, role_id=role_id, code=code))
    db.flush()
    _record(
        db, tenant_id, actor_party_id, "access.role_right_given", role, code, reason
    )
    return True


def take_right(
    db: Session,
    *,
    tenant_id: UUID,
    role_id: UUID,
    code: str,
    actor_party_id: UUID,
    reason: str = "",
) -> bool:
    """Take one right from one role. False: it did not have it."""
    lock_access(db, tenant_id)
    role = _role(db, tenant_id, role_id)
    mine = require_may_change_role(db, tenant_id, actor_party_id, role.slug)
    if MANAGE_ROLES not in mine:
        raise RoleRightsRefusal("Only somebody who manages roles changes them.")
    if not _stored(db, tenant_id, role_id, code):
        return False
    with keeping_an_administrator(db, tenant_id):
        db.execute(
            delete(RoleRight).where(
                RoleRight.tenant_id == tenant_id,
                RoleRight.role_id == role_id,
                RoleRight.code == code,
            )
        )
        _record(
            db,
            tenant_id,
            actor_party_id,
            "access.role_right_taken",
            role,
            code,
            reason.strip()[:400],
        )
    return True


def _own_role(db: Session, tenant_id: UUID, slug: str, name: str) -> Role:
    role = db.scalar(select(Role).where(Role.tenant_id == tenant_id, Role.slug == slug))
    if role is None:
        role = Role(tenant_id=tenant_id, slug=slug, name=name)
        db.add(role)
        db.flush()
    return role


def give_staff(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    road: str,
    actor_party_id: UUID | None = None,
) -> bool:
    """Give Staff to somebody who is getting a staff account. ``road`` says how
    (recorded). Only for the roads that make somebody staff: the invitation
    from the staff record, an administrator making the account, the first
    account of a company, an outside provider whose people are all staff.
    False: they had it."""
    lock_access(db, tenant_id)
    person = db.scalar(
        select(Party.id).where(
            Party.tenant_id == tenant_id,
            Party.id == party_id,
            Party.party_type == PartyType.person,
        )
    )
    if person is None:
        raise RoleRightsRefusal("Only a person is staff.")
    role = _own_role(db, tenant_id, STAFF_ROLE, STAFF_ROLE_NAME)
    held = db.scalar(
        select(PartyRoleGrant.id).where(
            PartyRoleGrant.tenant_id == tenant_id,
            PartyRoleGrant.party_id == party_id,
            PartyRoleGrant.role_id == role.id,
        )
    )
    if held is not None:
        return False
    db.add(PartyRoleGrant(tenant_id=tenant_id, party_id=party_id, role_id=role.id))
    db.flush()
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service" if actor_party_id is None else "user",
        actor_id="staff_account" if actor_party_id is None else str(actor_party_id),
        actor_party_id=actor_party_id,
        action="access.staff_given",
        entity_type="party",
        entity_id=str(party_id),
        details={"road": road},
    )
    return True


def take_staff(
    db: Session,
    *,
    tenant_id: UUID,
    party_id: UUID,
    why: str,
    actor_party_id: UUID | None = None,
) -> bool:
    """Somebody leaves: end their Staff role and every other role of staff.

    The roles ended are written into the history, so a return can show what
    they had; nothing is given back by itself. A role holding only outsiders'
    rights (they may still be a customer) stays. Sessions and sign-ins are the
    caller's to end. Never the last Super administrator, and only a Super
    administrator takes a Super administrator's roles: both refuse.
    False: they held none."""
    from dotmac_kernel.identity_storage import end_grants

    if not why.strip():
        raise RoleRightsRefusal("Say why.")
    lock_access(db, tenant_id)
    require_may_act_on_super(db, tenant_id, actor_party_id, party_id)
    catalogue = active_permissions()
    held = db.execute(
        select(PartyRoleGrant, Role)
        .join(
            Role,
            (Role.tenant_id == PartyRoleGrant.tenant_id)
            & (Role.id == PartyRoleGrant.role_id),
        )
        .where(
            PartyRoleGrant.tenant_id == tenant_id,
            PartyRoleGrant.party_id == party_id,
        )
    ).all()
    ending = []
    for grant, role in held:
        codes = db.scalars(
            select(RoleRight.code).where(
                RoleRight.tenant_id == tenant_id, RoleRight.role_id == role.id
            )
        ).all()
        outsiders_only = bool(codes) and all(
            catalogue.is_declared(code) and catalogue.require(code).outsiders
            for code in codes
        )
        if role.slug in (STAFF_ROLE, SUPER_ROLE) or not outsiders_only:
            ending.append((grant, role.slug))
    if not ending:
        return False
    with keeping_an_administrator(db, tenant_id):
        end_grants(
            db,
            tenant_id=tenant_id,
            grant_ids=tuple(grant.id for grant, _slug in ending),
            ended_by=actor_party_id,
            job="" if actor_party_id else "role_rights.take_staff",
        )
        for grant, _slug in ending:
            db.expunge(grant)
    write_audit_event(
        db,
        tenant_id=tenant_id,
        actor_type="service" if actor_party_id is None else "user",
        actor_id="staff_account" if actor_party_id is None else str(actor_party_id),
        actor_party_id=actor_party_id,
        action="access.staff_taken",
        entity_type="party",
        entity_id=str(party_id),
        details={"reason": why.strip(), "roles": sorted(slug for _, slug in ending)},
    )
    return True


def super_role(db: Session, tenant_id: UUID) -> Role:
    """The company's Super administrator role, made on first need. It gives
    nobody anything by itself."""
    return _own_role(db, tenant_id, SUPER_ROLE, SUPER_ROLE_NAME)


__all__ = [
    "current_staff",
    "employed_people",
    "GIVE_ROLES",
    "MANAGE_ROLES",
    "LastAdministratorRefusal",
    "RoleRightsRefusal",
    "administrators",
    "codes_of_roles",
    "give_right",
    "give_staff",
    "has_super_role",
    "held_codes",
    "holds",
    "is_super_administrator",
    "keeping_an_administrator",
    "lock_access",
    "require_may_act_on_super",
    "require_may_change_role",
    "role_slugs",
    "roles_with",
    "sensitive_roles",
    "super_administrators",
    "super_role",
    "take_right",
    "take_staff",
]
