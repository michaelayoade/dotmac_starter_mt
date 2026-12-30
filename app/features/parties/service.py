"""Tenant-scoped Parties service.

`Party` (`party_type` person|organization) is the identity source of truth
(Task 6); this feature owns its own API shape (Task 7) — `create_person_party`
and `create_organization_party` create a `Party` + its subtype row
(`PartyPerson`/`PartyOrganization`) atomically in the request's transaction
(`get_db` owns the commit — see `dotmac_kernel.db.get_db`), `list_parties` filters
by `party_type` and paginates, and `Parties` (a `CRUDManager[Party]`) handles
plain get/delete. All `select()`/session-mutation calls for the party domain
live here — `app/features/parties/router.py` only resolves dependencies,
calls these functions, and shapes the response.

`update_person_party`/`update_organization_party` (Task 5) close the
`display_name` dual-writer SOT gap: both the create and update paths now
recompute `display_name` via the shared `dotmac_kernel.identity` helpers
(`normalize_email`/`person_display_name`), so this module — together with
`dotmac_staff_workspace.signin.accounts.register` — is the single write-owner of the
projection. `party_type` is immutable on update (enforced by raising
`NotFoundError` on a type mismatch, same convention `delete_party` already
uses via `Parties.get`).
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel import account_notices
from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.contributions import ContributionError
from dotmac_kernel.crud import CRUDManager
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.exceptions import BadRequestError, ConflictError, NotFoundError
from dotmac_kernel.idempotency import execute_once, fingerprint_of
from dotmac_kernel.identity import normalize_email, person_display_name
from dotmac_kernel.identity_admin import NewPersonValues, create_person
from dotmac_kernel.models import (
    ExternalIdentityBinding,
    OneTimeLink,
    Party,
    PartyRoleGrant,
    PartyType,
    Tenant,
    UserCredential,
)
from dotmac_kernel.query import apply_pagination, escape_like
from dotmac_kernel.role_rights import (
    RoleRightsRefusal,
    keeping_an_administrator,
    require_may_act_on_super,
)
from dotmac_kernel.transactions import conflict_savepoint
from dotmac_party.directory import insert_company
from dotmac_party.openers import notify_renamed
from dotmac_staff_workspace.access import own_code as own_code_check
from dotmac_staff_workspace.access.people import require_may_act_on
from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.features.parties.schemas import (
    OrganizationPartyCreate,
    OrganizationPartyUpdate,
    PersonPartyCreate,
    PersonPartyUpdate,
)

# SoT: `PartyPerson.first_name`/`last_name` and `PartyOrganization.legal_name`
# are `nullable=False` columns (dotmac_kernel/models.py). The corresponding
# `*Update` schema fields are typed `str | None = None` purely so
# `model_dump(exclude_unset=True)` can distinguish "not sent" from "sent" —
# not because the column accepts NULL. Same convention (and same reason) as
# `custom_fields/router.py::NOT_NULLABLE_FIELDS`; kept here instead of a
# router because this feature has no JSON PATCH route yet (web-only this
# task — see docs/superpowers/phase2-backlog.md).
_NOT_NULLABLE_PERSON_FIELDS = frozenset({"first_name", "last_name"})
_NOT_NULLABLE_ORGANIZATION_FIELDS = frozenset({"legal_name"})

# Idempotency scopes owned by this feature (ADR-0014). A scope names the
# OPERATION, never the HTTP route: the same create reached through a second
# surface must land in the same ledger, which is why the kernel's key is
# (tenant_id, scope, key) and not ERP's (org, endpoint, key).
PERSON_CREATE_SCOPE = "parties.create_person"
ORGANIZATION_CREATE_SCOPE = "parties.create_organization"


def _created_party(db: Session, result: Mapping[str, object]) -> Party:
    """Load the party a recorded (or just-executed) create produced.

    The ledger stores the id, not the row — so a replay returns the CURRENT
    party, not a stale snapshot. If it has since been deleted the replay is a
    404 rather than a fabricated object: the operation genuinely happened and
    its result genuinely no longer exists, and saying so is more useful than
    pretending either way.
    """
    party = db.get(Party, UUID(str(result["party_id"])))
    if party is None:
        raise NotFoundError("Party not found")
    return party


class Parties(CRUDManager[Party]):
    model = Party
    not_found_detail = "Party not found"


def create_person_party(
    db: Session, tenant: Tenant, payload: PersonPartyCreate, *, key: str | None = None
) -> Party:
    """Create a person party, at most once per `key` when one is supplied.

    `key` is the client's `Idempotency-Key` (see
    `dotmac_kernel.deps.idempotency_key`). With no key the behaviour is exactly
    as before — the kernel takes no position on which routes require one
    (ADR-0014). With a key, a retried request returns the SAME party instead of
    creating a second one, and a key reused with a different payload is a
    conflict rather than a silent replay of someone else's result.
    """
    if key is None:
        return _create_person_party(db, tenant, payload)

    outcome = execute_once(
        db,
        tenant_id=tenant.id,
        scope=PERSON_CREATE_SCOPE,
        key=key,
        fingerprint=fingerprint_of(payload),
        operation=lambda session: {
            "party_id": str(_create_person_party(session, tenant, payload).id)
        },
    )
    return _created_party(db, outcome.result)


def _create_person_party(
    db: Session, tenant: Tenant, payload: PersonPartyCreate
) -> Party:
    email = normalize_email(payload.email)
    now = datetime.now(UTC)
    values = NewPersonValues(
        id=uuid4(),
        tenant_id=tenant.id,  # never from payload — always from request state
        email=email,
        # `dotmac_kernel.identity.person_display_name` is the single-owner
        # projection recompute — `update_person_party` below calls the same
        # helper, and so does `dotmac_staff_workspace.signin.accounts.register` (Task 5
        # closes the display_name dual-writer gap; see docs/ARCHITECTURE.md).
        display_name=person_display_name(payload.first_name, payload.last_name),
        first_name=payload.first_name,
        last_name=payload.last_name,
        is_active=True,
        custom_fields={},
        created_at=now,
        updated_at=now,
    )
    # The insert is inside the savepoint, so a taken e-mail is refused there
    # and the outer transaction's `SET LOCAL` stands. See
    # `.superpowers/sdd/task-2-report.md`'s harness-interplay notes.
    try:
        with conflict_savepoint(db):
            create_person(db, values=values)
    except IntegrityError as exc:
        raise ConflictError("Email already registered") from exc
    return _created_party(db, {"party_id": str(values.id)})


def create_organization_party(
    db: Session,
    tenant: Tenant,
    payload: OrganizationPartyCreate,
    *,
    key: str | None = None,
) -> Party:
    """Create an organization party, at most once per `key` when one is
    supplied. Same contract as `create_person_party` above."""
    if key is None:
        return _create_organization_party(db, tenant, payload)

    outcome = execute_once(
        db,
        tenant_id=tenant.id,
        scope=ORGANIZATION_CREATE_SCOPE,
        key=key,
        fingerprint=fingerprint_of(payload),
        operation=lambda session: {
            "party_id": str(_create_organization_party(session, tenant, payload).id)
        },
    )
    return _created_party(db, outcome.result)


def _create_organization_party(
    db: Session, tenant: Tenant, payload: OrganizationPartyCreate
) -> Party:
    email = normalize_email(payload.email) if payload.email else None
    party_id = uuid4()
    # Inside the savepoint, as for a person above.
    try:
        with conflict_savepoint(db):
            insert_company(
                db,
                tenant_id=tenant.id,  # never from payload — from request state
                party_id=party_id,
                # Organizations have no derivation helper to share (unlike
                # persons) — `legal_name` IS the display name already.
                name=payload.legal_name,
                registered_name=payload.legal_name,
                email=email,
            )
    except IntegrityError as exc:
        raise ConflictError("Email already registered") from exc
    return _created_party(db, {"party_id": str(party_id)})


def update_person_party(
    db: Session,
    party_id: UUID,
    payload: PersonPartyUpdate,
    *,
    actor_party_id: UUID | None = None,
    own_code: str = "",
) -> Party:
    """Update subtype fields + email on a `party_type == person` `Party`,
    recomputing `display_name` from the (possibly just-updated) subtype
    fields via the shared `dotmac_kernel.identity.person_display_name` helper —
    this function is now the single write-owner of the projection for the
    parties-service side (`dotmac_staff_workspace.signin.accounts.register` is the other
    writer, for the initial create-at-signup case only; see
    docs/ARCHITECTURE.md's "Known dual-writer: Parties" section).

    `party_type` is immutable: a person party can never become an
    organization, so calling this on an organization's `party_id` raises
    `NotFoundError` — same "wrong type looks like missing" convention
    `delete_party` already relies on via `Parties.get`/`_get_or_404`.
    """
    party = Parties.get(db, str(party_id))
    if party.party_type is not PartyType.person or party.person_profile is None:
        raise NotFoundError(Parties.not_found_detail)

    updates = payload.model_dump(exclude_unset=True)
    for key in _NOT_NULLABLE_PERSON_FIELDS:
        if key in updates and updates[key] is None:
            raise BadRequestError(f"{key} cannot be null")

    # Asked before anything is changed: a refusal saves nothing.
    signs_in = _asked_for_address(db, party, updates, actor_party_id, own_code)

    # The whole mutation section runs INSIDE the savepoint, not just the
    # final flush: `Session.begin_nested()` auto-flushes any already-dirty
    # objects as part of establishing the SAVEPOINT (`_take_snapshot`), so
    # mutating `party`/`profile` BEFORE entering `conflict_savepoint` would
    # let that pre-flush emit the conflicting UPDATE with no savepoint yet
    # in place to protect the outer transaction's `SET LOCAL` if it fails.
    # See `.superpowers/sdd/task-2-report.md`'s harness-interplay notes.
    try:
        with conflict_savepoint(db):
            profile = party.person_profile
            if "first_name" in updates:
                profile.first_name = updates["first_name"]
            if "last_name" in updates:
                profile.last_name = updates["last_name"]
            if "email" in updates:
                email = _new_address(updates)
                before = party.email
                party.email = email
                if email != before:
                    _address_moved(db, party, before)
                    if signs_in:
                        _record_address_changed(db, party, actor_party_id)

            party.display_name = person_display_name(
                profile.first_name, profile.last_name
            )
            db.flush()
            _renamed(db, party)
    except IntegrityError as exc:
        raise ConflictError("Email already registered") from exc
    return party


def _renamed(db: Session, party: Party) -> None:
    """Whoever shows a copy of the name follows it, where Party is composed."""
    try:
        notify_renamed(db, party.tenant_id, party.id)
    except ContributionError:
        return


def _new_address(updates: Mapping[str, object]) -> str | None:
    raw = updates["email"]
    return normalize_email(str(raw)) if raw else None


def _asked_for_address(
    db: Session,
    party: Party,
    updates: Mapping[str, object],
    actor_party_id: UUID | None,
    own_code: str,
) -> bool:
    """Whether this save moves a sign-in address; refused when it may not."""
    if "email" not in updates or _new_address(updates) == party.email:
        return False
    return _require_may_change_address(db, party, actor_party_id, own_code)


def _record_address_changed(
    db: Session, party: Party, actor_party_id: UUID | None
) -> None:
    """In the history, without either address."""
    write_audit_event(
        db,
        tenant_id=party.tenant_id,
        actor_type="user",
        actor_id=str(actor_party_id),
        actor_party_id=actor_party_id,
        action="access_admin.user.address_changed",
        entity_type="party",
        entity_id=str(party.id),
    )


def _end_links(db: Session, party: Party) -> None:
    """A link waiting in the old mailbox stops working."""
    db.execute(
        update(OneTimeLink)
        .where(
            OneTimeLink.tenant_id == party.tenant_id,
            OneTimeLink.party_id == party.id,
            OneTimeLink.used_at.is_(None),
            OneTimeLink.superseded_at.is_(None),
        )
        .values(superseded_at=datetime.now(UTC))
        .execution_options(synchronize_session=False)
    )


def _address_moved(db: Session, party: Party, before: str | None) -> None:
    """Unused links end; the old address is kept (no sign-in code to the new one
    for a while) and told."""
    _end_links(db, party)
    if not before:
        return
    account_notices.address_gone(
        db,
        tenant_id=party.tenant_id,
        party_id=party.id,
        channel="email",
        old=before,
        signs_in=True,
    )
    db.flush()
    account_notices.tell(db, party.tenant_id, party.id, "address")


def _require_may_change_address(
    db: Session, party: Party, actor_party_id: UUID | None, own_code: str
) -> bool:
    """A new address takes over the sign-in's links: with somebody who signs in,
    or holds a role, it is an act on their account and asks the accounts right.
    One's own address goes the confirmed road on the account page."""
    signs_in = (
        db.scalar(
            select(UserCredential.id)
            .where(
                UserCredential.tenant_id == party.tenant_id,
                UserCredential.party_id == party.id,
            )
            .limit(1)
        )
        or db.scalar(
            select(PartyRoleGrant.id)
            .where(
                PartyRoleGrant.tenant_id == party.tenant_id,
                PartyRoleGrant.party_id == party.id,
            )
            .limit(1)
        )
        or db.scalar(
            # by an outside provider only: no password and perhaps no role
            select(ExternalIdentityBinding.id)
            .where(
                ExternalIdentityBinding.tenant_id == party.tenant_id,
                ExternalIdentityBinding.party_id == party.id,
            )
            .limit(1)
        )
    )
    if not signs_in:
        return False
    if actor_party_id == party.id:
        raise ConflictError("Change your own sign-in address on your account page")
    actor = None if actor_party_id is None else db.get(Party, actor_party_id)
    tenant = db.get(Tenant, party.tenant_id)
    if (
        actor is None
        or tenant is None
        or not authorize_party(
            db, tenant=tenant, party=actor, code="access_admin.users.manage"
        )
    ):
        raise ConflictError(
            "Changing a sign-in address needs the right to manage users"
        )
    # Nor for somebody who holds more than the one asking.
    require_may_act_on(db, tenant, actor, party.id)
    # Last, so a code is not used up by a press that is refused anyway.
    if refused := own_code_check.refusal(party.tenant_id, actor.id, own_code):
        raise ConflictError(refused)
    return True


def update_organization_party(
    db: Session,
    party_id: UUID,
    payload: OrganizationPartyUpdate,
    *,
    actor_party_id: UUID | None = None,
    own_code: str = "",
) -> Party:
    """Update subtype fields + email on a `party_type == organization`
    `Party`. Organizations have no shared display_name helper to call —
    `legal_name` IS the display name — so this function reassigns
    `party.display_name = profile.legal_name` directly on every write; it is
    still the single write-owner of the projection for this party_type (see
    `update_person_party`'s docstring for the person-side equivalent and the
    dual-writer note in docs/ARCHITECTURE.md).

    `party_type` is immutable — calling this on a person's `party_id` raises
    `NotFoundError`, same convention as `update_person_party`/`delete_party`.
    """
    party = Parties.get(db, str(party_id))
    if (
        party.party_type is not PartyType.organization
        or party.organization_profile is None
    ):
        raise NotFoundError(Parties.not_found_detail)

    updates = payload.model_dump(exclude_unset=True)
    for key in _NOT_NULLABLE_ORGANIZATION_FIELDS:
        if key in updates and updates[key] is None:
            raise BadRequestError(f"{key} cannot be null")

    # Asked before anything is changed: a refusal saves nothing.
    signs_in = _asked_for_address(db, party, updates, actor_party_id, own_code)

    # See update_person_party's comment: the whole mutation section runs
    # INSIDE the savepoint, not just the final flush.
    try:
        with conflict_savepoint(db):
            profile = party.organization_profile
            if "legal_name" in updates:
                profile.legal_name = updates["legal_name"]
            if "email" in updates:
                email = _new_address(updates)
                before = party.email
                party.email = email
                if email != before:
                    _address_moved(db, party, before)
                    if signs_in:
                        _record_address_changed(db, party, actor_party_id)

            party.display_name = profile.legal_name
            db.flush()
            _renamed(db, party)
    except IntegrityError as exc:
        raise ConflictError("Email already registered") from exc
    return party


def list_parties(
    db: Session, *, party_type: PartyType | None, limit: int, offset: int
) -> list[Party]:
    # No explicit tenant filter — RLS does it. If RLS were misconfigured this
    # would leak; the cross-tenant test catches that.
    stmt = select(Party).options(
        joinedload(Party.person_profile), joinedload(Party.organization_profile)
    )
    if party_type is not None:
        stmt = stmt.where(Party.party_type == party_type)
    stmt = stmt.order_by(Party.created_at.desc())
    stmt = apply_pagination(stmt, limit=limit, offset=offset)
    return list(db.scalars(stmt).unique().all())


def _search_filter(
    stmt: Select, *, q: str | None, party_type: PartyType | None
) -> Select:
    """Shared WHERE-clause builder for `search_parties`/`count_parties` (Task
    4) — one place for the filter shape so the count and the page of rows it
    paginates can never drift apart.

    LIKE-escaping is `dotmac_kernel.query.escape_like` (moved there in Task 6 so
    `rbac.service.list_grantable_parties` can share it — see that helper's
    docstring).
    """
    if party_type is not None:
        stmt = stmt.where(Party.party_type == party_type)
    if q:
        like = f"%{escape_like(q)}%"
        stmt = stmt.where(
            or_(
                Party.display_name.ilike(like, escape="\\"),
                Party.email.ilike(like, escape="\\"),
            )
        )
    return stmt


def search_parties(
    db: Session,
    *,
    q: str | None,
    party_type: PartyType | None,
    limit: int,
    offset: int,
) -> list[Party]:
    """Free-text (display_name/email) + party_type filtered listing for the
    admin parties screen (Task 4's index/search/filter/pagination).

    Same RLS-only tenant-scoping convention as `list_parties` above — no
    explicit `tenant_id` filter; RLS enforces it, and
    `tests/test_party_isolation.py` is the canary that would catch drift.
    """
    stmt = _search_filter(select(Party), q=q, party_type=party_type).options(
        joinedload(Party.person_profile), joinedload(Party.organization_profile)
    )
    stmt = stmt.order_by(Party.created_at.desc())
    stmt = apply_pagination(stmt, limit=limit, offset=offset)
    return list(db.scalars(stmt).unique().all())


def count_parties(db: Session, *, q: str | None, party_type: PartyType | None) -> int:
    """Total row count for `search_parties`' filters — powers the index
    page's pagination (page X of Y), computed with the SAME `_search_filter`
    so the count and the page it describes can never disagree.
    """
    stmt = _search_filter(
        select(func.count()).select_from(Party), q=q, party_type=party_type
    )
    return db.scalar(stmt) or 0


def get_party(db: Session, party_id: UUID) -> Party:
    party = Parties.get(db, str(party_id))
    # Touch the subtype relationships now, while the session is open, so the
    # router's read-model mapping (app.features.parties.router) never issues
    # a lazy-loading query itself.
    _ = party.person_profile
    _ = party.organization_profile
    return party


def delete_party(
    db: Session, party_id: UUID, *, actor_party_id: UUID | None = None
) -> None:
    party = Parties.get(db, str(party_id))
    try:
        require_may_act_on_super(db, party.tenant_id, actor_party_id, party.id)
        with keeping_an_administrator(db, party.tenant_id):
            Parties.delete(db, str(party_id), commit=False)
    except RoleRightsRefusal as exc:
        raise ConflictError(str(exc)) from exc


__all__ = [
    "Parties",
    "count_parties",
    "create_organization_party",
    "create_person_party",
    "delete_party",
    "get_party",
    "list_parties",
    "search_parties",
    "update_organization_party",
    "update_person_party",
]
