"""Declarative base + shared mixins + core cross-cutting models.

`Tenant`, `TenantDomain`, `Party` (+ subtype tables `PartyPerson`/
`PartyOrganization`), `Role`, `PartyRoleGrant`, and `AuthSession` live here —
not under `app/features/*` — because core code needs them directly:
`dotmac_kernel.deps` (the `require_*` route guards) queries `Party`,
`AuthSession`, `Role`, and `PartyRoleGrant`, and
`dotmac_kernel.middleware.tenant` (the tenant resolver) queries
`Tenant`/`TenantDomain`. Core must not import features (import-linter
enforces this), so these identity/tenancy primitives — genuinely cross-cutting,
same rationale as `dotmac_kernel.audit.AuditEvent` — live in core instead.

**Party identity model (spec amendment 2026-07-17):** `Person` is replaced by
`Party` (`party_type` person|organization) with subtype tables. This is the
fleet-wide identity source of truth — ERP customers/suppliers, CRM
contacts/companies, and sub subscribers are all party roles; future features
attach role tables to `parties` instead of inventing new identity tables.
Subtype tables (`party_persons`, `party_organizations`) carry NO `tenant_id`
of their own — they inherit tenant isolation through the FK to `parties`,
enforced by an `EXISTS`-based RLS policy (see the migration). Auth
credentials, RBAC grants, and audit actors all bind to `party_id`.

Everything that is *not* needed outside its own feature stays local to that
feature's `models.py` (e.g. `UserCredential` in `app.features.auth.models`,
referencing these tables only via string-form `ForeignKey`/`ForeignKeyConstraint`
— no import required).
"""

from __future__ import annotations

import enum
from datetime import UTC, date, datetime
from typing import Any, cast
from uuid import UUID, uuid4

import sqlalchemy as sa
from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    String,
    Table,
    UniqueConstraint,
    Uuid,
    event,
    func,
)
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Connection
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    Session,
    mapped_column,
    relationship,
)

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.permissions import SUPER_ROLE, active_permissions
from dotmac_kernel.record_secrets import Secret

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


class Base(DeclarativeBase):
    pass


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=lambda: datetime.now(UTC),
    )


def uuid_pk() -> Mapped[UUID]:
    return mapped_column(Uuid(), primary_key=True, default=uuid4)


def _enum_values(enum_cls: type[enum.Enum]) -> list[str]:
    return [member.value for member in enum_cls]


class Tenant(Base, TimestampMixin):
    """Platform-level table — NO `tenant_id` column on it (it IS the tenant).

    RLS is NOT applied to `tenants` or `tenant_domains` — those are read by the
    resolver middleware before tenant context is established.
    """

    __tablename__ = "tenants"

    id: Mapped[UUID] = uuid_pk()
    slug: Mapped[str] = mapped_column(
        String(63), unique=True, nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    domains: Mapped[list[TenantDomain]] = relationship(
        back_populates="tenant",
        cascade="all, delete-orphan",
    )


class TenantDomain(Base, TimestampMixin):
    """Custom-domain mapping.

    Subdomain on platform_root_domain works without a row here.
    """

    __tablename__ = "tenant_domains"
    __table_args__ = (UniqueConstraint("domain", name="uq_tenant_domains_domain"),)

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    domain: Mapped[str] = mapped_column(String(253), nullable=False)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    tenant: Mapped[Tenant] = relationship(back_populates="domains")


class PartyType(str, enum.Enum):
    person = "person"
    organization = "organization"


class Party(Base, TimestampMixin):
    """Party — the identity source of truth (person | organization).

    Every tenant-scoped model follows this template:
    - `tenant_id UUID NOT NULL REFERENCES tenants(id)`
    - Composite uniqueness on `(tenant_id, X)` for any X that's "globally unique"
      per tenant
    - RLS enabled in the migration that creates the table

    `email` is nullable (organization parties commonly have none) with a
    case-insensitive partial unique index `(tenant_id, lower(email))
    WHERE email IS NOT NULL` — see the migration. Profile data lives on the
    subtype tables (`PartyPerson`/`PartyOrganization`), joined 1:1 on `id`.

    `custom_fields` (Task 8) holds field *values* keyed by `field_code`,
    riding on this table's existing RLS policy; field *shape* (type,
    validation, display) is defined per-tenant in
    `app.features.custom_fields.models.CustomFieldDefinition`.
    """

    __tablename__ = "parties"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_parties_tenant_id_id"),
        Index(
            "uq_parties_tenant_lower_email",
            "tenant_id",
            sa.text("lower(email)"),
            unique=True,
            postgresql_where=sa.text("email IS NOT NULL"),
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    party_type: Mapped[PartyType] = mapped_column(
        sa.Enum(
            PartyType,
            name="ck_parties_party_type",
            native_enum=False,
            values_callable=_enum_values,
        ),
        nullable=False,
    )
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    email: Mapped[str | None] = mapped_column(String(320))
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    custom_fields: Mapped[dict] = mapped_column(
        _JSON_VARIANT,
        nullable=False,
        default=dict,
        server_default=sa.text("'{}'"),
    )

    person_profile: Mapped[PartyPerson | None] = relationship(
        back_populates="party",
        uselist=False,
        cascade="all, delete-orphan",
    )
    organization_profile: Mapped[PartyOrganization | None] = relationship(
        back_populates="party",
        uselist=False,
        cascade="all, delete-orphan",
    )


class PartyPerson(Base):
    """Person subtype profile — 1:1 with a `party_type == person` `Party`.

    No `tenant_id` column: isolation is inherited through the FK to
    `parties`, enforced by an `EXISTS`-based RLS policy (see the migration).
    """

    __tablename__ = "party_persons"

    party_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("parties.id", ondelete="CASCADE"),
        primary_key=True,
    )
    first_name: Mapped[str] = mapped_column(String(100), nullable=False)
    last_name: Mapped[str] = mapped_column(String(100), nullable=False)

    party: Mapped[Party] = relationship(back_populates="person_profile")


class PartyOrganization(Base):
    """Organization subtype profile — 1:1 with a `party_type == organization` `Party`.

    No `tenant_id` column: isolation is inherited through the FK to
    `parties`, enforced by an `EXISTS`-based RLS policy (see the migration).
    """

    __tablename__ = "party_organizations"

    party_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("parties.id", ondelete="CASCADE"),
        primary_key=True,
    )
    legal_name: Mapped[str] = mapped_column(String(200), nullable=False)

    party: Mapped[Party] = relationship(back_populates="organization_profile")


