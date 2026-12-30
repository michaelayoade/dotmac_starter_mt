"""Self-registration and the signed-in person's own profile (the JSON API)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from dotmac_kernel.exceptions import ConflictError, ForbiddenError, UnauthorizedError
from dotmac_kernel.identity import normalize_email, person_display_name
from dotmac_kernel.identity_admin import NewPersonValues, create_person
from dotmac_kernel.models import Party, PartyPerson, Tenant, UserCredential
from dotmac_kernel.security import hash_password
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import resolve_value
from dotmac_kernel.transactions import conflict_savepoint
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from dotmac_staff_workspace.signin.schemas import RegisterRequest
from dotmac_staff_workspace.signin.spec import REGISTRATION_POLICY


@dataclass(frozen=True)
class PersonView:
    """`CurrentUserResponse`-shaped combination of `Party` + its `PartyPerson`
    subtype row — the API keeps returning person-shaped payloads this task
    (Task 7 owns schema redesign), but the fields now come from two tables.
    """

    id: UUID
    email: str
    first_name: str
    last_name: str
    tenant_id: UUID


def require_open_registration(db: Session, tenant: Tenant) -> None:
    """The route asks this too, before it reads the form: who may not register
    is told so, not what is wrong with the address."""
    # Registration policy (control-plane security Task 2): self-registration
    # is an explicit, tenant-scoped policy decision — default CLOSED. Owner
    # accounts come from platform provisioning
    # (`app.features.tenants.service.provision_tenant`), which is the only
    # owner-creation path; the race-prone first-registrant-becomes-admin
    # bootstrap is deleted outright. A registered user under an `open`
    # policy is a PLAIN user — roles are granted explicitly via rbac.
    policy = resolve_value(
        db, SettingDomain.auth, REGISTRATION_POLICY.key, tenant_id=tenant.id
    )
    if policy != "open":
        raise ForbiddenError("registration_closed")


def register(db: Session, tenant: Tenant, payload: RegisterRequest) -> PersonView:
    require_open_registration(db, tenant)
    # Normalize to lowercase at this boundary so a later login lookup
    # matches the parties CI-unique semantics (the `parties` table's email
    # uniqueness index is `lower(email)`-based — `Party.email` is the ONLY
    # place an email is stored now, F2/Task 3: the credential row carries no
    # email of its own, so there is nothing left to keep in sync).
    # `normalize_email`/`person_display_name` are the single-owner
    # implementations of these invariants (dotmac_kernel.identity) — the parties
    # service's create/update paths call the same two functions, so the two
    # writers can never independently drift (see docs/ARCHITECTURE.md's
    # "Known dual-writer: Parties" section).
    email = normalize_email(payload.email)
    now = datetime.now(UTC)
    values = NewPersonValues(
        id=uuid4(),
        tenant_id=tenant.id,
        email=email,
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
            db.add(
                UserCredential(
                    tenant_id=tenant.id,
                    party_id=values.id,
                    password_hash=hash_password(payload.password),
                )
            )
            db.flush()
    except IntegrityError as exc:
        raise ConflictError("Email already registered") from exc
    return PersonView(
        id=values.id,
        email=email,
        first_name=values.first_name,
        last_name=values.last_name,
        tenant_id=values.tenant_id,
    )


def current_user(db: Session, party: Party) -> PersonView:
    """Combine `party` with its `PartyPerson` subtype row for `/auth/me`."""
    party_person = db.get(PartyPerson, party.id)
    if party_person is None or party.email is None:
        raise UnauthorizedError("Invalid credentials")
    return PersonView(
        id=party.id,
        email=party.email,
        first_name=party_person.first_name,
        last_name=party_person.last_name,
        tenant_id=party.tenant_id,
    )


__all__ = ["PersonView", "current_user", "register", "require_open_registration"]
