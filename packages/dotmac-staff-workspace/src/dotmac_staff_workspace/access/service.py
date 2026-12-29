"""Access administration over the kernel identity tables.

Every mutation here runs in ONE conflict SAVEPOINT of the caller's transaction,
takes the kernel's Party-first lock order, uses the kernel `identity_admin`
commands for people, grants, sessions and roles, and writes its audit events
before the SAVEPOINT is released. So a failure anywhere (including the audit
write) rolls the whole operation back, and the request's transaction never
commits half a leaver revoke.

Order inside a savepoint matters: the `identity_admin` commands refuse pending
ORM state (`db.new`/`dirty`/`deleted`), so audit rows come AFTER the command
calls.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from typing import Final, NamedTuple
from uuid import UUID, uuid4

from dotmac_kernel import address_confirmation, second_factor, sessions
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.field_cleaning import clean_email
from dotmac_kernel.identity import person_display_name
from dotmac_kernel.identity_admin import (
    IdentityAdminRefusal,
    NewPersonValues,
    PartyFact,
    RoleFact,
    create_tenant_role,
    ensure_code_role,
    ensure_grant,
    find_party_normalized_email,
    lock_grants,
    lock_parties,
    remove_grants,
    rename_tenant_role,
    revoke_party_sessions,
    set_party_active,
)
from dotmac_kernel.identity_admin import create_person as _create_person
from dotmac_kernel.models import (
    Party,
    PartyPerson,
    PartyRoleGrant,
    PartyType,
    Role,
    Tenant,
)
from dotmac_kernel.permissions import SUPER_ROLE, active_permissions
from dotmac_kernel.query import apply_pagination, escape_like
from dotmac_kernel.record_versions import require_seen, row_version
from dotmac_kernel.role_rights import (
    RoleRightsRefusal,
    codes_of_roles,
    give_staff,
    has_super_role,
    lock_access,
    require_may_act_on_super,
    require_may_change_role,
)
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import Select, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_staff_workspace.access import people, provisioning
from dotmac_staff_workspace.access.roles import (
    CodeRole,
    SodWarning,
    code_role_slugs,
    code_roles,
    hidden_rights,
    sod_warnings,
    validate_composition,
)

PROVISION_REASON = "admin_provisioned"


class UserRow(NamedTuple):
    id: UUID
    email: str | None
    display_name: str
    first_name: str
    last_name: str
    is_active: bool
    roles: tuple[str, ...]


class RoleRow(NamedTuple):
    slug: str
    name: str
    id: UUID | None
    kind: str  # "code" | "tenant" | "every" (Super administrator)
    read_only: bool
    permission_codes: tuple[str, ...]
    holders: int
    retired: bool = False
    etag: str = ""


class CreatedUser(NamedTuple):
    user: UserRow
    recovery_intent_ref: str


class GrantOutcome(NamedTuple):
    party_id: UUID
    role_id: UUID
    role_slug: str
    warnings: tuple[SodWarning, ...]


class RevokeOutcome(NamedTuple):
    party_id: UUID
    grants_revoked: int
    sessions_revoked: int
    deactivated: bool


class SystemClose(NamedTuple):
    """Access closed because another application said so, with nobody signed
    in. What is recorded in place of a person: it is never written as one."""

    source_application: str
    connection_id: UUID
    version: str
    last_day: date
    #: The person who linked the two records, as a fact, not as the one who acted.
    linked_by: UUID | None


_CLOSING_JOB: Final = "staff_feed"


def _audit(
    db: Session,
    tenant: Tenant,
    actor: Party | SystemClose,
    action: str,
    entity_type: str,
    entity_id: str,
    details: dict[str, object],
) -> None:
    if isinstance(actor, SystemClose):
        write_audit_event(
            db,
            tenant_id=tenant.id,
            actor_type="service",
            actor_id=_CLOSING_JOB,
            source_application=actor.source_application,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            details={
                **details,
                "connection_id": str(actor.connection_id),
                "version": actor.version,
                "last_day": actor.last_day.isoformat(),
                "linked_by": str(actor.linked_by) if actor.linked_by else None,
            },
        )
        return
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_party_id=actor.id,
        actor_type="user",
        actor_id=str(actor.id),
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
    )


# ── Reads ───────────────────────────────────────────────────────────────────


def _role_slugs_by_party(
    db: Session, tenant: Tenant, party_ids: Sequence[UUID]
) -> dict[UUID, list[str]]:
    if not party_ids:
        return {}
    rows = db.execute(
        select(PartyRoleGrant.party_id, Role.slug)
        .join(
            Role,
            (Role.id == PartyRoleGrant.role_id)
            & (Role.tenant_id == PartyRoleGrant.tenant_id),
        )
        .where(PartyRoleGrant.tenant_id == tenant.id)
        .where(PartyRoleGrant.party_id.in_(party_ids))
        .order_by(Role.slug)
    ).all()
    out: dict[UUID, list[str]] = {}
    for party_id, slug in rows:
        out.setdefault(party_id, []).append(slug)
    return out


def _search(tenant: Tenant, q: str | None) -> Select[tuple[Party, PartyPerson]]:
    stmt = (
        select(Party, PartyPerson)
        .join(PartyPerson, PartyPerson.party_id == Party.id)
        .where(Party.tenant_id == tenant.id, Party.party_type == PartyType.person)
    )
    if q:
        like = f"%{escape_like(q)}%"
        stmt = stmt.where(
            or_(
                Party.display_name.ilike(like, escape="\\"),
                Party.email.ilike(like, escape="\\"),
            )
        )
    return stmt


def list_users(
    db: Session, tenant: Tenant, *, q: str | None, limit: int, offset: int
) -> list[UserRow]:
    stmt = apply_pagination(
        _search(tenant, q).order_by(Party.display_name.asc(), Party.id.asc()),
        limit=limit,
        offset=offset,
    )
    rows = db.execute(stmt).all()
    roles = _role_slugs_by_party(db, tenant, [party.id for party, _ in rows])
    return [
        UserRow(
            party.id,
            party.email,
            party.display_name,
            person.first_name,
            person.last_name,
            party.is_active,
            tuple(roles.get(party.id, ())),
        )
        for party, person in rows
    ]


def get_user(db: Session, tenant: Tenant, party_id: UUID) -> UserRow:
    row = db.execute(_search(tenant, None).where(Party.id == party_id)).first()
    if row is None:
        raise NotFoundError("User not found")
    party, person = row
    roles = _role_slugs_by_party(db, tenant, [party.id])
    return UserRow(
        party.id,
        party.email,
        party.display_name,
        person.first_name,
        person.last_name,
        party.is_active,
        tuple(roles.get(party.id, ())),
    )


def list_roles(db: Session, tenant: Tenant) -> list[RoleRow]:
    """Tenant roles plus assembly-declared code roles (read-only).

    A code role that already has a tenant row is reported once, as `code`, with
    its row id and holder count.
    """
    declared = {role.slug: role for role in code_roles()}
    holders: dict[UUID, int] = {}
    for role_id, count in db.execute(
        select(PartyRoleGrant.role_id, func.count())
        .where(PartyRoleGrant.tenant_id == tenant.id)
        .group_by(PartyRoleGrant.role_id)
    ).all():
        holders[role_id] = int(count)
    stored = list(
        db.scalars(
            select(Role).where(Role.tenant_id == tenant.id).order_by(Role.slug)
        ).all()
    )
    shown = active_permissions().codes() - hidden_rights()
    rows: list[RoleRow] = []
    seen: set[str] = set()
    for role in stored:
        code: CodeRole | None = declared.get(role.slug)
        seen.add(role.slug)
        every = role.slug == SUPER_ROLE
        rows.append(
            RoleRow(
                role.slug,
                role.name,
                role.id,
                "every" if every else "code" if code else "tenant",
                every or code is not None,
                ()
                if every
                else tuple(sorted(codes_of_roles(db, tenant.id, (role.slug,)) & shown)),
                int(holders.get(role.id, 0)),
                role.retired_at is not None,
                row_version(role),
            )
        )
    for slug, code in sorted(declared.items()):
        if slug not in seen:
            rows.append(
                RoleRow(slug, slug, None, "code", True, code.permission_codes, 0)
            )
    return rows


def composition_check(permission_codes: Sequence[str]) -> tuple[str, ...]:
    """Refuse any undeclared permission. Validation only: see `roles.py`."""
    return validate_composition(permission_codes)


# ── Roles ───────────────────────────────────────────────────────────────────


def create_role(
    db: Session, tenant: Tenant, actor: Party, *, slug: str, name: str
) -> RoleFact:
    """Create a tenant role through the kernel command, which refuses a slug a
    declared permission binds (a code role is assembly-owned)."""
    try:
        with conflict_savepoint(db):
            try:
                role = create_tenant_role(db, tenant_id=tenant.id, slug=slug, name=name)
            except IdentityAdminRefusal as exc:
                raise ConflictError(str(exc)) from exc
            _audit(
                db,
                tenant,
                actor,
                "access_admin.role.create",
                "role",
                str(role.id),
                {"slug": slug},
            )
    except IntegrityError as exc:
        raise ConflictError("Role already exists") from exc
    return role


def require_role_seen(db: Session, tenant: Tenant, role_id: UUID, given: str) -> None:
    role = db.scalar(
        select(Role).where(Role.tenant_id == tenant.id, Role.id == role_id)
    )
    if role is None:
        raise NotFoundError("Role not found")
    require_seen(db, role, given)


def role_version(db: Session, role_id: UUID) -> str:
    return row_version(db.get(Role, role_id))


def rename_role(
    db: Session, tenant: Tenant, actor: Party, *, role_id: UUID, name: str
) -> RoleFact:
    with conflict_savepoint(db):
        previous = db.scalar(
            select(Role.name).where(Role.tenant_id == tenant.id, Role.id == role_id)
        )
        if previous is None:
            raise NotFoundError("Role not found")
        try:
            role = rename_tenant_role(
                db, tenant_id=tenant.id, role_id=role_id, name=name
            )
        except IdentityAdminRefusal as exc:
            raise ConflictError(str(exc)) from exc
        _audit(
            db,
            tenant,
            actor,
            "access_admin.role.rename",
            "role",
            str(role.id),
            {"slug": role.slug, "previous_name": previous},
        )
    return role


def _retirable(db: Session, tenant: Tenant, role_id: UUID, retiring: bool) -> Role:
    """The role, locked. A role a module declares is never retired; one retired
    before a module declared it can be used again."""
    role = db.scalar(
        select(Role)
        .where(Role.tenant_id == tenant.id, Role.id == role_id)
        .with_for_update()
    )
    if role is None:
        raise NotFoundError("Role not found")
    if retiring and role.slug in code_role_slugs():
        raise ConflictError("A role a module declares stays")
    return role


def role_holders(db: Session, tenant: Tenant, role_id: UUID) -> list[str]:
    """Who has the role, by name: shown before it is retired."""
    return list(
        db.scalars(
            select(Party.display_name)
            .join(
                PartyRoleGrant,
                (PartyRoleGrant.tenant_id == Party.tenant_id)
                & (PartyRoleGrant.party_id == Party.id),
            )
            .where(Party.tenant_id == tenant.id, PartyRoleGrant.role_id == role_id)
            .order_by(Party.display_name)
        ).all()
    )


def set_retired(
    db: Session, tenant: Tenant, actor: Party, *, role_id: UUID, retired: bool
) -> None:
    role = _retirable(db, tenant, role_id, retired)
    if (role.retired_at is not None) == retired:
        raise ConflictError(
            "The role is retired already" if retired else "The role is in use"
        )
    role.retired_at = datetime.now(UTC) if retired else None
    db.flush()
    _audit(
        db,
        tenant,
        actor,
        "access_admin.role.retire" if retired else "access_admin.role.restore",
        "role",
        str(role.id),
        {"slug": role.slug, "holders": len(role_holders(db, tenant, role.id))},
    )


#: Said for an address nobody can write to.
NOT_AN_ADDRESS: Final = "That is not an e-mail address"


# ── Users ───────────────────────────────────────────────────────────────────


def create_user(
    db: Session,
    tenant: Tenant,
    actor: Party,
    *,
    email: str,
    first_name: str,
    last_name: str,
) -> CreatedUser:
    """Create a person and provision a credential nobody is told.

    Goes through `CredentialLifecycle.provision`: no password parameter exists,
    and the receipt carries only the recovery intent reference.
    """
    if not email.strip():
        raise BadRequestError("Email is required")
    try:
        # the address book's own rule: what it can't read is refused in words
        normalized = clean_email(email)
    except ValueError:
        raise BadRequestError(NOT_AN_ADDRESS) from None
    now = datetime.now(UTC)
    party_id = uuid4()
    credential_id = uuid4()
    try:
        with conflict_savepoint(db):
            if (
                find_party_normalized_email(
                    db, tenant_id=tenant.id, normalized_email=normalized
                )
                is not None
            ):
                raise ConflictError("Email already registered")
            # Somebody known by this address without an account, a new staff
            # member for one: a second person here would keep signing in after
            # the first one left.
            book = address_confirmation.book()
            if book and book.with_address:
                if book.with_address(db, tenant.id, normalized):
                    raise ConflictError("Already here: invite them from their record")
            _create_person(
                db,
                values=NewPersonValues(
                    id=party_id,
                    tenant_id=tenant.id,
                    email=normalized,
                    display_name=person_display_name(first_name, last_name),
                    first_name=first_name,
                    last_name=last_name,
                    is_active=True,
                    custom_fields={},
                    created_at=now,
                    updated_at=now,
                ),
            )
            # An account an administrator makes is a staff account.
            give_staff(
                db,
                tenant_id=tenant.id,
                party_id=party_id,
                road="account_made",
                actor_party_id=actor.id,
            )
            lifecycle = provisioning.build_lifecycle(db, tenant.id, actor.id)
            subject = provisioning.CredentialSubjectRef(
                application=provisioning.APPLICATION,
                principal_kind=provisioning.PRINCIPAL_KIND,
                principal_ref=str(party_id),
                credential_ref=str(credential_id),
            )
            receipt = lifecycle.provision(
                subject,
                reason_code=PROVISION_REASON,
                correlation_ref=str(uuid4()),
            )
            _audit(
                db,
                tenant,
                actor,
                "access_admin.user.create",
                "party",
                str(party_id),
                {"recovery_intent_ref": receipt.recovery_intent_ref},
            )
    except IntegrityError as exc:
        raise ConflictError("Email already registered") from exc
    return CreatedUser(get_user(db, tenant, party_id), receipt.recovery_intent_ref)


def _locked_person(db: Session, tenant: Tenant, party_id: UUID) -> PartyFact:
    try:
        found = lock_parties(db, tenant_id=tenant.id, party_ids=(party_id,))
    except IdentityAdminRefusal as exc:
        # Absent or another tenant's party: the kernel refuses rather than
        # returning a shorter tuple. Same answer as "not found".
        raise NotFoundError("User not found") from exc
    if len(found) != 1 or found[0].party_type != PartyType.person:
        raise NotFoundError("User not found")
    return found[0]


def _set_active(db: Session, tenant: Tenant, party_id: UUID, active: bool) -> None:
    """The flag changes only through the kernel command (party lock held)."""
    try:
        set_party_active(db, tenant_id=tenant.id, party_id=party_id, active=active)
    except IdentityAdminRefusal as exc:
        raise ConflictError(str(exc)) from exc


def _refuse_self(actor: Party, party_id: UUID, what: str) -> None:
    if actor.id == party_id:
        raise ConflictError(f"You cannot {what} your own account")


def _refuse_stronger(
    db: Session, tenant: Tenant, actor: Party, party_id: UUID, checked: bool
) -> None:
    """``checked`` is False only for the staff records' own roads (a leaver, a
    suspension), which run under their own right; a Super administrator is
    closed to them all the same."""
    if checked:
        people.require_may_act_on(db, tenant, actor, party_id)
        return
    try:
        require_may_act_on_super(db, tenant.id, actor.id, party_id)
    except RoleRightsRefusal as exc:
        raise ConflictError(str(exc)) from exc


def deactivate_user(
    db: Session, tenant: Tenant, actor: Party, *, party_id: UUID, checked: bool = True
) -> UserRow:
    """Mark a person inactive and end every session; grants are kept.

    The kernel now honours `Party.is_active` at login, in session
    authentication and in role evaluation, so the flag alone cuts access and
    deactivation is a reversible suspension. Reactivation restores the grants
    the person still holds; use `leaver_revoke` to remove them.
    """
    _refuse_self(actor, party_id, "deactivate")
    with conflict_savepoint(db):
        fact = _locked_person(db, tenant, party_id)
        _refuse_stronger(db, tenant, actor, party_id, checked)
        people.end_access(db, tenant_id=tenant.id, party_id=party_id)
        if not fact.is_active:
            raise ConflictError("User is already inactive")
        revoked = revoke_party_sessions(
            db,
            tenant_id=tenant.id,
            party_id=party_id,
            session_ids=None,
            revoked_at=datetime.now(UTC),
        )
        _set_active(db, tenant, party_id, False)
        _audit(
            db,
            tenant,
            actor,
            "access_admin.user.deactivate",
            "party",
            str(party_id),
            {"sessions_revoked": len(revoked)},
        )
    return get_user(db, tenant, party_id)


def reactivate_user(
    db: Session, tenant: Tenant, actor: Party, *, party_id: UUID
) -> UserRow:
    """Flag only: no grant is added. Grants kept through a deactivation become
    effective again, so the audit row records how many the person holds."""
    with conflict_savepoint(db):
        fact = _locked_person(db, tenant, party_id)
        _refuse_stronger(db, tenant, actor, party_id, True)
        if fact.is_active:
            raise ConflictError("User is already active")
        held = lock_grants(db, tenant_id=tenant.id, party_ids=(party_id,))
        slug_by_role: dict[UUID, str] = {}
        for rid, slug in db.execute(
            select(Role.id, Role.slug).where(Role.tenant_id == tenant.id)
        ).all():
            slug_by_role[rid] = slug
        restored = [
            {
                "role_id": str(grant.role_id),
                "role_slug": slug_by_role.get(grant.role_id, ""),
            }
            for grant in held
        ]
        _set_active(db, tenant, party_id, True)
        _audit(
            db,
            tenant,
            actor,
            "access_admin.user.reactivate",
            "party",
            str(party_id),
            {"grants_held": len(held), "restored_roles": restored},
        )
    return get_user(db, tenant, party_id)


def leaver_revoke(
    db: Session,
    tenant: Tenant,
    actor: Party | SystemClose,
    *,
    party_id: UUID,
    deactivate: bool = True,
    checked: bool = True,
) -> RevokeOutcome:
    """Revoke ALL grants and ALL sessions of one person in ONE transaction.

    One conflict SAVEPOINT: the party is locked first, then its grants; the
    grants are removed and the sessions revoked through the kernel
    `identity_admin` commands (which lock the session cohort themselves); then
    the party flag and the audit rows (one per grant, plus a summary) are
    written. Any failure, including the audit write, rolls the whole operation
    back, so a leaver is never left half-revoked.
    The next request carrying one of that person's tokens fails authentication.

    With a ``SystemClose`` no person acts: a Super administrator is still
    refused here, so that one is left to a person.
    """
    person = None if isinstance(actor, SystemClose) else actor
    if person is not None:
        _refuse_self(person, party_id, "revoke")
    with conflict_savepoint(db):
        _locked_person(db, tenant, party_id)
        lock_access(db, tenant.id)
        if has_super_role(db, tenant.id, party_id):
            # Taking that role is its own act, with a reason.
            raise ConflictError("Take Super administrator from this person first")
        if person is not None:
            _refuse_stronger(db, tenant, person, party_id, checked)
        grants = lock_grants(db, tenant_id=tenant.id, party_ids=(party_id,))
        role_slugs: dict[UUID, str] = {}
        for rid, slug in db.execute(
            select(Role.id, Role.slug).where(Role.tenant_id == tenant.id)
        ).all():
            role_slugs[rid] = slug
        try:
            removed = remove_grants(
                db,
                tenant_id=tenant.id,
                party_id=party_id,
                expected=grants,
                ended_by=None if person is None else person.id,
                job="" if person is not None else _CLOSING_JOB,
            )
        except IdentityAdminRefusal as exc:
            raise ConflictError(str(exc)) from exc
        revoked = revoke_party_sessions(
            db,
            tenant_id=tenant.id,
            party_id=party_id,
            session_ids=None,
            revoked_at=datetime.now(UTC),
        )
        people.end_access(db, tenant_id=tenant.id, party_id=party_id)
        if deactivate:
            _set_active(db, tenant, party_id, False)
        for grant in removed:
            _audit(
                db,
                tenant,
                actor,
                "access_admin.grant.revoke",
                "party",
                str(party_id),
                {
                    "role_id": str(grant.role_id),
                    "role_slug": role_slugs.get(grant.role_id, ""),
                    "via": "leaver_revoke",
                },
            )
        _audit(
            db,
            tenant,
            actor,
            "access_admin.user.leaver_revoke",
            "party",
            str(party_id),
            {
                "grants_revoked": len(removed),
                "sessions_revoked": len(revoked),
                "deactivated": deactivate,
            },
        )
    return RevokeOutcome(party_id, len(removed), len(revoked), deactivate)


def close_leaver(
    db: Session,
    tenant: Tenant,
    actor: Party | SystemClose,
    *,
    party_id: UUID,
    deactivate: bool,
) -> bool:
    """The one road for somebody who left, whoever says so. ``True`` where they
    are a Super administrator: every sign-in and session ends and the role
    stays for another one to take away. The last one is refused."""
    if has_super_role(db, tenant.id, party_id):
        # Always off: somebody who signs in only through an outside provider has
        # no password here and would sign in again with every right.
        end_sign_in(db, tenant, actor, party_id=party_id, deactivate=True)
        return True
    leaver_revoke(
        db,
        tenant,
        actor,
        party_id=party_id,
        deactivate=deactivate,
        checked=False,
    )
    return False


def end_sign_in(
    db: Session,
    tenant: Tenant,
    actor: Party | SystemClose,
    *,
    party_id: UUID,
    deactivate: bool,
) -> None:
    """A Super administrator leaves: every sign-in and session ends on the day,
    the roles stay until another Super administrator takes them away. Sign-in
    and role are two things; the last administrator's sign-in is still kept."""
    if not isinstance(actor, SystemClose):
        _refuse_self(actor, party_id, "revoke")
    with conflict_savepoint(db):
        _locked_person(db, tenant, party_id)
        lock_access(db, tenant.id)
        revoked = revoke_party_sessions(
            db,
            tenant_id=tenant.id,
            party_id=party_id,
            session_ids=None,
            revoked_at=datetime.now(UTC),
        )
        people.end_access(db, tenant_id=tenant.id, party_id=party_id)
        if deactivate:
            _set_active(db, tenant, party_id, False)
        _audit(
            db,
            tenant,
            actor,
            "access_admin.user.leaver_revoke",
            "party",
            str(party_id),
            {
                "grants_revoked": 0,
                "sessions_revoked": len(revoked),
                "deactivated": deactivate,
            },
        )