class Role(Base, TimestampMixin):
    """Tenant-scoped role.

    The audit event model lives in dotmac_kernel.audit (cross-cutting write-side).
    """

    __tablename__ = "roles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "slug", name="uq_roles_tenant_slug"),
        UniqueConstraint("tenant_id", "id", name="uq_roles_tenant_id_id"),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    slug: Mapped[str] = mapped_column(String(63), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    #: A retired role is given to nobody any more; who holds it keeps it.
    retired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(record=False)
class RoleRight(Base, TimestampMixin):
    """This role has this right. After the start a role takes when its row is
    made, only these rows count (`role_rights.py` answers from them). The Super
    administrator has none: it holds every right without rows.
    """

    __tablename__ = "role_rights"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_role_rights_tenant_id_id"),
        UniqueConstraint("tenant_id", "role_id", "code", name="uq_role_rights_code"),
        ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["roles.tenant_id", "roles.id"],
            ondelete="CASCADE",
            name="fk_role_rights_tenant_role",
        ),
        sa.Index("ix_role_rights_tenant_code", "tenant_id", "code"),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    role_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    code: Mapped[str] = mapped_column(String(200), nullable=False)


@audited(record=False)
class MissingNote(Base, TimestampMixin):
    """A step a job could not take because something was missing, so that "Still
    missing" shows it. It keeps which record and step, never a value."""

    __tablename__ = "missing_notes"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_missing_notes_tenant_id_id"),
        UniqueConstraint(
            "tenant_id", "kind", "record_id", "step", name="uq_missing_notes_step"
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(120), nullable=False)
    record_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    step: Mapped[str] = mapped_column(String(80), nullable=False)


@event.listens_for(Role, "after_insert")
def _start_rights(mapper: object, connection: Connection, role: Role) -> None:
    """A new role starts with the rights the code declares for its name, in the
    same transaction. A role somebody names freely matches none."""
    codes = active_permissions().start_codes(role.slug)
    if codes and role.slug != SUPER_ROLE:
        connection.execute(
            sa.insert(cast(Table, RoleRight.__table__)),
            [
                {"tenant_id": role.tenant_id, "role_id": role.id, "code": code}
                for code in sorted(codes)
            ],
        )


class PartyRoleGrant(Base, TimestampMixin):
    """An RBAC grant: this party holds this `Role` (a permission bundle).

    NOT the Party archetype's "PartyRole", which is a concurrent, temporal
    business capacity — customer, reseller, staff. ADR-0019 reserves the name
    `party_roles` for that concept fleet-wide. This table answers "what may they
    do", which the archetype attaches to a capacity rather than being one.

    Renamed from the former "PartyRole"/`party_roles` by kernel migration
    `0022_party_role_grants`. No compatibility alias is exported, deliberately:
    an alias would preserve exactly the ambiguity ADR-0019 removes.
    """

    __tablename__ = "party_role_grants"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "party_id", "role_id", name="uq_party_role_grants_member"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            name="fk_party_role_grants_tenant_party",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["roles.tenant_id", "roles.id"],
            name="fk_party_role_grants_tenant_role",
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    role_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)


