"""Platform-admin tenant service — atomic provisioning + listing.

Business logic and the only `select()`/session-mutation calls for the tenant
domain live here; `app/features/tenants/router.py` only resolves dependencies,
calls these functions, and shapes the response.

Provisioning (control-plane security Task 2) is ONE transaction on the
platform session (`get_platform_db` owns commit/rollback): tenant row →
`SET LOCAL app.current_tenant` → owner `Party(person)` + `PartyPerson` +
`UserCredential` → `admin` `Role` + `PartyRoleGrant` → two audit events.
Any failure anywhere rolls the WHOLE thing back — a tenant without a
login-able owner can never persist.

The `SET LOCAL` matters: `platform_api` has NO BYPASSRLS, and every
owner-side table is FORCE-RLS — the tenant context must be established
explicitly (same `set_config(..., true)` idiom as `get_db`) after the tenant
row is flushed and before any tenant-scoped write.

`UserCredential` is composed from `dotmac_kernel.models` (moved there this task —
PORT-DELTA): `tenants` cannot import the `auth` feature, and core owns no
feature logic, so the model joined the other identity models under
ADR-0002's placement rule. Hashing stays in `dotmac_kernel.security`.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.capabilities import active_capabilities
from dotmac_kernel.entitlements import grant_entitlement
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.identity import normalize_email, person_display_name
from dotmac_kernel.identity_admin import NewPersonValues, create_person
from dotmac_kernel.models import (
    PartyRoleGrant,
    Role,
    Tenant,
    UserCredential,
)
from dotmac_kernel.role_rights import give_staff, super_role
from dotmac_kernel.security import hash_password
from dotmac_kernel.tenancy import SecondOrganisation, refuse_second_organisation
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.features.tenants.schemas import TenantProvision

# Bound on the platform tenant listing (Task 2 step 4): closes the unbounded
# listing now rather than waiting for the list_query envelope. Requested
# limits are CLAMPED into [1, MAX_PAGE_SIZE], not rejected.
MAX_PAGE_SIZE = 200
DEFAULT_PAGE_SIZE = 50


def list_tenants(
    db: Session, *, limit: int = DEFAULT_PAGE_SIZE, offset: int = 0
) -> list[Tenant]:
    limit = max(1, min(limit, MAX_PAGE_SIZE))
    offset = max(0, offset)
    return list(
        db.scalars(
            select(Tenant)
            .order_by(Tenant.created_at.desc())
            .limit(limit)
            .offset(offset)
        ).all()
    )


def get_tenant(db: Session, tenant_id: UUID) -> Tenant:
    tenant = db.get(Tenant, tenant_id)
    if tenant is None:
        raise NotFoundError("Tenant not found")
    return tenant


def provision_tenant(
    db: Session,
    payload: TenantProvision,
    *,
    actor_admin_id: UUID,
    actor_email: str,
) -> Tenant:
    """Create tenant + login-able owner + admin grant + audit trail,
    atomically, as the platform actor identified by the immutable
    `actor_admin_id`. The mutable email is a display snapshot and remains in
    details during the expand-only phase."""
    try:
        refuse_second_organisation(db)
    except SecondOrganisation as exc:
        raise ConflictError(str(exc)) from exc
    tenant = Tenant(slug=payload.slug, name=payload.name)
    # `db.add` happens INSIDE the savepoint, not before it (see
    # `conflict_savepoint`'s docstring — begin_nested auto-flushes pending
    # state while establishing the SAVEPOINT).
    try:
        with conflict_savepoint(db):
            db.add(tenant)
            db.flush()
    except IntegrityError as exc:
        raise ConflictError("Slug already in use") from exc

    # Establish RLS tenant context ON THIS TRANSACTION before any
    # tenant-scoped write — platform_api has no BYPASSRLS and the owner-side
    # tables are FORCE-RLS. Same `set_config(..., is_local := true)` idiom
    # as `get_db`; SET LOCAL scope dies with the transaction either way.
    db.execute(
        select(func.set_config("app.current_tenant", str(tenant.id), True))
    ).scalar_one()

    email = normalize_email(str(payload.owner_email))
    now = datetime.now(UTC)
    owner = create_person(
        db,
        values=NewPersonValues(
            id=uuid4(),
            tenant_id=tenant.id,
            email=email,
            display_name=person_display_name(
                payload.owner_first_name, payload.owner_last_name
            ),
            first_name=payload.owner_first_name,
            last_name=payload.owner_last_name,
            is_active=True,
            custom_fields={},
            created_at=now,
            updated_at=now,
        ),
    )
    db.add(
        UserCredential(
            tenant_id=tenant.id,
            party_id=owner.id,
            password_hash=hash_password(payload.owner_password),
        )
    )
    role = Role(tenant_id=tenant.id, slug="admin", name="Admin")
    db.add(role)
    db.flush()
    db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=owner.id, role_id=role.id))
    # The owner is the organisation's first account, as at a new installation.
    top = super_role(db, tenant.id)
    db.add(PartyRoleGrant(tenant_id=tenant.id, party_id=owner.id, role_id=top.id))
    db.flush()
    give_staff(db, tenant_id=tenant.id, party_id=owner.id, road="first_account")

    # Default entitlements, in the SAME transaction that creates the tenant
    # (module control-plane directive step 4). `require_capability` is
    # deny-by-default, so without this a freshly provisioned tenant would be
    # locked out of every gated module until an operator granted it one by one
    # — and the platform UI to do that is a later step.
    #
    # WHICH codes is a per-capability DECLARATION, not a policy decided here:
    # `CapabilitySpec.default_granted` on the owning module's manifest. A SaaS
    # deployment flips a capability default-off and sells it; a self-hosted one
    # leaves it on and works on day one. This service applies the declaration
    # and does not interpret it — no plan name, no payment state, no branch.
    catalogue = active_capabilities()
    for code in catalogue.default_granted_codes():
        grant_entitlement(
            db,
            tenant_id=tenant.id,
            capability_code=code,
            catalogue=catalogue,
            source="provisioning-default",
        )

    # The actor is a PLATFORM admin, which is deliberately not a tenant Party —
    # platform principals live in `platform_admins`, a separate catalogue. Before
    # kernel a42 the audit model had nowhere to put a non-party actor, so this
    # identity was buried in `details["platform_actor"]`: present, but unfilterable
    # and unindexed. `(actor_type, actor_id)` is where it belongs. `details` keeps
    # its copy for now — expand-only; removing the duplicate is a later contraction.
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_type="user",
        actor_id=str(actor_admin_id),
        actor_label=actor_email,
        action="platform.tenant.create",
        entity_type="tenant",
        entity_id=str(tenant.id),
        details={"platform_actor": actor_email, "slug": tenant.slug},
    )
    write_audit_event(
        db,
        tenant_id=tenant.id,
        actor_type="user",
        actor_id=str(actor_admin_id),
        actor_label=actor_email,
        action="platform.tenant.owner_provision",
        entity_type="party",
        entity_id=str(owner.id),
        details={"platform_actor": actor_email, "owner_email": email},
    )
    db.refresh(tenant)
    return tenant