# ── Grants ──────────────────────────────────────────────────────────────────


def grant_role(
    db: Session,
    tenant: Tenant,
    actor: Party,
    *,
    party_id: UUID,
    role_id: UUID | None = None,
    code_slug: str | None = None,
    reason: str = "",
) -> GrantOutcome:
    """Grant a role (audited). SoD pairs produce WARNINGS, never a refusal.

    Super administrator is given by one of them only, with a reason.

    Granting yourself a role is refused: it is the escalation path once a
    custom role can hold `access_admin.grants.manage`. Only the full
    administrator may, and it is recorded as such: nothing needs a second
    person.
    """
    if not people.is_full_administrator(people.held_codes(db, tenant.id, actor.id)):
        _refuse_self(actor, party_id, "grant a role to")
    with conflict_savepoint(db):
        fact = _locked_person(db, tenant, party_id)
        lock_access(db, tenant.id)
        if not fact.is_active:
            raise ConflictError("Cannot grant a role to an inactive user")
        if role_id is None:
            # A role declared in code gets its row the first time it is given.
            if code_slug not in {role.slug for role in code_roles()}:
                raise NotFoundError("Party or role not found")
            try:
                made = ensure_code_role(db, tenant_id=tenant.id, slug=code_slug)
            except IdentityAdminRefusal as exc:
                raise ConflictError(str(exc)) from exc
            role_id = made.id
        role = db.scalars(
            select(Role).where(Role.tenant_id == tenant.id, Role.id == role_id)
        ).first()
        if role is None:
            raise NotFoundError("Party or role not found")
        if role.retired_at is not None:
            raise ConflictError("A retired role is given to nobody")
        mine = people.held_codes(db, tenant.id, actor.id)
        reason = reason.strip()[:400]
        if role.slug == SUPER_ROLE and not reason:
            raise ConflictError("Super administrator is given only with a reason")
        # giving a role gives what it holds, a right held by nobody too
        catalogue = active_permissions()
        if not reason and any(
            catalogue.is_declared(code) and catalogue.require(code).nobodys
            for code in codes_of_roles(db, tenant.id, (role.slug,))
        ):
            raise ConflictError("This role holds a right held by nobody: say why")
        beyond = sorted(codes_of_roles(db, tenant.id, (role.slug,)) - mine)
        if beyond and not people.is_full_administrator(mine):
            raise ConflictError("You cannot give more than you hold")
        existing = lock_grants(db, tenant_id=tenant.id, party_ids=(party_id,))
        if any(grant.role_id == role_id for grant in existing):
            raise ConflictError("Role already assigned")
        held = [
            slug
            for rid, slug in db.execute(
                select(Role.id, Role.slug).where(Role.tenant_id == tenant.id)
            ).all()
            if rid in {grant.role_id for grant in existing}
        ]
        warnings = sod_warnings([*held, role.slug])
        try:
            ensure_grant(
                db,
                tenant_id=tenant.id,
                party_id=party_id,
                role_id=role_id,
                super_actor_id=actor.id,
            )
        except IdentityAdminRefusal as exc:
            raise ConflictError(str(exc)) from exc
        _audit(
            db,
            tenant,
            actor,
            "access_admin.grant.add",
            "party",
            str(party_id),
            {
                "role_id": str(role_id),
                "role_slug": role.slug,
                "sod_warnings": [list(w.roles) for w in warnings],
                "beyond_own_rights": beyond,
                "to_self": actor.id == party_id,
                "reason": reason,
            },
        )
    return GrantOutcome(party_id, role_id, role.slug, warnings)