class PartyRoleGrantHistory(Base):
    """A grant that ended. It answers who had which ROLE on a day, from the day
    this table was made on. Not which rights that role held then, and not portal
    access or temporary access: those have rows of their own.

    The live rights are `party_role_grants` alone; nothing reads this to decide
    anything. Added to, never changed or removed."""

    __tablename__ = "party_role_grant_history"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            name="fk_party_role_grant_history_party",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "role_id"],
            ["roles.tenant_id", "roles.id"],
            name="fk_party_role_grant_history_role",
        ),
        UniqueConstraint(
            "tenant_id", "grant_id", name="uq_party_role_grant_history_grant"
        ),
        sa.CheckConstraint(
            "ended_by IS NOT NULL OR job <> ''",
            name="ck_party_role_grant_history_ender",
        ),
        sa.Index("ix_party_role_grant_history_party", "tenant_id", "party_id"),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    grant_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    role_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The role's code and name as they were.
    role_slug: Mapped[str] = mapped_column(String(63), nullable=False)
    role_name: Mapped[str] = mapped_column(String(120), nullable=False)
    given_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    #: The person who ended it; empty only for a job, which `job` names.
    ended_by: Mapped[UUID | None] = mapped_column(Uuid())
    job: Mapped[str] = mapped_column(String(120), nullable=False, default="")


@audited(record=False)
class AuditSeal(Base):
    """One seal of the history (``dotmac_kernel.history_seals``): added, never
    changed. An ``hour`` seal holds each row's hash, a ``removal`` seal names the
    rows taken out under the law."""

    __tablename__ = "audit_seals"
    __table_args__ = (
        UniqueConstraint("tenant_id", "number", name="uq_audit_seals_number"),
        sa.Index(
            "uq_audit_seals_hour",
            "tenant_id",
            "upper_at",
            unique=True,
            postgresql_where=sa.text("kind = 'hour'"),
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    number: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(8), nullable=False)
    lower_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    upper_at: Mapped[datetime | None] = mapped_column(sa.DateTime(timezone=True))
    sealed_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    entries: Mapped[dict[str, str]] = mapped_column(
        sa.JSON().with_variant(postgresql.JSONB(), "postgresql"), nullable=False
    )
    previous: Mapped[str] = mapped_column(String(64), nullable=False)
    seal: Mapped[str] = mapped_column(String(64), nullable=False)
    note: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    by: Mapped[str] = mapped_column(String(160), nullable=False, default="")


@audited(record=False)
class AuditSealCheck(Base):
    """What one check of the seals found."""

    __tablename__ = "audit_seal_checks"
    __table_args__ = (
        sa.Index("ix_audit_seal_checks_company", "tenant_id", "checked_at"),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    checked_at: Mapped[datetime] = mapped_column(
        sa.DateTime(timezone=True), nullable=False
    )
    seals: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    problems: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    removed: Mapped[int] = mapped_column(sa.Integer, nullable=False)
    late: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    said: Mapped[str] = mapped_column(String(1000), nullable=False, default="")


@audited(record=False, private=("address_sealed", "address_hash"))
class AuthPushAddress(Base, TimestampMixin):
    """Where one sign-in's device takes push messages; sealed. Read and written
    through ``dotmac_kernel.push_addresses`` only."""

    __tablename__ = "auth_push_addresses"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "address_hash", name="uq_auth_push_addresses_address"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "session_id"],
            ["auth_sessions.tenant_id", "auth_sessions.id"],
            ondelete="CASCADE",
            name="fk_auth_push_addresses_tenant_session",
        ),
        sa.Index("ix_auth_push_addresses_party", "tenant_id", "party_id"),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    session_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    address_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    address_sealed: Mapped[str] = mapped_column(sa.Text(), nullable=False)


