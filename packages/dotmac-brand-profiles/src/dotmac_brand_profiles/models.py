"""The brand-profile tables, bound to `mod_brand` (ADR-0006 D1). Dual-plane.

A brand profile is the DATA that makes one released artifact appear as Dotmac
Academy at one host and NDIC Academy at another. It is not a design system, not
a stylesheet, and not a stored image.

## Genuinely dual-plane, with a named assembly on each side today

ADR-0023 requires both, and both exist:

- **Tenant plane** — an operator brands its own portals, and a reseller or
  organization may override within that tenant. Sub's 897-LOC `BrandProfile` is
  the production implementation this is extracted from.
- **Platform plane** — the vendor brands a deployment it ships. This is the OEM
  case, and it is the one that needs HOST bindings: a profile has to be
  selectable before any tenant is resolved.

The two planes hold structurally similar tables, which is exactly the case
ADR-0023 warns about — a reader cannot tell them apart from the columns alone,
so the plane is DECLARED rather than inferred.

## Host bindings exist on the PLATFORM plane only, and that is a boundary

`platform_brand_host_bindings` maps a host to a BRAND PROFILE. The kernel's
`TenantDomain` maps a host to a TENANT. Two different questions, and putting a
host binding on the tenant plane too would make this module a second answer to
the kernel's question — the drift would show up as a tenant resolving one way
and its branding another.

On the tenant plane a tenant is already resolved, so a profile is selected by
SCOPE precedence instead. That asymmetry is the design, not an omission.

## There is no CSS column, and there cannot be one

ADR-0006 **D8** is fleet-wide: no tenant-supplied raw CSS. This module holds two
colours — `primary_hex` and `accent_hex` — and hands them to
`dotmac_ui.BrandOverride`, which validates them at construction and is the only
thing that produces CSS. The absence of a CSS column is what makes D8 structural
here rather than a rule someone has to remember.

`dotmac-files` owns the bytes (ADR-0022); the logo, dark-logo and icon columns
hold opaque file references and this module never fetches one.

## `locked_fields` is what makes precedence safe

ADR-0006 § 3's second safety rule: a layer may LOCK a field against
lower-precedence override. Without it, precedence is only a default and a
reseller can rebrand the operator's legal identity. With it, a platform profile
can pin `legal_name` and `support_email` while leaving `display_name` free —
which is § 3's third rule (legal, data-controller and support identity are
separate from display brand) made expressible rather than merely stated.

## No foreign key leaves this schema

`logo_file_ref`, `mobile_build_profile_ref` and `scope_id` are opaque. ADR-0006
D1 forbids the cross-lineage foreign key, and a brand profile must outlive a
deleted file record and a merged organization.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any
from uuid import UUID

from dotmac_kernel import table_words
from dotmac_kernel.doctype import reference
from dotmac_kernel.models import Base, TimestampMixin, uuid_pk
from dotmac_kernel.namespaces import module_schema, schema_table_args
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

#: JSONB in production, portable `JSON` everywhere else — the module's logic
#: tests run on in-memory SQLite. The MIGRATION names `JSONB` unconditionally.
_JSON_DOC = JSON().with_variant(JSONB(), "postgresql")

SCHEMA: str = module_schema("brand")

_TENANT_PROFILES = "brand_profiles"
_TENANT_VERSIONS = "brand_profile_versions"
_PLATFORM_PROFILES = "platform_brand_profiles"
_PLATFORM_HOSTS = "platform_brand_host_bindings"

_TENANT_DRAFTS = "brand_profile_drafts"

TENANT_TABLES: tuple[str, ...] = (_TENANT_PROFILES, _TENANT_VERSIONS, _TENANT_DRAFTS)
PLATFORM_TABLES: tuple[str, ...] = (_PLATFORM_PROFILES, _PLATFORM_HOSTS)

#: The fields a higher-precedence profile may LOCK. Enumerated rather than "any
#: column" because locking `id` or `record_version` is meaningless, and a lock
#: list that accepted them would let a caller write a lock nothing can honour.
LOCKABLE_FIELDS: frozenset[str] = frozenset(
    {
        "tagline",
        "display_name",
        "product_name",
        "legal_name",
        "legal_address",
        "tax_number",
        "primary_hex",
        "accent_hex",
        "logo_file_ref",
        "dark_logo_file_ref",
        "icon_file_ref",
        "support_email",
        "support_phone",
        "support_url",
        "sender_email",
        "sender_name",
        "enabled_surfaces",
        "default_locale",
        "default_timezone",
        "mobile_build_profile_ref",
    }
)

#: The presentational subset. Named separately because ADR-0006 § 3's third
#: safety rule turns on the distinction: legal, data-controller and support
#: identity are NOT display brand, and a caller that wants "let them change the
#: look, not who they are" needs the split to be expressible.
DISPLAY_FIELDS: frozenset[str] = frozenset(
    {
        "tagline",
        "display_name",
        "product_name",
        "primary_hex",
        "accent_hex",
        "logo_file_ref",
        "dark_logo_file_ref",
        "icon_file_ref",
    }
)

#: Everything else in `LOCKABLE_FIELDS`: legal identity, support routing, sender
#: presentation, surfaces and locale.
IDENTITY_FIELDS: frozenset[str] = LOCKABLE_FIELDS - DISPLAY_FIELDS

#: Legal identity: a name and an address that travel TOGETHER from one level.
#: They are never merged field by field across levels (design 5): a source reads
#: them by level, whole. A lock on either one locks the pair.
LEGAL_FIELDS: frozenset[str] = frozenset({"legal_name", "legal_address", "tax_number"})

#: Fields the tenant plane no longer accepts: how a page shows time is a kernel
#: display setting, not brand (design 2). Existing values are kept in version 1.
RETIRED_TENANT_FIELDS: frozenset[str] = frozenset(
    {"default_locale", "default_timezone"}
)

#: Every value column a brand version carries (the lockable ones; the lock list
#: is carried beside them).
VERSION_VALUE_COLUMNS: tuple[str, ...] = tuple(sorted(LOCKABLE_FIELDS))


class ProfileStatus(StrEnum):
    """`DRAFT` — being edited, never resolved. `ACTIVE` — resolvable.
    `RETIRED` — kept for history, never resolved again.

    Retired rather than deleted: a brand a customer saw is a fact about what was
    presented to them, and deleting it makes a support conversation about "the
    email said X" unanswerable.
    """

    DRAFT = "draft"
    ACTIVE = "active"
    RETIRED = "retired"


class _BrandValues:
    """The brand VALUE columns, shared by a platform profile and a tenant brand
    version. A plain mixin of `mapped_column`s: SQLAlchemy copies them per
    subclass, so each table gets independent columns."""

    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    product_name: Mapped[str | None] = mapped_column(String(160))
    tagline: Mapped[str | None] = mapped_column(String(255), nullable=True)

    #: Legal identity. ADR-0006 § 3: separate from display brand, and never
    #: silently inherited from a lower-precedence layer.
    legal_name: Mapped[str | None] = mapped_column(String(200))
    legal_address: Mapped[dict[str, Any] | None] = mapped_column(_JSON_DOC)
    #: Printed on invoices where set.
    tax_number: Mapped[str | None] = mapped_column(String(80))

    #: Two colours, and nothing else. `dotmac_ui.BrandOverride` validates them
    #: and is the only thing that turns them into CSS — see the module
    #: docstring for why there is no CSS column and cannot be one (ADR-0006 D8).
    primary_hex: Mapped[str | None] = mapped_column(String(7))
    accent_hex: Mapped[str | None] = mapped_column(String(7))

    #: Opaque `dotmac-files` references. This module never fetches bytes
    #: (ADR-0022) and holds no foreign key to the file lineage (ADR-0006 D1).
    logo_file_ref: Mapped[str | None] = mapped_column(
        String(200), info={"file_reference": True}
    )
    dark_logo_file_ref: Mapped[str | None] = mapped_column(
        String(200), info={"file_reference": True}
    )
    icon_file_ref: Mapped[str | None] = mapped_column(
        String(200), info={"file_reference": True}
    )

    support_email: Mapped[str | None] = mapped_column(String(255))
    support_phone: Mapped[str | None] = mapped_column(String(40))
    support_url: Mapped[str | None] = mapped_column(String(512))

    #: Sender PRESENTATION, not sender authority. Whether this address may
    #: actually send is the Integrator's connector configuration; whether it
    #: SHOULD be contacted is `dotmac_kernel.consent`'s. This is what a
    #: recipient sees.
    sender_email: Mapped[str | None] = mapped_column(String(255))
    sender_name: Mapped[str | None] = mapped_column(String(160))

    #: Which product surfaces this brand enables — an open registered vocabulary
    #: (ADR-0008), never an enum: a product names its own facets.
    enabled_surfaces: Mapped[list[str] | None] = mapped_column(_JSON_DOC)

    default_locale: Mapped[str | None] = mapped_column(String(35))
    default_timezone: Mapped[str | None] = mapped_column(String(64))

    #: Opaque reference to a mobile build profile. Native mobile brands are
    #: separate SIGNED BUILDS from shared source — this column names the build
    #: profile, and holds no build input, no certificate and no key.
    mobile_build_profile_ref: Mapped[str | None] = mapped_column(String(200))

    #: Which of `LOCKABLE_FIELDS` this profile pins against lower-precedence
    #: override. ADR-0006 § 3's second safety rule.
    locked_fields: Mapped[list[str] | None] = mapped_column(_JSON_DOC)


class _ProfileFields(_BrandValues):
    """What a PLATFORM profile row holds: the values plus its own identity,
    state and counter. (A tenant profile keeps its values in versions.)"""

    profile_code: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ProfileStatus.DRAFT.value, index=True
    )
    record_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


_ACTIVE = ProfileStatus.ACTIVE.value


class BrandProfile(Base, TimestampMixin):
    """A tenant-plane brand profile HEAD: which profile, at which scope, in which
    state, at which version. It holds NO brand values: every value lives in
    `BrandProfileVersion`, one complete row per save (design 9).

    `scope_type` is an open registered string (ADR-0008) and `scope_id` is
    opaque; this module owns neither vocabulary.
    """

    __tablename__ = _TENANT_PROFILES
    __table_args__ = (
        #: Composite with `tenant_id`, per hard rule 11.
        UniqueConstraint(
            "tenant_id", "profile_code", name="uq_brand_profiles_tenant_code"
        ),
        #: The target of the versions' composite foreign key: a version can only
        #: belong to a head of the SAME tenant.
        UniqueConstraint("tenant_id", "id", name="uq_brand_profiles_tenant_id_id"),
        #: ONE ACTIVE profile per scope, enforced by the database. Two partial
        #: indexes because a tenant-wide scope has a NULL `scope_id` and NULLs
        #: never collide in a plain unique index; no sentinel id is invented.
        Index(
            "uq_brand_profiles_one_active_scoped",
            "tenant_id",
            "scope_type",
            "scope_id",
            unique=True,
            postgresql_where=text(f"status = '{_ACTIVE}' AND scope_id IS NOT NULL"),
            sqlite_where=text(f"status = '{_ACTIVE}' AND scope_id IS NOT NULL"),
        ),
        Index(
            "uq_brand_profiles_one_active_tenantwide",
            "tenant_id",
            "scope_type",
            unique=True,
            postgresql_where=text(f"status = '{_ACTIVE}' AND scope_id IS NULL"),
            sqlite_where=text(f"status = '{_ACTIVE}' AND scope_id IS NULL"),
        ),
        CheckConstraint("record_version >= 1", name="ck_brand_profiles_version"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(nullable=False, index=True)
    scope_type: Mapped[str] = mapped_column(String(40), nullable=False)
    #: Opaque, and NULLABLE on purpose: the tenant-wide scope has no narrower id.
    scope_id: Mapped[UUID | None] = mapped_column()
    profile_code: Mapped[str] = mapped_column(String(120), nullable=False)
    #: Mirrors the CURRENT version's status; kept here so the one-active index
    #: has something to bite on.
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default=ProfileStatus.DRAFT.value, index=True
    )
    #: The number of the current version.
    record_version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class BrandProfileVersion(Base):
    """One COMPLETE brand state per save. Append-only: the app roles are granted
    SELECT and INSERT only, so a version can never be changed or removed.

    A version starts when it is saved (`started_at`, set by the service from the
    clock, never by the caller: no future dates, no back-dating) and ends when
    the next one starts. An "as of" read picks the latest version that started
    at or before that moment.
    """

    __tablename__ = _TENANT_VERSIONS
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "profile_id", "version", name="uq_brand_profile_versions"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "profile_id"],
            [
                f"{SCHEMA}.{_TENANT_PROFILES}.tenant_id",
                f"{SCHEMA}.{_TENANT_PROFILES}.id",
            ],
            name="fk_brand_profile_versions_profile",
            ondelete="RESTRICT",
        ),
        CheckConstraint("version >= 1", name="ck_brand_profile_versions_version"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(nullable=False, index=True)
    profile_id: Mapped[UUID] = mapped_column(nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    #: The person (opaque id or name from the caller); never empty.
    saved_by: Mapped[str] = mapped_column(String(200), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    product_name: Mapped[str | None] = mapped_column(String(160))
    tagline: Mapped[str | None] = mapped_column(String(255))
    legal_name: Mapped[str | None] = mapped_column(String(200))
    legal_address: Mapped[dict[str, Any] | None] = mapped_column(_JSON_DOC)
    #: Printed on invoices where set.
    tax_number: Mapped[str | None] = mapped_column(String(80))
    primary_hex: Mapped[str | None] = mapped_column(String(7))
    accent_hex: Mapped[str | None] = mapped_column(String(7))
    logo_file_ref: Mapped[str | None] = mapped_column(
        String(200), info={"file_reference": True}
    )
    dark_logo_file_ref: Mapped[str | None] = mapped_column(
        String(200), info={"file_reference": True}
    )
    icon_file_ref: Mapped[str | None] = mapped_column(
        String(200), info={"file_reference": True}
    )
    support_email: Mapped[str | None] = mapped_column(String(255))
    support_phone: Mapped[str | None] = mapped_column(String(40))
    support_url: Mapped[str | None] = mapped_column(String(512))
    sender_email: Mapped[str | None] = mapped_column(String(255))
    sender_name: Mapped[str | None] = mapped_column(String(160))
    enabled_surfaces: Mapped[list[str] | None] = mapped_column(_JSON_DOC)
    default_locale: Mapped[str | None] = mapped_column(String(35))
    default_timezone: Mapped[str | None] = mapped_column(String(64))
    mobile_build_profile_ref: Mapped[str | None] = mapped_column(String(200))
    locked_fields: Mapped[list[str] | None] = mapped_column(_JSON_DOC)


class BrandProfileDraft(Base, _BrandValues):
    """The one draft beside a tenant's brand history. It may be changed and
    thrown away, and is never read as the brand: publishing saves it as a new
    version."""

    __tablename__ = _TENANT_DRAFTS
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_brand_profile_drafts_tenant"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    tenant_id: Mapped[UUID] = mapped_column(nullable=False)
    #: The version in force when the draft was last saved (0: none yet). Another
    #: one by now and publishing is refused until the draft is looked at again.
    based_on: Mapped[int] = mapped_column(Integer, nullable=False)
    saved_by: Mapped[str] = mapped_column(String(200), nullable=False)
    saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    reason: Mapped[str | None] = mapped_column(Text)


class PlatformBrandProfile(Base, _ProfileFields, TimestampMixin):
    """A platform-plane brand profile — the OEM / white-label case.

    No `tenant_id`, no RLS, `app_user` REVOKEd. This is the profile that makes
    one released artifact appear as Dotmac Academy and as NDIC Academy, and a
    tenant data plane must not be able to read the vendor's portfolio of them.
    """

    __tablename__ = _PLATFORM_PROFILES
    __table_args__ = (
        UniqueConstraint("profile_code", name="uq_platform_brand_profiles_code"),
        CheckConstraint(
            "record_version >= 1", name="ck_platform_brand_profiles_version"
        ),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()


class PlatformBrandHostBinding(Base, TimestampMixin):
    """Host → platform brand profile.

    The mapping that lets a profile be selected BEFORE any tenant is resolved,
    which is the whole reason a brand profile cannot be a tenant setting.

    Distinct from the kernel's `TenantDomain`, which maps host → TENANT. Two
    different questions; see the module docstring for why conflating them would
    produce drift that shows up as a tenant resolving one way and its branding
    another.

    `host` is stored already NORMALISED by the caller — lowercased, punycode,
    no trailing dot. Normalising here would make this module a second authority
    on what a host is, and two normalisers eventually disagree.
    """

    __tablename__ = _PLATFORM_HOSTS
    __table_args__ = (
        UniqueConstraint("host", name="uq_platform_brand_host_bindings_host"),
        schema_table_args(SCHEMA),
    )

    id: Mapped[UUID] = uuid_pk()
    host: Mapped[str] = mapped_column(String(255), nullable=False)
    profile_id: Mapped[UUID] = mapped_column(
        ForeignKey(f"{SCHEMA}.{_PLATFORM_PROFILES}.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    #: Set when this host is the profile's canonical one. Advisory: several
    #: hosts may resolve to one profile, and exactly one of them is the address
    #: a link should use.
    is_canonical: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


# -- the register: tables that are no record (docs/RELATIONSHIP_WORDS.md) ------

table_words.say(
    BrandProfileVersion,
    read=("brand_profiles.read",),
    written_by=("dotmac_brand_profiles.service:_write_version",),
    sees="visitors the published brand; its history, who may read brand settings",
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        BrandProfile,
        "scope_id",
        reference(
            "Where it applies",
            why=(
                "The thing the profile applies to, of the kind its scope type "
                "names; empty for the whole company."
            ),
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)

__all__ = [
    "DISPLAY_FIELDS",
    "IDENTITY_FIELDS",
    "LEGAL_FIELDS",
    "LOCKABLE_FIELDS",
    "PLATFORM_TABLES",
    "RETIRED_TENANT_FIELDS",
    "SCHEMA",
    "TENANT_TABLES",
    "VERSION_VALUE_COLUMNS",
    "BrandProfile",
    "BrandProfileDraft",
    "BrandProfileVersion",
    "PlatformBrandHostBinding",
    "PlatformBrandProfile",
    "ProfileStatus",
]