def revoke_grant(
    db: Session,
    tenant: Tenant,
    actor: Party,
    *,
    party_id: UUID,
    role_id: UUID,
    reason: str = "",
) -> None:
    _refuse_self(actor, party_id, "revoke a role from")
    with conflict_savepoint(db):
        _locked_person(db, tenant, party_id)
        grants = lock_grants(db, tenant_id=tenant.id, party_ids=(party_id,))
        match = tuple(grant for grant in grants if grant.role_id == role_id)
        if not match:
            raise NotFoundError("Grant not found")
        slug = db.scalar(
            select(Role.slug).where(Role.tenant_id == tenant.id, Role.id == role_id)
        )
        lock_access(db, tenant.id)
        reason = reason.strip()[:400]
        if slug == SUPER_ROLE and not reason:
            raise ConflictError("Super administrator is taken only with a reason")
        _refuse_stronger(db, tenant, actor, party_id, True)
        try:
            remove_grants(
                db,
                tenant_id=tenant.id,
                party_id=party_id,
                expected=match,
                super_actor_id=actor.id,
                ended_by=actor.id,
            )
        except IdentityAdminRefusal as exc:
            raise ConflictError(str(exc)) from exc
        _audit(
            db,
            tenant,
            actor,
            "access_admin.grant.revoke",
            "party",
            str(party_id),
            {
                "role_id": str(role_id),
                "role_slug": slug or "",
                "via": "revoke",
                "reason": reason,
            },
        )