@audited(record=False, private=("password_hash",))
class UserCredential(Base, TimestampMixin):
    """Password credential for a `party_type == person` `Party`.

    MOVED here from `app/features/auth/models.py` (control-plane security
    Task 2, PORT-DELTA): atomic tenant provisioning
    (`app.features.tenants.service.provision_tenant`) must create the owner's
    credential in the same transaction as the tenant, and `tenants` may not
    import the `auth` feature (feature-independence contract) — so the model
    joins the other identity models under ADR-0002's placement rule (models
    needed across feature boundaries live in core). The `auth` feature keeps
    ALL hashing/verification logic via `dotmac_kernel.security`; only the table
    definition moved.

    No `email` column (F2): `Party.email` is the single email authority —
    `login()` resolves the party by email first, then this table by
    `party_id` only. See `docs/ARCHITECTURE.md`'s "Auth credentials" row.
    """

    __tablename__ = "user_credentials"
    __table_args__ = (
        # Product credential policy extensions carry this tenant-qualified FK.
        UniqueConstraint("tenant_id", "id", name="uq_user_credentials_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_user_credentials_tenant_party",
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    party_id: Mapped[UUID] = mapped_column(
        Uuid(),
        nullable=False,
        index=True,
    )
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)


@audited(record=False, private=("token_hash", "previous_token_hash"))
class AuthSession(Base, TimestampMixin):
    __tablename__ = "auth_sessions"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "token_hash", name="uq_auth_sessions_tenant_token_hash"
        ),
        # A row that hangs on a sign-in names the company with it.
        UniqueConstraint("tenant_id", "id", name="uq_auth_sessions_tenant_id_id"),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_auth_sessions_tenant_party",
        ),
        # `party_id` is IN this FK deliberately. Without it a session for one
        # party could cite a binding belonging to another party in the same
        # tenant, and selective revocation would then revoke the wrong person's
        # sessions. RESTRICT, not SET NULL: see migration 0025 — NULL here means
        # provenance ABSENT (a password login), never provenance unknown.
        ForeignKeyConstraint(
            ["tenant_id", "party_id", "external_identity_binding_id"],
            [
                "external_identity_bindings.tenant_id",
                "external_identity_bindings.party_id",
                "external_identity_bindings.id",
            ],
            ondelete="RESTRICT",
            name="fk_auth_sessions_tenant_party_external_identity_binding",
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    party_id: Mapped[UUID] = mapped_column(
        Uuid(),
        nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: WHICH external identity binding produced this session, or NULL for a
    #: password login. Its only legitimate source is `binding_id` from
    #: `dotmac_kernel.external_identity.finalize_external_login`; a session
    #: minted from that call without this stamped is unattributable, and a value
    #: from anywhere else is a claim nobody verified.
    #:
    #: Read by `disable_external_identity_binding`, which is what lets disabling
    #: a binding end exactly the sessions it produced.
    external_identity_binding_id: Mapped[UUID | None] = mapped_column(
        Uuid(), nullable=True
    )
    #: "password" or "outside", said by whoever makes the session; NULL: made
    #: before it was said, and proves neither.
    began: Mapped[str | None] = mapped_column(String(16))
    #: Idle time (sessions.py). NULL on a session made before it existed: that
    #: one keeps its fixed end and nothing else.
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    idle_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The token before the last renewal, good only for the grace period.
    previous_token_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    token_rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: What the person sees in their list of devices. Shown, never trusted.
    ip: Mapped[str | None] = mapped_column(String(64))
    user_agent: Mapped[str | None] = mapped_column(String(400))
    revoked_reason: Mapped[str | None] = mapped_column(String(40))
    #: What this session proved beyond the password (second_factor.py).
    second_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    second_step_device: Mapped[bool | None] = mapped_column(Boolean())


def _own_id(table: str, *, party: bool = True) -> tuple:
    """Own id with company, and the person it belongs to in the same company."""
    keys: list = [UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id")]
    if party:
        keys.append(
            ForeignKeyConstraint(
                ["tenant_id", "party_id"],
                ["parties.tenant_id", "parties.id"],
                ondelete="CASCADE",
                name=f"fk_{table}_party",
            )
        )
    return tuple(keys)


class _Owned(TimestampMixin):
    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False
    )


@audited(
    record=False,
    private=("address", "token_hash", "code_hash", "browser_hash", "session_hash"),
)
class AccessLink(_Owned, Base):
    """A link to one record for somebody without an account (access_links.py).
    Only hashes of the link, the code, the browser and the session are stored."""

    __tablename__ = "access_links"
    __table_args__ = (
        *_own_id("access_links", party=False),
        UniqueConstraint("tenant_id", "token_hash", name="uq_access_links_hash"),
        sa.Index("ix_access_links_record", "tenant_id", "purpose", "record_id"),
        sa.Index("ix_access_links_session", "tenant_id", "session_hash"),
    )

    purpose: Mapped[str] = mapped_column(String(80), nullable=False)
    record_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The address the link was made for; empty where no code is asked.
    address: Mapped[str] = mapped_column(String(320), nullable=False, default="")
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    made_by: Mapped[UUID | None] = mapped_column(Uuid())
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ended_reason: Mapped[str | None] = mapped_column(String(40))
    code_hash: Mapped[str | None] = mapped_column(String(64))
    code_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    code_tries: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    browser_hash: Mapped[str | None] = mapped_column(String(64))
    #: The hour the codes are counted in, and how many were sent in it.
    codes_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    codes_sent: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    wrong_total: Mapped[int] = mapped_column(sa.Integer, nullable=False, default=0)
    session_hash: Mapped[str | None] = mapped_column(String(64))
    session_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(record=False, private=("token_hash", "stamp"))
class OneTimeLink(_Owned, Base):
    """A link that works once (one_time_links.py). Only its hash is stored."""

    __tablename__ = "one_time_links"
    __table_args__ = (
        *_own_id("one_time_links"),
        UniqueConstraint("tenant_id", "token_hash", name="uq_one_time_links_hash"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    purpose: Mapped[str] = mapped_column(String(40), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    #: The password as it was when the link was made; a change ends the link.
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    superseded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    requested_by: Mapped[UUID | None] = mapped_column(Uuid())


@audited(record=False, private=("answers",))
class PageDraft(_Owned, Base):
    """A person's half-finished step-by-step page (page_drafts.py): theirs
    alone, one per page, never a secret, cleared when ``expires_at`` passes."""

    __tablename__ = "page_drafts"
    __table_args__ = (
        *_own_id("page_drafts"),
        UniqueConstraint("tenant_id", "party_id", "page", name="uq_page_drafts_own"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    page: Mapped[str] = mapped_column(String(120), nullable=False)
    #: How many steps are done.
    reached: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    answers: Mapped[dict] = mapped_column(sa.JSON(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )


@audited(record=False)
class CompanyCalendar(_Owned, Base):
    """Which days and hours count (work_calendar.py). Office hours and round
    the clock are two of them; one is the default."""

    __tablename__ = "company_calendars"
    __table_args__ = (
        *_own_id("company_calendars", party=False),
        UniqueConstraint("tenant_id", "code", name="uq_company_calendars_code"),
        sa.Index(
            "uq_company_calendars_default",
            "tenant_id",
            unique=True,
            postgresql_where=sa.text("is_default"),
            sqlite_where=sa.text("is_default"),
        ),
    )

    code: Mapped[str] = mapped_column(String(60), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Weekdays that are worked, Monday 0: ``"0,1,2,3,4"``.
    working_days: Mapped[str] = mapped_column(String(20), nullable=False)
    #: Minutes after midnight, the company's time; 0 to 1440 is all day.
    day_start: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    day_end: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    #: Whether the company's days off count here too.
    holidays_off: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False)
    is_default: Mapped[bool] = mapped_column(sa.Boolean(), nullable=False)
    #: The day it was retired: kept for what names it, offered for nothing new.
    retired_on: Mapped[date | None] = mapped_column(sa.Date(), nullable=True)


@audited(record=False)
class CompanyDayOff(_Owned, Base):
    """A dated day the company does not work."""

    __tablename__ = "company_days_off"
    __table_args__ = (
        *_own_id("company_days_off", party=False),
        UniqueConstraint("tenant_id", "day", name="uq_company_days_off_day"),
    )

    day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)


# recorded, declared in `booking`: declaring here would import in a circle
class BookingOrder(_Owned, Base):
    """What is to be booked, kept where no accounting is installed
    (`booking.OrderKeeper`). One per document, never booked here."""

    __tablename__ = "booking_orders"
    __table_args__ = (
        *_own_id("booking_orders", party=False),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "kind",
            "document_id",
            name="uq_booking_orders_document",
        ),
    )

    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(80), nullable=False)
    document_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: The entry as asked: day, currency, rate and lines, as text.
    entry: Mapped[dict] = mapped_column(sa.JSON(), nullable=False)
    actor_ref: Mapped[str] = mapped_column(String(255), nullable=False)
    #: Set when the document was reversed: nothing is to be booked any more.
    ended_on: Mapped[date | None] = mapped_column(sa.Date())
    ended_reason: Mapped[str | None] = mapped_column(sa.Text())


@audited(record=False)
class BookingOrderSent(_Owned, Base):
    """That a kept order was sent on (`booking.mark_sent`): one mark for every
    list of kept orders, so none of them is written again when it is sent."""

    __tablename__ = "booking_orders_sent"
    __table_args__ = (
        *_own_id("booking_orders_sent", party=False),
        UniqueConstraint(
            "tenant_id",
            "owner",
            "order_id",
            "part",
            name="uq_booking_orders_sent_order",
        ),
    )

    owner: Mapped[str] = mapped_column(String(120), nullable=False)
    order_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    #: "book", or "end" for the taking back of one already sent; "here" booked
    #: in this app's own books, "open" left to their opening balance, "oend"
    #: its taking back left there too; "odoc" says it of the document itself
    #: (its id in place of the order's); "kept" its entry was made from this order,
    #: line by line, not from the document asked again.
    part: Mapped[str] = mapped_column(String(4), nullable=False)


@audited(record=False)
class AccessHold(_Owned, Base):
    """Somebody on leave (reads only) or suspended (nothing)."""

    __tablename__ = "access_holds"
    __table_args__ = (
        *_own_id("access_holds"),
        sa.CheckConstraint("ends_at > starts_at", name="ck_access_holds_order"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    read_only: Mapped[bool] = mapped_column(Boolean(), nullable=False)
    #: With ``read_only``: no right counts and no key works, so only what is the
    #: person's own is left to read.
    own_only: Mapped[bool] = mapped_column(
        Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    reason: Mapped[str] = mapped_column(String(400), nullable=False)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lifted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    placed_by: Mapped[UUID | None] = mapped_column(Uuid())


@audited(record=False, private=("sealed_value", "stamp"))
class SecondFactor(_Owned, Base):
    """A person's authenticator and the one count of wrong codes. A row without
    `confirmed_at` only counts; the unfinished key is on the ticket."""

    __tablename__ = "second_factors"
    __table_args__ = (
        *_own_id("second_factors"),
        UniqueConstraint("tenant_id", "party_id", name="uq_second_factors_party"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sealed_value: Mapped[str | None] = mapped_column(sa.Text())
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The last time step a code was accepted for: each code works once.
    last_step: Mapped[int | None] = mapped_column(sa.BigInteger())
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    failed_attempts: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, default=0, server_default="0"
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(record=False, private=("code_hash",))
class SecondFactorRecoveryCode(_Owned, Base):
    __tablename__ = "second_factor_recovery_codes"
    __table_args__ = (
        *_own_id("second_factor_recovery_codes", party=False),
        ForeignKeyConstraint(
            ["tenant_id", "factor_id"],
            ["second_factors.tenant_id", "second_factors.id"],
            ondelete="CASCADE",
            name="fk_second_factor_recovery_codes_factor",
        ),
    )

    factor_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    code_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(record=False, private=("token_hash", "stamp", "sealed_value"))
class SecondStepTicket(_Owned, Base):
    """Single use: a sign-in waiting for its code, or an enrolment code."""

    __tablename__ = "second_step_tickets"
    __table_args__ = (
        *_own_id("second_step_tickets"),
        UniqueConstraint("tenant_id", "token_hash", name="uq_second_step_tickets_hash"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The outside link the sign-in behind this code began with.
    binding_id: Mapped[UUID | None] = mapped_column(Uuid())
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The authenticator key of an unfinished enrolment: this sign-in's alone;
    #: of a code to a new address, that address.
    sealed_value: Mapped[str | None] = mapped_column(sa.Text())
    #: Wrong tries of a code sent to an address.
    failed_attempts: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )


@audited(record=False, private=("token_hash", "stamp"))
class SecondStepDevice(_Owned, Base):
    __tablename__ = "second_step_devices"
    __table_args__ = (
        *_own_id("second_step_devices"),
        UniqueConstraint("tenant_id", "token_hash", name="uq_second_step_devices_hash"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(record=False)
class SecondStepRoleRule(_Owned, Base):
    """A role's own answer to "needs a second step". No row: the default."""

    __tablename__ = "second_step_role_rules"
    __table_args__ = (
        *_own_id("second_step_role_rules", party=False),
        UniqueConstraint("tenant_id", "role_slug", name="uq_second_step_role_rules"),
        sa.CheckConstraint(
            "rule IN ('required', 'off')", name="ck_second_step_role_rules_rule"
        ),
    )

    role_slug: Mapped[str] = mapped_column(String(63), nullable=False)
    rule: Mapped[str] = mapped_column(String(10), nullable=False)


@audited(record=False)
class SessionRoleLimit(_Owned, Base):
    """A role's own session limits. No row: the company's settings."""

    __tablename__ = "session_role_limits"
    __table_args__ = (
        *_own_id("session_role_limits", party=False),
        UniqueConstraint("tenant_id", "role_slug", name="uq_session_role_limits"),
    )

    role_slug: Mapped[str] = mapped_column(String(63), nullable=False)
    idle_minutes: Mapped[int | None] = mapped_column(sa.Integer)
    longest_minutes: Mapped[int | None] = mapped_column(sa.Integer)


# ── Portal sign-in (``portal_auth``): apart from staff in every table ─────────


@audited(record=False, private=("password_hash", "email"))
class PortalAccess(_Owned, Base):
    """That a person may sign in to one audience's portal, with a password of
    its own. It gives no staff right."""

    __tablename__ = "portal_accesses"
    __table_args__ = (
        *_own_id("portal_accesses"),
        UniqueConstraint(
            "tenant_id", "party_id", "audience", name="uq_portal_accesses_audience"
        ),
        UniqueConstraint(
            "tenant_id", "audience", "email", name="uq_portal_accesses_email"
        ),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    audience: Mapped[str] = mapped_column(String(20), nullable=False)
    #: The portal's own sign-in address, apart from the staff one.
    email: Mapped[str] = mapped_column(String(320), nullable=False)
    password_hash: Mapped[str | None] = mapped_column(String(255))
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )


@audited(record=False, private=("token_hash", "previous_token_hash"))
class PortalSession(_Owned, Base):
    __tablename__ = "portal_sessions"
    __table_args__ = (
        *_own_id("portal_sessions"),
        UniqueConstraint("tenant_id", "token_hash", name="uq_portal_sessions_hash"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    access_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    idle_expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    last_seen_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The browser, as it named itself, for the person's own list of devices.
    user_agent: Mapped[str | None] = mapped_column(String(400))
    second_step_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    previous_token_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    token_rotated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@audited(
    record=False,
    private=("sealed_value", "recovery_hashes", "code_hash", "pending_hash", "stamp"),
)
class PortalSecondFactor(_Owned, Base):
    """The second sign-in step of one portal access. Apart from the staff one,
    so a portal password never reaches a staff factor."""

    __tablename__ = "portal_second_factors"
    __table_args__ = (
        *_own_id("portal_second_factors"),
        UniqueConstraint("tenant_id", "access_id", name="uq_portal_factors_access"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    access_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False)
    sealed_value: Mapped[str | None] = mapped_column(sa.Text)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_step: Mapped[int | None] = mapped_column(sa.BigInteger)
    failed_attempts: Mapped[int] = mapped_column(
        sa.Integer, nullable=False, default=0, server_default="0"
    )
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    recovery_hashes: Mapped[list[str] | None] = mapped_column(sa.JSON)
    #: A code somebody at the company gave, as the second proof to enrol.
    code_hash: Mapped[str | None] = mapped_column(String(64))
    code_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The one sign-in that passed the password and waits for the second step.
    pending_hash: Mapped[str | None] = mapped_column(String(64), index=True)
    pending_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: The password it all belongs to: a new password starts over.
    stamp: Mapped[str] = mapped_column(String(64), nullable=False, default="")


@audited(record=False, private=("nonce", "code_verifier_secret_sealed"))
class ExternalSignInState(_Owned, Base):
    """One outside sign-in on its way, claimed once and kept for minutes."""

    __tablename__ = "external_sign_in_states"
    __table_args__ = (
        *_own_id("external_sign_in_states", party=False),
        UniqueConstraint(
            "tenant_id", "state_id", name="uq_external_sign_in_states_state"
        ),
    )

    state_id: Mapped[str] = mapped_column(String(128), nullable=False)
    nonce: Mapped[str] = mapped_column(String(128), nullable=False)
    code_verifier_secret_sealed: Mapped[Any] = mapped_column(Secret(), nullable=False)
    redirect_uri: Mapped[str] = mapped_column(String(600), nullable=False)
    return_to: Mapped[str] = mapped_column(String(600), nullable=False)
    issued_at: Mapped[int] = mapped_column(sa.BigInteger, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: "sign_in", "link" (to the provider and back) or "confirm" (the proven
    #: account waits here for its person's yes). The row decides, not the
    #: browser.
    purpose: Mapped[str] = mapped_column(
        String(16), nullable=False, default="sign_in", server_default="sign_in"
    )
    party_id: Mapped[UUID | None] = mapped_column(Uuid())
    session_id: Mapped[UUID | None] = mapped_column(Uuid())
    connection_code: Mapped[str] = mapped_column(
        String(80), nullable=False, default="", server_default=""
    )
    issuer: Mapped[str | None] = mapped_column(String(512))
    subject: Mapped[str | None] = mapped_column(String(255))
    shown: Mapped[str | None] = mapped_column(String(400))


@audited(record=False)
class StaffSignInConnection(_Owned, Base):
    """A sign-in connection staff may use, switched on by whoever manages users
    (staff_sign_in.py). No row: off."""

    __tablename__ = "staff_sign_in_connections"
    __table_args__ = (
        *_own_id("staff_sign_in_connections", party=False),
        UniqueConstraint("tenant_id", "code", name="uq_staff_sign_in_connections"),
    )

    code: Mapped[str] = mapped_column(String(80), nullable=False)
    is_on: Mapped[bool] = mapped_column(sa.Boolean, nullable=False, default=False)
    changed_by: Mapped[UUID | None] = mapped_column(Uuid())
    #: "Only accounts of this organisation": the claim an account must carry.
    claim_name: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    claim_value: Mapped[str] = mapped_column(String(200), nullable=False, default="")


@audited(record=False, private=("token_hash", "stamp"))
class PortalLink(_Owned, Base):
    __tablename__ = "portal_links"
    __table_args__ = (
        *_own_id("portal_links"),
        UniqueConstraint("tenant_id", "token_hash", name="uq_portal_links_hash"),
    )

    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    access_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    stamp: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ExternalIdentityBinding(Base, TimestampMixin):
    """A verified external subject, bound to one local `Party`.

    The answer to exactly one question: *this identity provider says it
    authenticated subject S at issuer I — which local party is that, here?*
    Nothing else. It holds no roles, no groups, no claims and no provider
    metadata, and it never creates a party (see
    `dotmac_kernel.external_identity` for why resolution refuses rather than
    provisions).

    ## Two products, two halves, neither one whole

    The 2026-08-14 inventory
    (`docs/inventories/external-identity-sources.md`) measured both:

    - **ERP** owns the external-subject half — `federated_identities`
      (`issuer`, `subject` → `person_id`), a written contract, an
      architecture test forbidding external roles, and an explicit
      no-auto-provision refusal. It has NO local provider record (the issuer
      is echoed from one global config value), NO tenant column, and NO RLS —
      so its `(issuer, subject)` uniqueness is GLOBAL across every ERP
      organization, with the org boundary enforced only transitively through
      the person FK.
    - **Sub** owns the provider-registration half —
      `authentication_bindings`: an installed, configured way of proving you
      are a party, keyed by an immutable deployment-global `binding_key`,
      tagged with an open declared `mechanism_code`. It has no `issuer` and
      no `subject` column anywhere.

    Neither is a superset, so this table is ERP's shape with Sub's
    discriminator and the isolation neither has.

    ## `provider_binding` is a LOCAL fact, never provider metadata

    The load-bearing column. It names WHICH configured provider registration
    the caller just completed a ceremony against — the caller's own trusted
    configuration, not a string parsed out of a token. `issuer` is corroborating
    evidence recorded alongside it; it does not select anything on its own,
    because a value that arrives inside the credential being verified cannot be
    the thing that decides which credential is trusted.

    Concretely, that is why resolution keys on the whole tuple. Sub's design
    note is the reason the discriminator is the BINDING rather than a mechanism
    code: *"two OIDC issuers or two RADIUS verifiers are two bindings of one
    code, and a code-keyed constraint would forbid a party holding a credential
    against each."*

    It is a plain string, deliberately NOT an ADR-0008 declaration. Same line
    ADR-0026 §4 draws for `policy_code`: a subject type is code-owned and
    therefore declared, but a provider registration is created by an OPERATOR
    configuring an IdP, and requiring a manifest entry would put a software
    release between an operator and their own identity provider. Fail-closed
    resolution is what protects a typo — an unknown binding resolves to nothing.

    ## What is deliberately NOT here

    No provider-registration TABLE. Sub has one and this kernel does not yet:
    a first-class row carrying discovery URLs, client ids and key material is a
    second contract with its own lifecycle, and ADR-0009 governs where its
    secret half may live. Until it exists, `provider_binding` is a string whose
    trust the CALLER asserts, and the caller is the product's identity facet
    that owns the provider configuration. That is a real limitation, recorded
    rather than papered over.

    No `email` column. `Party.email` is the single email authority (F2), and
    ERP's contract is explicit that provider email is *"display evidence only
    and is never used for automatic account linking"*.
    """

    __tablename__ = "external_identity_bindings"
    __table_args__ = (
        # Tenant-partitioned, unlike ERP's global pair. One external identity
        # at one configured provider means one party WITHIN a tenant; the same
        # subject may legitimately be a different person in a different tenant.
        UniqueConstraint(
            "tenant_id",
            "provider_binding",
            "issuer",
            "subject",
            name="uq_external_identity_bindings_tenant_provider_subject",
        ),
        # ERP's `(person_id, issuer)`, tenant- and provider-partitioned: a party
        # holds at most ONE identity per configured provider, so a person cannot
        # quietly accumulate several logins into the same account.
        # Among those that are on: a wrong link is put off and made again,
        # and the old row stays as history.
        sa.Index(
            "uq_external_identity_bindings_tenant_provider_party",
            "tenant_id",
            "provider_binding",
            "party_id",
            unique=True,
            postgresql_where=sa.text("is_active"),
            sqlite_where=sa.text("is_active"),
        ),
        # The target of `auth_sessions`' provenance FK. A composite FK must
        # reference a unique over exactly its columns, and carrying `party_id`
        # is what makes a session unable to cite another party's binding.
        UniqueConstraint(
            "tenant_id",
            "party_id",
            "id",
            name="uq_external_identity_bindings_tenant_party_id",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "party_id"],
            ["parties.tenant_id", "parties.id"],
            ondelete="CASCADE",
            name="fk_external_identity_bindings_tenant_party",
        ),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(
        Uuid(),
        ForeignKey("tenants.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    party_id: Mapped[UUID] = mapped_column(Uuid(), nullable=False, index=True)
    provider_binding: Mapped[str] = mapped_column(String(80), nullable=False)
    issuer: Mapped[str] = mapped_column(String(512), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Sub's evidence quartet, which ERP has no analogue for: a binding grants a
    # login, so who made it and why are part of the record, not a side note in
    # an audit table that may be pruned on a different schedule.
    bound_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    bound_by: Mapped[str] = mapped_column(String(120), nullable=False)
    bind_reason: Mapped[str] = mapped_column(String(500), nullable=False)
    # ERP's, and worth keeping: the only evidence a binding is still live.
    last_authenticated_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )


__all__ = [
    "AuthSession",
    "Base",
    "ExternalIdentityBinding",
    "Party",
    "PartyOrganization",
    "PartyPerson",
    "PartyRoleGrant",
    "PartyRoleGrantHistory",
    "PartyType",
    "Role",
    "RoleRight",
    "Tenant",
    "TenantDomain",
    "TimestampMixin",
    "UserCredential",
    "uuid_pk",
]


@event.listens_for(Session, "before_flush")
def _grants_end_on_one_road(
    session: Session, context: object, instances: object
) -> None:
    if any(isinstance(found, PartyRoleGrant) for found in session.deleted):
        raise ConflictError(
            "A role is taken away with `identity_admin.remove_grants`, which "
            "writes it down",
            code="grant_unwritten",
        )


@event.listens_for(Session, "before_flush")
def _no_retired_role(session: Session, context: object, instances: object) -> None:
    """Every road that gives a role goes through a new grant row."""
    for grant in session.new:
        if not isinstance(grant, PartyRoleGrant):
            continue
        with session.no_autoflush:
            role = session.get(Role, grant.role_id)
        if role is not None and role.retired_at is not None:
            raise ConflictError("A retired role is given to nobody", code="retired")