def _require_may_change(db: Session, tenant: Tenant, actor: Party, slug: str) -> None:
    lock_access(db, tenant.id)
    try:
        require_may_change_role(db, tenant.id, actor.id, slug)
    except RoleRightsRefusal as exc:
        raise ConflictError(str(exc)) from exc


def set_second_step_rule(
    db: Session, tenant: Tenant, actor: Party, *, slug: str, rule: str | None
) -> None:
    """Whether a role needs the second sign-in step: `required`, `off`, or None
    for the default. The caller has asked the actor for their own code."""
    if rule not in (None, "required", "off"):
        raise ValueError("Choose required, off or the default")
    if slug not in {role.slug for role in list_roles(db, tenant)}:
        raise NotFoundError("Role not found")
    _require_may_change(db, tenant, actor, slug)
    with conflict_savepoint(db):
        second_factor.set_role_rule(db, tenant_id=tenant.id, role_slug=slug, rule=rule)
        _audit(
            db,
            tenant,
            actor,
            "access_admin.role.second_step",
            "role",
            slug,
            {"rule": rule or "default"},
        )


def set_session_limits(
    db: Session,
    tenant: Tenant,
    actor: Party,
    *,
    slug: str,
    idle_minutes: int | None,
    longest_minutes: int | None,
) -> None:
    """A role's own idle time and longest session; empty: the company's."""
    if slug not in {role.slug for role in list_roles(db, tenant)}:
        raise NotFoundError("Role not found")
    _require_may_change(db, tenant, actor, slug)
    sessions.set_role_limits(
        db,
        tenant_id=tenant.id,
        role_slug=slug,
        idle_minutes=idle_minutes,
        longest_minutes=longest_minutes,
    )
    _audit(
        db,
        tenant,
        actor,
        "access_admin.role.session_limits",
        "role",
        slug,
        {"idle_minutes": idle_minutes, "longest_minutes": longest_minutes},
    )
    db.flush()


__all__ = [
    "set_session_limits",
    "CreatedUser",
    "GrantOutcome",
    "RevokeOutcome",
    "RoleRow",
    "UserRow",
    "composition_check",
    "create_role",
    "create_user",
    "deactivate_user",
    "get_user",
    "grant_role",
    "leaver_revoke",
    "list_roles",
    "list_users",
    "reactivate_user",
    "rename_role",
    "revoke_grant",
]
