"""D1 — per-module database namespaces and migration lineage identity.

Implements ADR-0006 § "Decision amendment — 2026-08-02", **D1**. This module is
the one authority that answers, for a composed deployment:

- *Which Postgres schema does this module own?* — one immutable ``mod_<short>``
  namespace per **stateful** module. A **stateless** module declares none.
- *Which migration prefix, branch label and lineage root does it own?*
- *Is the composed set of owners coherent?* — no two owners may claim the same
  schema, the same migration prefix, or the same branch label.

## Why this exists (the evidence, not a theory)

``docs/inventories/migration-collisions.md`` verified real cross-repo table-name
collisions: ``starter ∩ ERP`` on ``audit_events``, ``domain_settings``,
``people``, ``person_roles``, ``roles``, ``user_credentials``; ``starter ∩ Sub``
on ``parties``, ``party_roles`` (that last one no longer collides at lineage
head — ADR-0019 renamed the kernel's grant to ``party_role_grants`` in migration
``0022``; the chain still passes through the old name in ``0003``, so the
disposition is reduced rather than removed). Sixteen of seventeen duplicate names are
**same-name / different-shape**, and three of four repos use no schema
namespacing at all. Unlike a revision-ID clash — which fails loudly when Alembic
loads the script directory — a same-name/different-shape collision fails
*quietly in the dangerous direction*: an ``add_column`` mutates another module's
table and an ORM class mapped to a differently-shaped existing table reads wrong
rows. Schema namespaces make that collision impossible rather than unlikely.

## `public` is a compatibility namespace, not a shared one

``public`` stays the namespace of the **kernel** and the **one host assembly**
that composes it. It is deliberately NOT available to installable modules: an
installable module that could write into ``public`` reintroduces exactly the
collision class above. Extracting ERP or Sub code into a module does not make
its existing ``public`` tables module tables — the extraction's expand/contract
migration must create or adopt the assigned module schema explicitly, and until
that cutover is proven the source product and the candidate module are simply
not composable in one database.

## Never inferred from a display name

A module's schema comes from its registry-allocated ``short_code`` (see
``MIGRATION_OWNER_LEDGER``), never from ``code``, ``name``, a brand, or any
other human-facing string — those are mutable and white-label-variable, and a
namespace that moves is a data-loss event. ``ModuleManifest.db_schema`` is a
read-only derived property precisely so there is no settable schema attribute
anything could rewrite at runtime.

## Full qualification, never `search_path`

Module models, migrations, foreign keys, policies, functions and raw SQL must
name their schema explicitly (``mod_x.thing``), because ``search_path`` is
connection state a pooler, a psql session, or another module can change.
``qualified()`` and ``schema_table_args()`` are the helpers; the composed
migration gate (``dotmac_kernel.migrations.gate``) statically rejects a module
migration that omits ``schema=`` or writes raw SQL that never names its schema.

## Immutability — where it is actually enforced

Four layers, only the last of which is a comment:

1. ``ModuleManifest`` is a frozen dataclass, and ``db_schema`` is a *derived*
   read-only property — there is no attribute to assign.
2. ``MIGRATION_OWNER_LEDGER`` below is the checked-in, kernel-shipped allocation
   record. It is the reason "globally unique" can be true across Dotmac repos at
   all: the kernel is the shared dependency, so allocations are registered once,
   here, and every consumer resolves the same table.
3. ``NamespaceRegistry.from_manifests`` refuses a stateful module whose
   declaration is absent from the ledger (``UnallocatedNamespaceError``) or
   differs from it in any field (``NamespaceAllocationError``). A module cannot
   quietly re-point its own schema or prefix.
4. Changing a ledger row is therefore a visible kernel diff plus a kernel
   release — the same friction as any other protocol break.

Pure and in-memory, like ``capabilities``/``permissions``/``profiles``: no
database, no I/O, no FastAPI app.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final

from dotmac_kernel.planes import (
    ModulePlane,
    ModulePlaneSelection,
    declared_planes,
    validate_module_plane_selections,
)
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_RECORD_FILES_V1,
    TENANT_SCOPE_CATALOG_V1,
    validate_prerequisites,
)
from dotmac_kernel.semantic_encoding import (
    ABSENT,
    CANONICAL_ALGORITHM,
    _encode_ordered_frames,
    digest_of,
    encode,
    encode_fields,
    encode_unordered,
)

if TYPE_CHECKING:  # avoids a runtime cycle: `modules` imports this module
    from dotmac_kernel.modules import AnyManifest

# ── Identifier budgets (verified, not stylistic) ────────────────────────────

# Alembic stores the applied revision id in `alembic_version.version_num`,
# declared as `Column("version_num", String(32))` in `alembic/ddl/impl.py`
# (alembic 1.18.5). A revision id longer than this does not fail at authoring
# time — it fails at `alembic upgrade`, against a real database, with a value
# too long for type character varying(32). Hence the hard check in
# `revision_id()` and in the composed gate.
MAX_REVISION_ID_LENGTH: Final[int] = 32

# Postgres truncates identifiers at NAMEDATALEN-1 = 63 bytes, silently. A
# schema name that truncates is a schema that collides.
MAX_IDENTIFIER_LENGTH: Final[int] = 63

# The compatibility namespace: the kernel's and the one host assembly's tables.
HOST_SCHEMA: Final[str] = "public"

# Every module schema is `mod_` + its allocated short code. The prefix is what
# makes a module namespace recognisable in a live catalog dump at a glance.
MODULE_SCHEMA_PREFIX: Final[str] = "mod_"

# Schemas no owner may ever claim.
RESERVED_SCHEMAS: Final[frozenset[str]] = frozenset(
    {HOST_SCHEMA, "information_schema", "pg_catalog", "pg_toast", "pg_temp"}
)

# Number of digits in a revision's sequence component. Four is the budget the
# 32-char limit affords alongside a 6-char prefix and a readable slug; it also
# sorts lexicographically for the first 10 000 revisions of a lineage.
REVISION_SEQUENCE_DIGITS: Final[int] = 4

# A prefix longer than this leaves no room for a readable slug inside
# MAX_REVISION_ID_LENGTH (6 + 1 + 4 + 1 = 12 spent, 20 left for the slug).
MAX_MIGRATION_PREFIX_LENGTH: Final[int] = 6

_SHORT_CODE_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]{1,20}$")
_MIGRATION_PREFIX_RE: Final[re.Pattern[str]] = re.compile(
    rf"^[a-z][a-z0-9]{{0,{MAX_MIGRATION_PREFIX_LENGTH - 1}}}$"
)
_BRANCH_LABEL_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
_TABLE_NAME_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z][a-z0-9_]{0,61}$")
_SLUG_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9]+(?:_[a-z0-9]+)*$")


# ── Errors ──────────────────────────────────────────────────────────────────


class NamespaceError(ValueError):
    """Base for every fail-closed D1 namespace/lineage validation error."""


class InvalidSchemaError(NamespaceError):
    """A declared schema name is malformed, over-long, or reserved."""


class InvalidMigrationPrefixError(NamespaceError):
    """A declared migration prefix is malformed or over-long."""


class InvalidRevisionIdError(NamespaceError):
    """A revision id is malformed or exceeds `alembic_version.version_num`."""


class DuplicateSchemaError(NamespaceError):
    """Two owners claimed the same Postgres schema — there is no single owner."""


class DuplicateMigrationPrefixError(NamespaceError):
    """Two owners claimed the same migration prefix, so revision ids can
    collide across independently released lineages."""


class DuplicateBranchLabelError(NamespaceError):
    """Two owners claimed the same Alembic branch label, so `alembic_version`
    rows can no longer be attributed to one owner."""


class DuplicateTableOwnerError(NamespaceError):
    """Two owners claimed the same qualified table."""


class UnallocatedNamespaceError(NamespaceError):
    """A stateful module declares a namespace with no row in the ledger."""


class NamespaceAllocationError(NamespaceError):
    """A stateful module's declaration differs from its immutable ledger row."""


class HostSchemaClaimError(NamespaceError):
    """An installable module tried to own the `public` compatibility schema."""


# ── Name construction / validation helpers ──────────────────────────────────


def module_schema(short_code: str) -> str:
    """The immutable schema name for an allocated module short code.

    The only supported way to build a module schema: the `mod_` form is
    structural here, not a convention a caller can opt out of.
    """
    validate_short_code(short_code)
    schema = f"{MODULE_SCHEMA_PREFIX}{short_code}"
    validate_schema(schema)
    return schema


def validate_short_code(short_code: str) -> None:
    if not _SHORT_CODE_RE.match(short_code):
        raise InvalidSchemaError(
            f"module short code {short_code!r} must match "
            f"{_SHORT_CODE_RE.pattern} (lowercase, 2-21 chars) — it is the "
            "permanent database identity, not a display name"
        )


def validate_schema(schema: str) -> None:
    """A module schema must be `mod_<short>`, in budget, and not reserved."""
    if schema in RESERVED_SCHEMAS:
        if schema == HOST_SCHEMA:
            raise HostSchemaClaimError(
                f"{HOST_SCHEMA!r} is the compatibility namespace of the kernel "
                "and the one host assembly; an installable module may not "
                "claim it (ADR-0006 D1)"
            )
        raise InvalidSchemaError(f"schema {schema!r} is reserved by Postgres")
    if schema.startswith("pg_"):
        raise InvalidSchemaError(f"schema {schema!r} is reserved by Postgres")
    if not schema.startswith(MODULE_SCHEMA_PREFIX):
        raise InvalidSchemaError(
            f"module schema {schema!r} must use the {MODULE_SCHEMA_PREFIX!r} "
            "form — it is registry-assigned, never inferred from a name"
        )
    if len(schema) > MAX_IDENTIFIER_LENGTH:
        raise InvalidSchemaError(
            f"schema {schema!r} is {len(schema)} chars; Postgres truncates at "
            f"{MAX_IDENTIFIER_LENGTH}, and a truncated schema collides"
        )
    validate_short_code(schema[len(MODULE_SCHEMA_PREFIX) :])


def validate_migration_prefix(prefix: str) -> None:
    if not _MIGRATION_PREFIX_RE.match(prefix):
        raise InvalidMigrationPrefixError(
            f"migration prefix {prefix!r} must match "
            f"{_MIGRATION_PREFIX_RE.pattern} — short enough to leave a readable "
            f"slug inside the {MAX_REVISION_ID_LENGTH}-char revision id budget"
        )


def validate_branch_label(label: str) -> None:
    if not _BRANCH_LABEL_RE.match(label):
        raise NamespaceError(
            f"branch label {label!r} must match {_BRANCH_LABEL_RE.pattern}"
        )


def qualified(schema: str, table: str) -> str:
    """`schema.table` — the only form module SQL may use (D1: never rely on
    `search_path`)."""
    return f"{schema}.{table}"


def schema_table_args(schema: str) -> dict[str, str]:
    """`__table_args__` fragment binding a SQLAlchemy model to a module schema.

    Use as ``__table_args__ = (…constraints…, schema_table_args(SCHEMA))`` or,
    with no constraints, ``__table_args__ = schema_table_args(SCHEMA)``. Binding
    the schema on the model is what makes every SELECT/INSERT the ORM emits
    fully qualified without a per-session `search_path`.
    """
    validate_schema(schema)
    return {"schema": schema}


def revision_id(prefix: str, sequence: int, slug: str) -> str:
    """Build a D1 revision id: ``<prefix>_<sequence>_<slug>``.

    Raises rather than truncating when the result would not fit
    `alembic_version.version_num` — a too-long id is a failure that would
    otherwise surface only against a real database mid-deploy.
    """
    validate_migration_prefix(prefix)
    if sequence < 0 or sequence >= 10**REVISION_SEQUENCE_DIGITS:
        raise InvalidRevisionIdError(
            f"revision sequence {sequence} must fit {REVISION_SEQUENCE_DIGITS} digits"
        )
    if not _SLUG_RE.match(slug):
        raise InvalidRevisionIdError(
            f"revision slug {slug!r} must match {_SLUG_RE.pattern}"
        )
    rev = f"{prefix}_{sequence:0{REVISION_SEQUENCE_DIGITS}d}_{slug}"
    if len(rev) > MAX_REVISION_ID_LENGTH:
        raise InvalidRevisionIdError(
            f"revision id {rev!r} is {len(rev)} chars; "
            f"alembic_version.version_num is VARCHAR({MAX_REVISION_ID_LENGTH}), "
            "so this fails at `alembic upgrade`, not at authoring time — "
            "shorten the slug"
        )
    return rev


def revision_id_pattern(prefix: str) -> re.Pattern[str]:
    """The strict D1 revision-id shape for one owner's lineage."""
    validate_migration_prefix(prefix)
    return re.compile(
        rf"^{re.escape(prefix)}_\d{{{REVISION_SEQUENCE_DIGITS}}}"
        r"_[a-z0-9]+(?:_[a-z0-9]+)*$"
    )


# ── Migration owners + the allocation ledger ────────────────────────────────


@dataclass(frozen=True, slots=True)
class MigrationOwner:
    """One owner of a migration lineage and (if stateful) a database namespace.

    `owner` is the module `code` for an installable module, or the reserved
    host-owner name (`kernel`, `assembly`). `prefix` and `branch_label` are
    globally unique and immutable; `db_schema` is `None` only for the two host
    compatibility owners, which write into `public`.

    `legacy_revision_pattern` grandfathers the two lineages that predate D1.
    Their revision ids (`0001_initial_tenant_schema`, `a001_adopt_cfd`) are
    already recorded in live `alembic_version` rows, so renaming them to the
    `<prefix>_<sequence>_<slug>` form would break every existing deployment.
    This is the same compatibility carve-out `public` gets, and it is available
    ONLY to host owners — an installable module always uses the strict form.

    `provides` names the logical prerequisites this lineage's revisions supply
    (`dotmac_kernel.prerequisites`). It is a claim about capability, not about
    ordering: an assembly's `PrerequisiteBinding` still names the exact revision,
    and the live verifier still proves the effect against the database. What
    declaring it buys is that the gate can reject a binding pointing at a
    lineage which never claimed to supply the effect at all — catching a
    mis-typed or wishful binding statically, before the database has to.
    """

    owner: str
    prefix: str
    branch_label: str
    db_schema: str | None = None
    legacy_revision_pattern: str | None = None
    provides: tuple[str, ...] = ()
    #: Where this module's rows come when one command locks several modules',
    #: smallest first. Fixed once given and unique; only money modules need one.
    lock_rank: int | None = None

    def __post_init__(self) -> None:
        if not self.owner:
            raise NamespaceError("migration owner requires a non-empty `owner`")
        validate_migration_prefix(self.prefix)
        validate_branch_label(self.branch_label)
        validate_prerequisites(self.provides)
        if self.db_schema is not None:
            validate_schema(self.db_schema)
        elif self.legacy_revision_pattern is None:
            raise HostSchemaClaimError(
                f"module {self.owner!r} owns migrations but declares no module "
                f"schema — {HOST_SCHEMA!r} is not available to installable "
                "modules (ADR-0006 D1)"
            )
        if self.legacy_revision_pattern is not None:
            re.compile(self.legacy_revision_pattern)

    @property
    def is_legacy(self) -> bool:
        """A pre-D1 host lineage keeping its original revision-id format."""
        return self.legacy_revision_pattern is not None

    def revision_pattern(self) -> re.Pattern[str]:
        """The revision-id shape every revision in this lineage must match."""
        if self.legacy_revision_pattern is not None:
            return re.compile(self.legacy_revision_pattern)
        return revision_id_pattern(self.prefix)


# The kernel's own base lineage (`0001_initial_tenant_schema` … ), branch label
# `kernel`, tables in `public`.
#
# `0001` supplies both shipped prerequisites — the tenant catalogue plus
# `app_current_tenant_id()`, and the three grantable database roles. It supplies
# a great deal else besides (people, credentials, sessions, RBAC, audit), and
# that is exactly why the prerequisites are declared separately: a module
# needing a foreign-key target must not thereby require an identity estate.
KERNEL_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="kernel",
    prefix="k",
    branch_label="kernel",
    db_schema=None,
    legacy_revision_pattern=r"^\d{4}_[a-z0-9_]+$",
    provides=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        TENANT_AUDIT_LOG_V1.name,
    ),
)

# The one host assembly composing the kernel (`a001_adopt_cfd` … ), branch label
# `assembly`, tables in `public`. Exactly one assembly exists per deployment, so
# this owner is reserved fleet-wide rather than allocated per repository.
ASSEMBLY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="assembly",
    prefix="a",
    branch_label="assembly",
    db_schema=None,
    legacy_revision_pattern=r"^a\d{3}_[a-z0-9_]+$",
)

HOST_MIGRATION_OWNERS: Final[tuple[MigrationOwner, ...]] = (
    KERNEL_MIGRATION_OWNER,
    ASSEMBLY_MIGRATION_OWNER,
)

# ── THE ALLOCATION LEDGER ───────────────────────────────────────────────────
# The checked-in, kernel-shipped record of every allocated namespace/prefix/
# branch label. Adding a row is an allocation; CHANGING one is a protocol break
# (a module's schema is where its data physically lives). `NamespaceRegistry`
# refuses any stateful module whose declaration is absent from — or differs
# from — its row here, which is what makes "immutable" enforceable rather than
# aspirational.
#
# Allocation rules for a new row:
#   * `owner`        = the module's manifest `code`
#   * `db_schema`    = module_schema(<short code>), unique fleet-wide
#   * `prefix`       ≤ 6 chars, unique fleet-wide, never reused after retirement
#   * `branch_label` unique fleet-wide
#
# `dotmac-template-studio` — the FIRST allocated installable module (ADR-0006
# names it the first stateful one). Its row lands in the same change as its
# manifest, exactly as the rule above requires. `tstudio` (not `template_studio`)
# because the short code is the permanent physical identity and shorter is
# cheaper to read in every qualified name; `ts` leaves the whole revision-id
# budget for a readable slug.
TEMPLATE_STUDIO_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="template_studio",
    prefix="ts",
    branch_label="template_studio",
    db_schema=module_schema("tstudio"),
)

# `dotmac-ticketing` — the second allocated installable module. `tkt` rather
# than `ticketing` because the short code is the permanent physical identity and
# every qualified name pays for its length; `tk` leaves the revision-id budget
# for a readable slug. The row lands in the same change as the module's manifest,
# as the allocation rule above requires.
TICKETING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="ticketing",
    prefix="tk",
    branch_label="ticketing",
    db_schema=module_schema("tkt"),
)

# `dotmac-release-catalog` — the third allocated installable module. `rel` reads
# as "release" at a glance in a live catalog dump, which `rlc` would not; `rl`
# leaves 20 characters of the revision-id budget for a readable slug. The row
# lands in the same change as the module's manifest, as the rule above requires.
#
# Unlike the two above, this module's tables are PLATFORM catalog tables: a
# published artifact is a vendor-wide fact, not a per-tenant one, so they carry
# no `tenant_id` and take grants rather than RLS (hard rule 11's documented
# platform-catalog case). The allocation is identical either way — the ledger
# owns physical identity, not tenancy policy.
RELEASE_CATALOG_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="release_catalog",
    prefix="rl",
    branch_label="release_catalog",
    db_schema=module_schema("rel"),
)

# `dotmac-entitlement-allocation` — the fourth allocated installable module, and
# the second vendor-side one. `ealloc` rather than `alloc` because "allocation"
# alone is ambiguous in a fleet that also allocates IPs, ports and stock; `ea`
# leaves 20 characters of the revision-id budget for a readable slug. Platform
# catalog tables again, for the same reason as `mod_rel`: what a contract
# entitles is a vendor-side fact, not a per-tenant one.
ENTITLEMENT_ALLOCATION_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="entitlement_allocation",
    prefix="ea",
    branch_label="entitlement_allocation",
    db_schema=module_schema("ealloc"),
)

# `dotmac-application-directory` — the FIFTH allocated installable module, and
# the first allocated for an assembly OTHER than this repository's: its consumer
# is the Tenant Workspace (ADR-0021). `appdir` rather than
# `application_directory` because the short code is the permanent physical
# identity and every qualified name pays for its length; `ad` leaves the
# revision-id budget for a readable slug. The row lands in the same change as
# the module's manifest, as the allocation rule above requires.
#
# An allocation is not a facility. This row adds no kernel behaviour, and nothing
# consumes it but the module it names — which is why it is compatible with
# ADR-0017's moratorium where a new kernel primitive would not be. ADR-0021 §7
# records that reasoning, and records that the moratorium's demand-pulled
# exception was deliberately NOT invoked for the same programme's contracts.
APPLICATION_DIRECTORY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="application_directory",
    prefix="ad",
    branch_label="application_directory",
    db_schema=module_schema("appdir"),
)

# `dotmac-files` — the SIXTH allocated installable module. Stored bytes are a
# reusable optional capability, not a universal kernel primitive. `files` is
# intentionally plain in catalog dumps, while the distinct `fi` prefix keeps
# its independently released Alembic lineage inside the revision-id budget.
FILES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="files",
    prefix="fi",
    branch_label="files",
    db_schema=module_schema("files"),
    provides=(TENANT_RECORD_FILES_V1.name,),
)

# `dotmac-imports` — the SEVENTH allocated installable module. The durable
# record of a bulk import is a reusable optional capability (ADR-0025), not a
# kernel primitive: most deployments never import a spreadsheet, and the ones
# that do supply their own field vocabulary. `imports` is plain in a catalog
# dump for the same reason `files` is, and the distinct `im` prefix keeps its
# independently released lineage inside the revision-id budget.
#
# Tenant plane only. The audit behind ADR-0025 found no control-plane import
# capability anywhere in the fleet, so the manifest declares no
# `platform_tables` — an allocation records physical identity, and a plane no
# product uses would be declared, not discovered.
IMPORTS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="imports",
    prefix="im",
    branch_label="imports",
    db_schema=module_schema("imports"),
)

# `dotmac-staff-workspace`: what another application of the company says about
# its staff, and the switch for closing access on it. `sw` leaves the revision
# ids short.
STAFF_WORKSPACE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="staff_workspace",
    prefix="sw",
    branch_label="staff_workspace",
    db_schema=module_schema("staffws"),
)

# `dotmac-integration` — the EIGHTH allocated installable module, and the first
# allocated PLATFORM-PLANE ONLY: its manifest declares `platform_tables` and an
# empty tenant `tables` tuple (ADR-0023, ADR-0024 §§ 6-7). A connector
# installation, its configuration revisions, its capability bindings and its
# delivery evidence are control-plane facts about the fleet's integrations; no
# product queries them, and none of them belongs to a tenant of a product data
# plane.
#
# `intg` rather than `integration`: the schema prefix is read in catalog dumps
# and log lines, and `mod_integration` spends characters a reader does not need.
# `ig` leaves 20 characters of the revision-id budget for a readable slug.
INTEGRATION_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="integration",
    prefix="ig",
    branch_label="integration",
    db_schema=module_schema("intg"),
)

# `dotmac-approvals` — the NINTH allocated installable module, and the first
# allocated for a capability that exists in BOTH planes in production today:
# ERP approves back-office subjects for a tenant, and the vendor control plane
# approves fleet-plan subjects with no tenant at all (ADR-0026 § 5). Both plane
# tuples are therefore populated, which is the case ADR-0023 was written for.
#
# `approvals` is plain in a catalog dump for the same reason `files` and
# `imports` are — a reader of `mod_approvals.approval_requests` needs no
# glossary. The distinct `ap` prefix keeps its independently released lineage
# inside the revision-id budget; `a` alone is the host assembly's.
#
# The row lands in the same change as the module's manifest, migration and
# dossier, as the allocation rule above requires — and deliberately so: an
# earlier revision of ADR-0026 reserved this namespace ahead of the code and was
# withdrawn on review, because a reservation is renumbered at every rebase while
# the alpha train is contended, and a ledger row with no manifest behind it is a
# state this module has no general way to express (ADR-0026 § 8).
APPROVALS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="approvals",
    prefix="ap",
    branch_label="approvals",
    db_schema=module_schema("approvals"),
)

# Allocated in 0.1.0a65 for `dotmac-numbering`, the first enabling owner of the
# ADR-0030 Cloud commerce programme (build-order step 5).
#
# `nu` rather than `num`: the prefix is a revision-id namespace, not the schema
# name, and every allocated prefix on this train is two characters. The schema
# is `mod_numbering` from the owner, which is what a reader of
# `mod_numbering.allocation_receipts` actually needs to see.
#
# Numbering is dual-plane for a reason ADR-0023 cares about: a tenant allocates
# its own invoice series, and the control plane allocates vendor-side series
# that no tenant may read. Both planes are DECLARED, not inferred.
NUMBERING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="numbering",
    prefix="nu",
    branch_label="numbering",
    db_schema=module_schema("numbering"),
)

# `dotmac-people` — the ELEVENTH allocated installable module. It owns a tenant
# employment directory and references, but does not duplicate, the kernel Party
# person catalogue. `people` stays readable in catalog dumps and `pe` leaves
# the revision-id budget for the lineage's descriptive slugs.
PEOPLE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="people",
    prefix="pe",
    branch_label="people",
    db_schema=module_schema("people"),
)

# `dotmac-campaigns` — the tenant-only outbound campaign progression owner
# accepted by ADR-0056. `campaigns` is intentionally explicit in live catalog
# dumps; the compact `ca` prefix leaves the lineage's revision ids readable.
# No platform plane was allocated by inference: the audit found no named
# control-plane consumer, and the module manifest declares tenant tables only.
CAMPAIGNS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="campaigns",
    prefix="ca",
    branch_label="campaigns",
    db_schema=module_schema("campaigns"),
)

# `dotmac-durable-timers` — an optional dual-plane timing-mechanics owner.
# `timers` keeps the physical catalog readable, while `dt` and
# `durable_timers` permanently identify its independent Alembic lineage.
# The module writes the kernel outbox but owns no relay state or dispatcher.
DURABLE_TIMERS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="durable_timers",
    prefix="dt",
    branch_label="durable_timers",
    db_schema=module_schema("timers"),
)

# `dotmac-commercial-agreements` — the durable commercial agreement between the
# platform operator and a counterparty (ADR-0057 § 1). `agreements` is plain in a
# catalog dump for the same reason `files`, `imports` and `approvals` are — a
# reader of `mod_agreements.agreements` needs no glossary — and the distinct `cg`
# prefix keeps its independently released lineage inside the revision-id budget.
# `ca` is the campaign lineage's and `a` alone is the host assembly's.
#
# PLATFORM PLANE ONLY, and declared rather than discovered. ADR-0057 § 7 derives
# every plane in this programme from a consumer that exists TODAY: the vendor
# control plane owns vendor↔operator agreements, and no tenant data plane holds
# one. Sub sells ISP service to subscribers, which is a different subject with a
# different owner (`dotmac-subscriptions`, ruling A2(a)). A tenant plane declared
# "for later" is a plane whose isolation nobody tests, so `tables` stays empty.
#
# The row lands in the same change as the module's manifest, migration and
# dossier, exactly as the allocation rule above requires — and for the reason
# ADR-0026 § 8 records: a reservation ahead of the code is renumbered at every
# rebase while the alpha train is contended.
COMMERCIAL_AGREEMENTS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="commercial_agreements",
    prefix="cg",
    branch_label="commercial_agreements",
    db_schema=module_schema("agreements"),
)

# `dotmac-licensing` — the ISSUER half of WS8 (ADR-0057 § 2). `licensing` is plain
# in a catalog dump for the same reason `files`, `imports` and `approvals` are; the
# distinct `li` prefix keeps its independently released lineage inside the
# revision-id budget.
#
# PLATFORM PLANE ONLY, and here the plane is a security boundary rather than
# merely an absent consumer. A tenant data plane installing licence ISSUANCE
# would put the thing that decides what a deployment may do inside the deployment
# it decides about. The receiving half is already elsewhere and already correct:
# `dotmac_kernel.licensing` verifies a signed envelope fully OFFLINE, so a data
# plane learns what it may do from a document it can check without asking anyone.
# Reading the issuer's tables instead would replace an offline cryptographic check
# with a network dependency and a trust relationship.
#
# The allocation adds no kernel behaviour — nothing consumes it but the module it
# names — which is what makes it compatible with ADR-0017's moratorium.
LICENSING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="licensing",
    prefix="li",
    branch_label="licensing",
    db_schema=module_schema("licensing"),
)

# `dotmac-deployment-control` — desired deployment intent, rollout, acknowledgement
# and reconciliation (ADR-0057 § 3). `deploy` rather than `deployment_control`
# because the short code is the permanent physical identity and every qualified
# name pays for its length; `dc` leaves the revision-id budget for a readable slug.
#
# PLATFORM PLANE ONLY, for a reason close to tautological: a module that decides
# what a FLEET of deployments should run cannot live inside one of those
# deployments. The deployments are separate applications that learn what to do
# through the Integrator and report back through a signed envelope the kernel
# verifies (ADR-0007) — never by reading this schema (ADR-0024).
#
# This is the one module in the ADR-0057 programme with a SPLIT provenance: the
# receipt half ports the never-merged Vendor V6 admission design, and the
# plan/rollout half is greenfield with the absence evidenced across every branch,
# stash, dangling object and reflog of the Vendor repository plus seven others.
# Its dossier records that as `historical-mixed` rather than claiming a mode it
# cannot support.
DEPLOYMENT_CONTROL_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="deployment_control",
    prefix="dc",
    branch_label="deployment_control",
    db_schema=module_schema("deploy"),
)

# `dotmac-brand-profiles` — the data that makes one released artifact appear as
# Dotmac Academy at one host and NDIC Academy at another (ADR-0057 § 2). `brand`
# reads correctly in a catalog dump; `bp` leaves the revision-id budget for a
# readable slug.
#
# GENUINELY DUAL-PLANE, and this is the ADR-0023 case rather than an aspiration:
# a named assembly exists on each side today. Sub brands its own portals with a
# reseller/organization override chain (897 LOC in production, the extraction
# source); the vendor control plane brands deployments it ships, which is the OEM
# case and the only one needing HOST bindings — a profile must be selectable
# before any tenant is resolved, which is precisely why a brand profile cannot be
# a tenant setting.
#
# The two planes hold structurally similar tables, which is the case ADR-0023
# warns about: a reader cannot tell them apart from the columns alone, so the
# plane is DECLARED rather than inferred.
BRAND_PROFILES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="brand_profiles",
    prefix="bp",
    branch_label="brand_profiles",
    db_schema=module_schema("brand"),
)

# `dotmac-media-observations` — the eighteenth allocated installable module.
# External media hierarchy, configuration and provider-reported aggregate
# performance are tenant data-plane observations; the source audit found no
# platform-plane adopter. `mediaobs` remains legible in catalog output and the
# short `mo` revision prefix preserves the readable-slug budget.
MEDIA_OBSERVATIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="media_observations",
    prefix="mo",
    branch_label="media_observations",
    db_schema=module_schema("mediaobs"),
)

# `dotmac-content` — the nineteenth allocated installable module. It owns the
# tenant-only editorial plan and content plane extracted from Mkt. `content`
# remains explicit in live catalogs; `ct` keeps the independent lineage's
# revision ids compact. Publishing, outbound campaigns, files and provider
# transport remain separate owners and are not imported by this module.
CONTENT_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="content",
    prefix="ct",
    branch_label="content",
    db_schema=module_schema("content"),
)

# `dotmac-publishing` — the twentieth allocated installable module. It owns
# tenant publication intent, immutable snapshots, per-target attempt history
# and normalized outcome reconciliation. `publishing` stays explicit in live
# catalogs; `pb` leaves the lineage enough revision-id budget. Integrator and
# connector plugins remain the separate provider-transport owners.
PUBLISHING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="publishing",
    prefix="pb",
    branch_label="publishing",
    db_schema=module_schema("publishing"),
)

# `dotmac-sites` — the twenty-first allocated installable module. It owns the
# tenant site/page composition plane and immutable local website revisions.
# `sites` remains explicit in live catalogs; `si` keeps the lineage compact.
# Publishing owns delivery intent/outcomes and Integrator owns hosting I/O.
SITES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="sites",
    prefix="si",
    branch_label="sites",
    db_schema=module_schema("sites"),
)

# `dotmac-inventory` — the twenty-second allocated installable module. It owns
# tenant-local stock quantities, immutable movements, reservations, lot/serial
# traceability and valuation. Network equipment remains Inventory state only
# while stocked; deployment is an explicit product-orchestrated handoff rather
# than a second stock writer (ADR-0036).
INVENTORY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="inventory",
    prefix="iv",
    branch_label="inventory",
    db_schema=module_schema("inventory"),
    lock_rank=500,
)

# `dotmac-assets` — the twenty-third allocated installable module. It owns each
# tenant's durable physical units, custody, maintenance and disposal. Network
# modules may correlate an asset opaquely, but do not duplicate its physical
# lifecycle, and finance keeps capitalization and depreciation (ADR-0037).
ASSETS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="assets",
    prefix="as",
    branch_label="assets",
    db_schema=module_schema("assets"),
    lock_rank=800,
)

# Network-suite-v1 — the twenty-fourth through thirty-second allocations
# (ADR-0038). Nine tenant-only owners, released and composed independently even
# though their first Sub adoption is one cohort. The short codes stay
# abbreviated (`netinv`, `netobs`, …) because the schema is what appears in a
# live catalog dump; the `owner` and `branch_label` keep the full name.
IPAM_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="ipam",
    prefix="ip",
    branch_label="ipam",
    db_schema=module_schema("ipam"),
)

NETWORK_INVENTORY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="network_inventory",
    prefix="ni",
    branch_label="network_inventory",
    db_schema=module_schema("netinv"),
)

NETWORK_OBSERVABILITY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="network_observability",
    prefix="no",
    branch_label="network_observability",
    db_schema=module_schema("netobs"),
)

NETWORK_TOPOLOGY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="network_topology",
    prefix="nt",
    branch_label="network_topology",
    db_schema=module_schema("nettop"),
)

NETWORK_ASSURANCE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="network_assurance",
    prefix="na",
    branch_label="network_assurance",
    db_schema=module_schema("netassure"),
)

NETWORK_CONTROL_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="network_control",
    prefix="nc",
    branch_label="network_control",
    db_schema=module_schema("netctrl"),
)

FIBER_PLANT_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="fiber_plant",
    prefix="fp",
    branch_label="fiber_plant",
    db_schema=module_schema("fiber"),
)

NETWORK_ACCESS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="network_access",
    prefix="nac",
    branch_label="network_access",
    db_schema=module_schema("netaccess"),
)

PON_ACCESS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="pon_access",
    prefix="pn",
    branch_label="pon_access",
    db_schema=module_schema("pon"),
)

# `dotmac-positioning` — the thirty-third allocated installable module. It owns
# provider-neutral position observations and nothing that follows from them
# (ADR-0039). `positioning` stays explicit in live catalogs; `po` keeps the
# lineage's revision ids compact. Assets owns a durable unit's authoritative
# location, product owners decide geofence/SLA/dispatch consequences, and
# Integrator owns provider transport — none of those move here.
POSITIONING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="positioning",
    prefix="po",
    branch_label="positioning",
    db_schema=module_schema("pos"),
)

# `dotmac-referrals` — Sub's programme/code/attribution/conversion owner,
# extracted without Party, Customer, Lead, Billing or transport persistence.
# Tenant-only because an ISP tenant owns its referral programme and evidence;
# no named platform-plane consumer exists (ADR-0040).
REFERRALS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="referrals",
    prefix="rf",
    branch_label="referrals",
    db_schema=module_schema("referrals"),
)

# `dotmac-reseller-management` — Sub's tenant reseller identity, hierarchy,
# delegated-authority and lifecycle owner. Party, Customer, Commercial
# Agreements, Entitlement Allocation, commissions and payouts remain outside
# this namespace (ADR-0040).
RESELLER_MANAGEMENT_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="reseller_management",
    prefix="rm",
    branch_label="reseller_management",
    db_schema=module_schema("reseller"),
)

# ERP/Backoffice/general publish-preparation cohort. These sixteen tenant-only
# modules were audited independently, then restacked together so their physical
# identities are allocated once against the current kernel train. The compact
# prefixes are permanent. In particular, Documents uses `do` because `dc`
# already belongs to deployment control, and Party uses `pt` because `pa`
# belongs to Payables.
ACCOUNTING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="accounting",
    prefix="ac",
    branch_label="accounting",
    db_schema=module_schema("accounting"),
    lock_rank=900,
)

ANALYTICS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="analytics",
    prefix="ay",
    branch_label="analytics",
    db_schema=module_schema("analytics"),
)

BANKING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="banking",
    prefix="bk",
    branch_label="banking",
    db_schema=module_schema("banking"),
    lock_rank=600,
)

DOCUMENTS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="documents",
    prefix="do",
    branch_label="documents",
    db_schema=module_schema("documents"),
)

EXPENSES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="expenses",
    prefix="ex",
    branch_label="expenses",
    db_schema=module_schema("expenses"),
    lock_rank=760,
)

FINANCE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="finance",
    prefix="fn",
    branch_label="finance",
    db_schema=module_schema("finance"),
)

INBOX_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="inbox",
    prefix="ib",
    branch_label="inbox",
    db_schema=module_schema("inbox"),
)

PARTY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="party",
    prefix="pt",
    branch_label="party",
    db_schema=module_schema("party"),
)

PAYABLES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="payables",
    prefix="pa",
    branch_label="payables",
    db_schema=module_schema("payables"),
    lock_rank=750,
)

PAYROLL_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="payroll",
    prefix="py",
    branch_label="payroll",
    db_schema=module_schema("payroll"),
    lock_rank=770,
)

PROCUREMENT_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="procurement",
    prefix="pc",
    branch_label="procurement",
    db_schema=module_schema("procurement"),
    # after stock, before the supplier's bill
    lock_rank=740,
)

PROJECTS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="projects",
    prefix="pj",
    branch_label="projects",
    db_schema=module_schema("projects"),
)

RECORDS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="records",
    prefix="re",
    branch_label="records",
    db_schema=module_schema("records"),
)

SURVEYS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="surveys",
    prefix="sv",
    branch_label="surveys",
    db_schema=module_schema("surveys"),
)

TAX_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="tax",
    prefix="tx",
    branch_label="tax",
    db_schema=module_schema("tax"),
    lock_rank=550,
)

WORK_ORDERS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="work_orders",
    prefix="wo",
    branch_label="work_orders",
    db_schema=module_schema("workorders"),
)

# `dotmac-web-analytics` — tenant-only first-party website observations and
# deterministic projections (ADR-0055). The fleet audit found no qualifying
# privacy-minimising owner, so this allocation names one independent module
# schema. Property/origin/consent policy and every business consequence remain
# with the adopting product; Integrator owns remote transport.
WEB_ANALYTICS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="web_analytics",
    prefix="wa",
    branch_label="web_analytics",
    db_schema=module_schema("webanalytics"),
)

# `dotmac-fulfillment` — the tenant-only owner of a fulfillment saga: its runs,
# steps, participant attempts, outcome receipts and compensation. It is NOT part
# of the ERP cohort above; it was audited on its own and is allocated here
# against the current kernel train. `fu` was free and reads directly, and
# `fulfillment` is plain in a catalog dump for the same reason `files` and
# `approvals` are. The allocation is physical identity only: the optional
# module will declare its tenant tables and an assembly will bind its contracts.
FULFILLMENT_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="fulfillment",
    prefix="fu",
    branch_label="fulfillment",
    db_schema=module_schema("fulfillment"),
)

# ── The `sa` arbitration (three claimants, one prefix) ──────────────────────
#
# Three unmerged candidate trains each allocated `prefix="sa"` independently:
# `sales` (7 branches, incl. `agent/dotmac-sales-implementation`),
# `support_access` (the `feat/composable-*` family) and
# `service_access_policy` (`feat/isp-essential-domain-modules`). Every one of
# them was green, because no check a branch runs on itself can see a sibling
# branch's allocations — uniqueness is a property of THIS canonical ledger, so
# it can only be established by serializing allocation into it.
#
# Left alone it fails in the safe direction (whichever train merges first takes
# `sa`; `NamespaceRegistry` refuses the next two with
# `DuplicateMigrationPrefixError`) but it fails LATE: two trains would each
# discover the clash after rebasing onto a later kernel floor, with a reviewed
# migration lineage to rename. Allocating all three here, while none is
# released and a rename is still free, converts a merge-order race into a
# checked-in decision.
#
# `sales` keeps `sa`: it is the most entrenched claimant and the one whose
# mnemonic is unambiguous. The two access modules take three-letter prefixes
# rather than a second two-letter pair, because `sa`/`sp`/`sc` for three
# neighbouring access concepts is exactly the confusion a permanent database
# identity must not carry. All three are DORMANT allocations — no package on
# main declares them yet, and `test_the_full_ledger_is_validated_even_when
# _owners_are_not_installed` is the property that makes a dormant row bite.
SALES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="sales",
    prefix="sa",
    branch_label="sales",
    db_schema=module_schema("sales"),
)

# Vendor-side break-glass: whether a support actor may enter a tenant, for how
# long, under whose approval. Platform-plane; distinct in every respect from
# `service_access_policy` below, which is about a SUBSCRIBER's service.
SUPPORT_ACCESS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="support_access",
    prefix="sup",
    branch_label="support_access",
    db_schema=module_schema("supportaccess"),
)

# Subscriber-side: whether a service stays reachable given billing/collections
# state. Tenant-plane, and a consumer of Billing rather than of support policy.
SERVICE_ACCESS_POLICY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="service_access_policy",
    prefix="sap",
    branch_label="service_access_policy",
    db_schema=module_schema("serviceaccess"),
)

# ADR-0040 retained seven narrow capability owners after the fleet-wide source
# audit. Support Access received its immutable identity in the serialized `sa`
# arbitration above; the remaining six are allocated together at the next
# kernel floor so every implementation branch composes against one ledger.
FORMS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="forms",
    prefix="fm",
    branch_label="forms",
    db_schema=module_schema("forms"),
)

SUPPORT_FLOWS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="support_flows",
    prefix="sfl",
    branch_label="support_flows",
    db_schema=module_schema("supportflows"),
)

WORKFLOW_RUNTIME_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="workflow_runtime",
    prefix="wr",
    branch_label="workflow_runtime",
    db_schema=module_schema("workflow"),
)

PLATFORM_HEALTH_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="platform_health",
    prefix="ph",
    branch_label="platform_health",
    db_schema=module_schema("health"),
)

REMOTE_ACCESS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="remote_access",
    prefix="ra",
    branch_label="remote_access",
    db_schema=module_schema("remoteaccess"),
)

COMPLIANCE_REPORTING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="compliance_reporting",
    prefix="cr",
    branch_label="compliance_reporting",
    db_schema=module_schema("compliance"),
)

AI_OPERATIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="ai_operations",
    prefix="ao",
    branch_label="ai_operations",
    db_schema=module_schema("aiops"),
)

# The cohort-2/cohort-5 commerce lineages. `sales` already holds `sa` from the
# three-way arbitration above; these four complete the sell-to-collect chain so
# the whole set composes against one ledger and shares one floor. Allocated
# together, and allocated BEFORE their source lands, because uniqueness is
# decided here and no branch can see a sibling branch's claim.
#
# Recovered from `agent/network-suite-reconciled`, which was closed rather than
# rebased: it carried 482 files against kernel a75 while main was at a88, and
# the network suite it was named for had already landed independently. These
# four rows and `sales` were its only unallocated content.
BILLING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="billing",
    prefix="bi",
    branch_label="billing",
    db_schema=module_schema("billing"),
    lock_rank=300,
)

# `coll` rather than `collections`: the schema is the permanent database
# identity and shorter reads better in a catalog dump, while the branch label
# stays the full word.
COLLECTIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="collections",
    prefix="cl",
    branch_label="collections",
    db_schema=module_schema("coll"),
    lock_rank=400,
)

ORDERS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="orders",
    prefix="or",
    branch_label="orders",
    db_schema=module_schema("orders"),
)

SUBSCRIPTIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="subscriptions",
    prefix="su",
    branch_label="subscriptions",
    db_schema=module_schema("subscriptions"),
    # A service is locked before anything its charge locks.
    lock_rank=100,
)

# The two Cloud service-lifecycle owners (ADR-0030, amended 2026-08-23).
#
# `domains` does NOT get `do`. Its candidate tree carried `prefix="do"` from
# before `documents` was allocated, and `documents` holds `do` permanently —
# an allocation is never reused or repointed, so the candidate's provisional
# claim is simply invalid and `dn` is allocated instead. This row exists to
# settle that BEFORE any Domains source is ported, because a schema that moves
# after data exists is a data-loss event, not a rename.
#
# Allocation only. Neither package is committed to `main` at the time of this
# row: both survive solely on `salvage/cloud-domains-hosting`. Nothing here
# claims either module is implemented, reviewed, tested, published or adopted.
DOMAINS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="domains",
    prefix="dn",
    branch_label="domains",
    db_schema=module_schema("domains"),
)

HOSTING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="hosting",
    prefix="hs",
    branch_label="hosting",
    db_schema=module_schema("hosting"),
)

# ISP essential-domain cohort (ADR-0058). Ten tenant owners share the current
# unpublished a85 allocation release while retaining independent schemas and
# lineages. Services uses `se`: current main had already allocated `sv`
# permanently to Surveys before this isolated cohort was integrated.
CUSTOMERS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="customers",
    prefix="cu",
    branch_label="customers",
    db_schema=module_schema("customers"),
)

SERVICE_CATALOG_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="service_catalog",
    prefix="sc",
    branch_label="service_catalog",
    db_schema=module_schema("svc_cat"),
)

QUALIFICATION_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="qualification",
    prefix="qu",
    branch_label="qualification",
    db_schema=module_schema("qual"),
)

SERVICES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="services",
    prefix="se",
    branch_label="services",
    db_schema=module_schema("services"),
)

USAGE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="usage",
    prefix="us",
    branch_label="usage",
    db_schema=module_schema("usage"),
)

USAGE_RATING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="usage_rating",
    prefix="ur",
    branch_label="usage_rating",
    db_schema=module_schema("usage_rate"),
    # before billing: its credit approval calls billing
    lock_rank=250,
)

INBOX_OPERATIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="inbox_operations",
    prefix="io",
    branch_label="inbox_operations",
    db_schema=module_schema("inbox_ops"),
)

WORKFORCE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="workforce",
    prefix="wf",
    branch_label="workforce",
    db_schema=module_schema("workforce"),
)

FX_POLICY_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="fx_policy",
    prefix="fx",
    branch_label="fx_policy",
    db_schema=module_schema("fx_policy"),
)

# ── The customer-journey owners (audit of Sub PR #2624, 2026-08-22) ─────────
#
# Four journey-shaped owners the Sub journey audit found have substantive
# durable state in Sub and no owner anywhere in this ledger. Allocated together,
# and allocated BEFORE their packages land, for the same reason the commerce and
# ADR-0040 rows above were: uniqueness is a property of THIS ledger and no
# branch can see a sibling branch's claim.
#
# Each is deliberately NARROWER than the journey it closes. The journey crosses
# owners; the module owns one decision inside it.

# Service delivery: the readiness decision between a sold commercial order and a
# realized service. `orders` (commercial), `fulfillment` (saga mechanics),
# `work_orders` (field execution) and `services` (realized lifecycle) each keep
# their own row above — this one owns only the delivery order and whether it is
# ready to activate. `so` was free and reads directly.
SERVICE_ORDERS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="service_orders",
    prefix="so",
    branch_label="service_orders",
    db_schema=module_schema("serviceorders"),
)

# Payment intent and its confirmation correlation. NOT receivables: `billing`
# owns settlement allocation, `banking` owns accounts and `integration` owns
# provider transport. `pm` rather than `pa`/`pb`/`py`, which are already Party,
# Payables and Payroll — three neighbouring money concepts whose permanent
# database identity must not be confusable.
PAYMENTS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="payments",
    prefix="pm",
    branch_label="payments",
    db_schema=module_schema("payments"),
    lock_rank=200,
)

# The durable customer-initiated change request — plan change, relocation,
# vacation hold/resume — and its checkpoints across Qualification, Billing,
# Fulfillment, Services and Access. A three-letter `sch` rather than a second
# two-letter `sc`-alike, because `sc` is Service Catalog and `so` is Service
# Orders: three neighbouring service concepts, exactly the case the `sa`
# arbitration above says must not share a mnemonic shape.
SERVICE_CHANGES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="service_changes",
    prefix="sch",
    branch_label="service_changes",
    db_schema=module_schema("servicechanges"),
)

# Versioned escalation policy, its instances, acknowledgement and cancellation
# across tickets, outages and Inbox. `durable_timers` provides scheduling and
# Messaging/Integrator performs delivery; neither decides who is escalated to.
OPERATIONAL_ESCALATIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="operational_escalations",
    prefix="oe",
    branch_label="operational_escalations",
    db_schema=module_schema("escalations"),
)

# Response-time promises on an opaque subject: targets, running clocks, paused
# time with a recorded reason, and warning/breach observations. `durable_timers`
# schedules the sweeps, `operational_escalations` decides the consequence, and
# Messaging/Integrator delivers; none of them owns the clock.
RESPONSE_OBLIGATIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="response_obligations",
    prefix="ro",
    branch_label="response_obligations",
    db_schema=module_schema("sla"),
)

# Academy is the qualifying source and first adopter of the reusable learning
# domain. Reserve its physical identity before any module source is introduced;
# allocation alone transfers no learning data or writer authority.
LEARNING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="learning",
    prefix="lr",
    branch_label="learning",
    db_schema=module_schema("learning"),
)

# The tenant-plane composition of money flows over published owners. Reserving
# the physical identity transfers no data or writer authority; the package holds
# instance state only and never money facts.
MONEY_FLOWS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="money_flows",
    prefix="mf",
    branch_label="money_flows",
    db_schema=module_schema("mflows"),
    lock_rank=700,
)

# Starter parity programme Wave 0 (decision D3, 2026-11-24): physical identity
# reserved for the new stateful modules BEFORE any of their source exists.
# Allocation only - no data, writer authority or package is transferred.
STAFF_LOANS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="staff_loans",
    prefix="sl",
    branch_label="staff_loans",
    db_schema=module_schema("sloans"),
)
LEAVE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="leave",
    prefix="lv",
    branch_label="leave",
    db_schema=module_schema("leave"),
)
LEASES_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="leases",
    prefix="le",
    branch_label="leases",
    db_schema=module_schema("leases"),
)
ATTENDANCE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="attendance",
    prefix="atn",
    branch_label="attendance",
    db_schema=module_schema("attend"),
)
HR_LIFECYCLE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="hr_lifecycle",
    prefix="hl",
    branch_label="hr_lifecycle",
    db_schema=module_schema("hrlife"),
)
PERFORMANCE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="performance",
    prefix="pf",
    branch_label="performance",
    db_schema=module_schema("perf"),
)
RECRUITMENT_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="recruitment",
    prefix="rt",
    branch_label="recruitment",
    db_schema=module_schema("recruit"),
)
EMPLOYEE_RELATIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="employee_relations",
    prefix="er",
    branch_label="employee_relations",
    db_schema=module_schema("emprel"),
)
CALENDAR_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="calendar",
    prefix="cd",
    branch_label="calendar",
    db_schema=module_schema("calendar"),
)
FLEET_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="fleet",
    prefix="fl",
    branch_label="fleet",
    db_schema=module_schema("fleet"),
)
HELP_CENTRE_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="help_centre",
    prefix="hc",
    branch_label="help_centre",
    db_schema=module_schema("helpctr"),
)
WEBHOOKS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="webhooks",
    prefix="wh",
    branch_label="webhooks",
    db_schema=module_schema("webhooks"),
)

NOTIFICATIONS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="notifications",
    prefix="nf",
    branch_label="notifications",
    db_schema=module_schema("notify"),
)
REPORTING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="reporting",
    prefix="rp",
    branch_label="reporting",
    db_schema=module_schema("reporting"),
)
CUSTOM_FIELDS_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="custom_fields",
    prefix="cf",
    branch_label="custom_fields",
    db_schema=module_schema("custfld"),
)

# Document rendering's issued-document register (the renderers stay stateless).
DOCUMENT_RENDERING_MIGRATION_OWNER: Final[MigrationOwner] = MigrationOwner(
    owner="document_rendering",
    prefix="dr",
    branch_label="document_rendering",
    db_schema=module_schema("docrender"),
)

MIGRATION_OWNER_LEDGER: Final[tuple[MigrationOwner, ...]] = (
    *HOST_MIGRATION_OWNERS,
    TEMPLATE_STUDIO_MIGRATION_OWNER,
    TICKETING_MIGRATION_OWNER,
    INTEGRATION_MIGRATION_OWNER,
    RELEASE_CATALOG_MIGRATION_OWNER,
    ENTITLEMENT_ALLOCATION_MIGRATION_OWNER,
    APPLICATION_DIRECTORY_MIGRATION_OWNER,
    FILES_MIGRATION_OWNER,
    IMPORTS_MIGRATION_OWNER,
    APPROVALS_MIGRATION_OWNER,
    NUMBERING_MIGRATION_OWNER,
    PEOPLE_MIGRATION_OWNER,
    CAMPAIGNS_MIGRATION_OWNER,
    DURABLE_TIMERS_MIGRATION_OWNER,
    COMMERCIAL_AGREEMENTS_MIGRATION_OWNER,
    LICENSING_MIGRATION_OWNER,
    DEPLOYMENT_CONTROL_MIGRATION_OWNER,
    BRAND_PROFILES_MIGRATION_OWNER,
    MEDIA_OBSERVATIONS_MIGRATION_OWNER,
    CONTENT_MIGRATION_OWNER,
    PUBLISHING_MIGRATION_OWNER,
    SITES_MIGRATION_OWNER,
    INVENTORY_MIGRATION_OWNER,
    ASSETS_MIGRATION_OWNER,
    IPAM_MIGRATION_OWNER,
    NETWORK_INVENTORY_MIGRATION_OWNER,
    NETWORK_OBSERVABILITY_MIGRATION_OWNER,
    NETWORK_TOPOLOGY_MIGRATION_OWNER,
    NETWORK_ASSURANCE_MIGRATION_OWNER,
    NETWORK_CONTROL_MIGRATION_OWNER,
    FIBER_PLANT_MIGRATION_OWNER,
    NETWORK_ACCESS_MIGRATION_OWNER,
    PON_ACCESS_MIGRATION_OWNER,
    POSITIONING_MIGRATION_OWNER,
    REFERRALS_MIGRATION_OWNER,
    RESELLER_MANAGEMENT_MIGRATION_OWNER,
    ACCOUNTING_MIGRATION_OWNER,
    ANALYTICS_MIGRATION_OWNER,
    BANKING_MIGRATION_OWNER,
    DOCUMENTS_MIGRATION_OWNER,
    EXPENSES_MIGRATION_OWNER,
    FINANCE_MIGRATION_OWNER,
    INBOX_MIGRATION_OWNER,
    PARTY_MIGRATION_OWNER,
    PAYABLES_MIGRATION_OWNER,
    PAYROLL_MIGRATION_OWNER,
    PROCUREMENT_MIGRATION_OWNER,
    PROJECTS_MIGRATION_OWNER,
    RECORDS_MIGRATION_OWNER,
    SURVEYS_MIGRATION_OWNER,
    TAX_MIGRATION_OWNER,
    WORK_ORDERS_MIGRATION_OWNER,
    WEB_ANALYTICS_MIGRATION_OWNER,
    FULFILLMENT_MIGRATION_OWNER,
    SALES_MIGRATION_OWNER,
    SUPPORT_ACCESS_MIGRATION_OWNER,
    SERVICE_ACCESS_POLICY_MIGRATION_OWNER,
    FORMS_MIGRATION_OWNER,
    SUPPORT_FLOWS_MIGRATION_OWNER,
    WORKFLOW_RUNTIME_MIGRATION_OWNER,
    PLATFORM_HEALTH_MIGRATION_OWNER,
    REMOTE_ACCESS_MIGRATION_OWNER,
    COMPLIANCE_REPORTING_MIGRATION_OWNER,
    AI_OPERATIONS_MIGRATION_OWNER,
    BILLING_MIGRATION_OWNER,
    COLLECTIONS_MIGRATION_OWNER,
    ORDERS_MIGRATION_OWNER,
    SUBSCRIPTIONS_MIGRATION_OWNER,
    DOMAINS_MIGRATION_OWNER,
    HOSTING_MIGRATION_OWNER,
    CUSTOMERS_MIGRATION_OWNER,
    SERVICE_CATALOG_MIGRATION_OWNER,
    QUALIFICATION_MIGRATION_OWNER,
    SERVICES_MIGRATION_OWNER,
    USAGE_MIGRATION_OWNER,
    USAGE_RATING_MIGRATION_OWNER,
    INBOX_OPERATIONS_MIGRATION_OWNER,
    WORKFORCE_MIGRATION_OWNER,
    FX_POLICY_MIGRATION_OWNER,
    SERVICE_ORDERS_MIGRATION_OWNER,
    PAYMENTS_MIGRATION_OWNER,
    SERVICE_CHANGES_MIGRATION_OWNER,
    OPERATIONAL_ESCALATIONS_MIGRATION_OWNER,
    RESPONSE_OBLIGATIONS_MIGRATION_OWNER,
    LEARNING_MIGRATION_OWNER,
    MONEY_FLOWS_MIGRATION_OWNER,
    STAFF_LOANS_MIGRATION_OWNER,
    LEAVE_MIGRATION_OWNER,
    LEASES_MIGRATION_OWNER,
    ATTENDANCE_MIGRATION_OWNER,
    HR_LIFECYCLE_MIGRATION_OWNER,
    PERFORMANCE_MIGRATION_OWNER,
    RECRUITMENT_MIGRATION_OWNER,
    EMPLOYEE_RELATIONS_MIGRATION_OWNER,
    CALENDAR_MIGRATION_OWNER,
    FLEET_MIGRATION_OWNER,
    HELP_CENTRE_MIGRATION_OWNER,
    WEBHOOKS_MIGRATION_OWNER,
    STAFF_WORKSPACE_MIGRATION_OWNER,
    NOTIFICATIONS_MIGRATION_OWNER,
    REPORTING_MIGRATION_OWNER,
    CUSTOM_FIELDS_MIGRATION_OWNER,
    DOCUMENT_RENDERING_MIGRATION_OWNER,
)


# ── Serialization: the ledger's content digest ──────────────────────────────
#
# ## Why a digest, and why not a counter
#
# `scripts/check_allocation_serialized.py` serializes a module's SOURCE behind
# its allocation. It cannot serialize one allocation behind another, because
# both sides only ever add rows and nothing about adding a row conflicts with
# adding a different row. The measured defect: two sibling branches off one
# base, one appending at the tail and one inserting mid-list with a DUPLICATE
# prefix, merge under `git merge-tree` with exit 0 and no conflict, producing a
# ledger holding two `prefix="me"` rows. The pinned-owner assertion in
# `tests/unit/test_namespaces.py` is a SET literal, so the union satisfies it;
# only the composed-ledger uniqueness check bites, and it bites after the merge,
# on a red `main`.
#
# The reason it merges clean is that the ledger has no scalar to conflict on.
# `MIGRATION_OWNER_LEDGER` is an order-insensitive tuple, `__all__` is a list,
# the pinned owners are a set literal, and `COMPATIBILITY.md`'s allocation table
# is an unordered markdown table. Every one of those absorbs an independent
# addition. The kernel's alpha version USED to be that scalar — a93 and a95 each
# bumped it, so two allocations racing for one release both had to move it — and
# the `+dev` regime at `a76a887e` removed it.
#
# A COUNTER does not restore it. Two branches can both change 90 to 91, merge
# cleanly on the identical text, and recreate the defect exactly. The value has
# to be a function of the ledger's CONTENT, so that two different additions
# necessarily produce two different literals and git has something to refuse.
#
# ## What the digest is taken over
#
# Every field of every `MigrationOwner`, canonically encoded, the rows sorted by
# `owner`. Sorting is what makes requirement six hold: a row inserted mid-list
# and the same row appended at the tail produce IDENTICAL bytes, so relocating a
# row cannot dodge the conflict by landing somewhere else in the tuple.
#
# The encoder is `dotmac_kernel.semantic_encoding` — the kernel's existing `cv1`
# encoding, reused rather than reinvented. It is the right one already: every
# value goes into a length-prefixed, self-describing frame, so no two adjacent
# field values can be reassociated into a different field split with the same
# bytes; `ABSENT` is a typed sentinel, so `db_schema=None` (a host owner writing
# into `public`) cannot collide with the string `"None"` or with `""`; and
# `digest_of` namespaces the hash by domain, so this digest can never equal some
# other document's digest by coincidence.
#
# One shape note, because it is visible in the bytes: `encode_fields` frames
# every value through `encode`, and `encode` frames `bytes` as an opaque `x`
# frame. `provides` is therefore an `x` frame wrapping the `u` (unordered) frame
# of its members — self-describing and injective, just nested one deeper than a
# hand-rolled encoding would be. Reordering `provides` deliberately does NOT
# move the digest: it is a claim set, not a sequence, and a reorder is not an
# allocation.
#
# ## What the digest does NOT do
#
# It forces a human to resolve, and nothing more. After a conflict is resolved
# the resolver can still paste both rows and recompute — which is exactly why
# `test_the_shipped_ledger_itself_composes` stays: the digest catches the race,
# that test catches a bad resolution.

#: Domain separation for `digest_of`. Versioned: a change to what is encoded
#: below is a NEW domain, never a silent rehash under this one.
MIGRATION_OWNER_LEDGER_DIGEST_DOMAIN: Final[str] = "dotmac.migration_owner_ledger.v1"

#: The shape a committed digest literal must have. Checked separately from the
#: value so a TRUNCATED or hand-edited digest fails as malformed rather than as
#: a mismatch — the two have different repairs.
_LEDGER_DIGEST_PATTERN: Final[re.Pattern[str]] = re.compile(
    rf"\A{re.escape(CANONICAL_ALGORITHM)}:[0-9a-f]{{64}}\Z"
)


class LedgerDigestError(NamespaceError):
    """The committed ledger digest is stale, malformed, or not recomputable."""


def encode_migration_owner(owner: MigrationOwner) -> bytes:
    """One owner's every field, canonically encoded.

    Every field is named and framed, including the two optional ones, which
    encode as the typed `ABSENT` sentinel when unset rather than being omitted.
    Omitting them would make a row with no `db_schema` and a row with no
    `legacy_revision_pattern` produce the same field count, and a shorter
    encoding is exactly where an injective encoder stops being injective.
    """
    return encode_fields(
        (
            ("owner", owner.owner),
            ("prefix", owner.prefix),
            ("branch_label", owner.branch_label),
            ("db_schema", owner.db_schema if owner.db_schema is not None else ABSENT),
            (
                "legacy_revision_pattern",
                owner.legacy_revision_pattern
                if owner.legacy_revision_pattern is not None
                else ABSENT,
            ),
            ("provides", encode_unordered(encode(name) for name in owner.provides)),
            ("lock_rank", owner.lock_rank if owner.lock_rank is not None else ABSENT),
        )
    )


def encode_migration_owner_ledger(ledger: Sequence[MigrationOwner]) -> bytes:
    """The whole ledger's canonical bytes, rows sorted by `owner`.

    Sorted, not as declared: position in the tuple is a formatting choice, and
    a serialization mechanism that a mid-list insert could dodge would not be
    one. `owner` is unique across the ledger (`NamespaceRegistry` refuses a
    duplicate), so the sort is total and the ordering never depends on a tie.
    """
    return _encode_ordered_frames(
        encode_migration_owner(owner)
        for owner in sorted(ledger, key=lambda row: row.owner)
    )


def migration_owner_ledger_digest(
    ledger: Sequence[MigrationOwner] | None = None,
) -> str:
    """Recompute the ledger's content digest. Pure: no I/O, no git, no clock."""
    rows = MIGRATION_OWNER_LEDGER if ledger is None else ledger
    return digest_of(
        MIGRATION_OWNER_LEDGER_DIGEST_DOMAIN, encode_migration_owner_ledger(rows)
    )


#: The committed content digest of `MIGRATION_OWNER_LEDGER`.
#:
#: THIS LITERAL IS THE SERIALIZATION POINT. Every commit that adds, removes or
#: edits a ledger row must recompute and update it — run
#: `python -c "from dotmac_kernel.namespaces import migration_owner_ledger_digest
#: as d; print(d())"` and paste the result. Two sibling allocation branches then
#: necessarily write two different strings on this one line, which is a git
#: conflict rather than a clean merge into a broken ledger.
#:
#: It is `cv1:` and not `sha256:` because the bytes are the kernel's `cv1`
#: semantic encoding, domain-separated by `digest_of`. Naming it `sha256:` would
#: advertise a plain SHA-256 over some unstated serialization and invite a
#: consumer to recompute the wrong thing.
MIGRATION_OWNER_LEDGER_DIGEST: Final[str] = (
    "cv1:9256c2b730798420e1fbc6fe5af4a0e263b9d98095b36084be7e411578180881"
)


def verify_migration_owner_ledger_digest(
    ledger: Sequence[MigrationOwner] | None = None,
    digest: str | None = None,
) -> None:
    """Raise `LedgerDigestError` unless the committed digest is well-formed and current.

    Two distinct failures, reported distinctly because they have different
    repairs: a MALFORMED literal (truncated, wrong algorithm, uppercase hex,
    hand-typed) means the value was never a digest at all; a STALE one means the
    ledger moved and the literal did not — which, on an allocation branch, is
    the commit that would have merged cleanly into a duplicate.
    """
    committed = MIGRATION_OWNER_LEDGER_DIGEST if digest is None else digest
    if not _LEDGER_DIGEST_PATTERN.fullmatch(committed):
        raise LedgerDigestError(
            f"MIGRATION_OWNER_LEDGER_DIGEST is malformed: {committed!r} is not "
            f"{CANONICAL_ALGORITHM}:<64 lowercase hex digits>"
        )
    recomputed = migration_owner_ledger_digest(ledger)
    if committed != recomputed:
        raise LedgerDigestError(
            "MIGRATION_OWNER_LEDGER_DIGEST is stale: the ledger digests to "
            f"{recomputed} but the committed literal is {committed}. Every "
            "commit that changes a ledger row must update that literal — it is "
            "the only thing that makes two sibling allocations conflict."
        )


# ── The composed registry ───────────────────────────────────────────────────


class NamespaceRegistry:
    """The validated set of database namespaces and migration owners.

    Construction is validation: a registry that exists is a composition whose
    owners have distinct schemas, distinct migration prefixes, distinct branch
    labels, and no contested table. Every failure raises a `NamespaceError`
    subclass — fail closed, never a half-namespaced database.
    """

    __slots__ = (
        "_owners",
        "_tables_by_schema",
        "_platform_tables_by_schema",
        "_installed_planes_by_schema",
    )

    def __init__(
        self,
        owners: Iterable[MigrationOwner],
        *,
        tables_by_owner: Mapping[str, Sequence[str]] | None = None,
        platform_tables_by_owner: Mapping[str, Sequence[str]] | None = None,
        installed_planes_by_owner: Mapping[str, Sequence[ModulePlane]] | None = None,
    ) -> None:
        declared = tuple(owners)
        self._check_unique(declared, "owner", lambda o: o.owner, NamespaceError)
        self._check_unique(
            declared,
            "Postgres schema",
            lambda o: o.db_schema,
            DuplicateSchemaError,
        )
        self._check_unique(
            declared,
            "migration prefix",
            lambda o: o.prefix,
            DuplicateMigrationPrefixError,
        )
        self._check_unique(
            declared,
            "branch label",
            lambda o: o.branch_label,
            DuplicateBranchLabelError,
        )
        self._check_unique(declared, "lock rank", lambda o: o.lock_rank, NamespaceError)
        self._owners: tuple[MigrationOwner, ...] = declared
        tenant_declared = tables_by_owner or {}
        platform_declared = platform_tables_by_owner or {}
        # Claim BOTH planes in one pass, so "one table, one owning module" is a
        # fact about the schema rather than about a plane. Two modules could
        # otherwise claim the same name in different planes and neither would
        # collide.
        combined: dict[str, Sequence[str]] = {
            owner: (
                *tenant_declared.get(owner, ()),
                *platform_declared.get(owner, ()),
            )
            for owner in {*tenant_declared, *platform_declared}
        }
        self._tables_by_schema: dict[str, frozenset[str]] = self._claim_tables(
            declared, combined
        )
        # The classification, kept separately: `declared_tables` stays the full
        # ownership set the catalog gate checks in both directions, while this
        # is what tells it WHICH contract each table is held to.
        self._platform_tables_by_schema: dict[str, frozenset[str]] = self._claim_tables(
            declared, platform_declared
        )
        schema_of = {o.owner: o.db_schema for o in declared}
        effective_installed = installed_planes_by_owner
        if effective_installed is None:
            # Direct registry construction is a declaration-only view used by
            # namespace tests and tooling. Preserve the historical atomic
            # default: every plane explicitly declared for an owner is present.
            effective_installed = {
                owner: (
                    *((ModulePlane.TENANT,) if tenant_declared.get(owner) else ()),
                    *((ModulePlane.PLATFORM,) if platform_declared.get(owner) else ()),
                )
                for owner in {*tenant_declared, *platform_declared}
            }
        self._installed_planes_by_schema: dict[str, frozenset[ModulePlane]] = {}
        for owner, planes in effective_installed.items():
            schema = schema_of.get(owner)
            if schema is None:
                continue
            self._installed_planes_by_schema[schema] = frozenset(planes)

    # ── Construction from manifests ─────────────────────────────────────────

    @classmethod
    def from_manifests(
        cls,
        manifests: Iterable[AnyManifest],
        *,
        ledger: Sequence[MigrationOwner] = MIGRATION_OWNER_LEDGER,
        host_owners: Sequence[MigrationOwner] = HOST_MIGRATION_OWNERS,
        module_planes: Sequence[ModulePlaneSelection] | None = None,
    ) -> NamespaceRegistry:
        """Build the registry for an installed module set.

        A manifest that declares no `short_code` is stateless: it contributes no
        namespace and no migration owner. A stateful manifest must match its
        ledger row exactly — see the module docstring's immutability layers.
        """
        manifests = tuple(manifests)
        selections = (
            validate_module_plane_selections(manifests, module_planes)
            if module_planes is not None
            else ()
        )
        selection_by_code = {selection.module: selection for selection in selections}

        # Validate the WHOLE shipped allocation ledger, not just the owners this
        # deployment happens to install. The ledger is what makes prefixes,
        # schemas and branch labels fleet-wide reservations; allowing dormant
        # rows to collide would defer the failure until their first joint
        # composition and make "globally unique" untrue in the meantime.
        ledger_registry = cls(ledger)
        by_owner = {entry.owner: entry for entry in ledger_registry.owners()}
        for host in host_owners:
            allocated_host = by_owner.get(host.owner)
            if allocated_host != host:
                raise NamespaceAllocationError(
                    f"host migration owner {host.owner!r} is absent from or "
                    "contradicts dotmac_kernel.namespaces."
                    "MIGRATION_OWNER_LEDGER"
                )
        owners: list[MigrationOwner] = list(host_owners)
        tables_by_owner: dict[str, Sequence[str]] = {}
        platform_by_owner: dict[str, Sequence[str]] = {}
        installed_planes_by_owner: dict[str, Sequence[ModulePlane]] = {}
        for manifest in manifests:
            # Duck-typed on purpose: a plain `FeatureManifest` has no D1
            # declaration at all and is simply stateless here, so this module
            # never needs a runtime import of `dotmac_kernel.modules`.
            declare = getattr(manifest, "migration_owner", None)
            declared = declare() if callable(declare) else None
            if declared is None:
                continue
            allocated = by_owner.get(declared.owner)
            if allocated is None:
                raise UnallocatedNamespaceError(
                    f"module {declared.owner!r} declares schema "
                    f"{declared.db_schema!r} / prefix {declared.prefix!r} with "
                    "no row in dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER "
                    "— allocate it there (and release the kernel) before the "
                    "module can own a namespace"
                )
            drift = {
                field_name: (getattr(allocated, field_name), got)
                for field_name, got in (
                    ("db_schema", declared.db_schema),
                    ("prefix", declared.prefix),
                    ("branch_label", declared.branch_label),
                )
                if getattr(allocated, field_name) != got
            }
            if drift:
                listed = ", ".join(
                    f"{name}: ledger {want!r} != manifest {got!r}"
                    for name, (want, got) in sorted(drift.items())
                )
                raise NamespaceAllocationError(
                    f"module {declared.owner!r} contradicts its immutable "
                    f"namespace allocation ({listed}) — a module's schema is "
                    "where its data physically lives; changing it is a data "
                    "migration, not an edit"
                )
            owners.append(allocated)
            tables_by_owner[allocated.owner] = tuple(getattr(manifest, "tables", ()))
            platform_by_owner[allocated.owner] = tuple(
                getattr(manifest, "platform_tables", ())
            )
            selection = selection_by_code.get(str(getattr(manifest, "code", "")))
            installed_planes_by_owner[allocated.owner] = (
                tuple(ModulePlane(plane) for plane in selection.planes)
                if selection is not None
                else declared_planes(manifest)
            )
        return cls(
            owners,
            tables_by_owner=tables_by_owner,
            platform_tables_by_owner=platform_by_owner,
            installed_planes_by_owner=installed_planes_by_owner,
        )

    # ── Validation helpers ──────────────────────────────────────────────────

    @staticmethod
    def _check_unique(
        owners: Sequence[MigrationOwner],
        what: str,
        key: Callable[[MigrationOwner], object],
        error: type[NamespaceError],
    ) -> None:
        seen: dict[object, str] = {}
        for owner in owners:
            value = key(owner)
            if value is None:
                continue
            if value in seen:
                raise error(
                    f"{what} {value!r} claimed by both {seen[value]!r} and "
                    f"{owner.owner!r} — a namespace has exactly one owner"
                )
            seen[value] = owner.owner

    @staticmethod
    def _claim_tables(
        owners: Sequence[MigrationOwner],
        tables_by_owner: Mapping[str, Sequence[str]],
    ) -> dict[str, frozenset[str]]:
        schema_of = {o.owner: o.db_schema for o in owners}
        claimed: dict[str, str] = {}
        out: dict[str, set[str]] = {}
        for owner_name, tables in tables_by_owner.items():
            schema = schema_of.get(owner_name)
            if schema is None:
                raise HostSchemaClaimError(
                    f"module {owner_name!r} declares tables but owns no module "
                    f"schema — {HOST_SCHEMA!r} is not available to installable "
                    "modules (ADR-0006 D1)"
                )
            for table in tables:
                if not _TABLE_NAME_RE.match(table):
                    raise NamespaceError(
                        f"module {owner_name!r} declares table {table!r}: table "
                        "names are unqualified and lowercase; the module's "
                        "schema qualifies them"
                    )
                key = qualified(schema, table)
                if key in claimed:
                    raise DuplicateTableOwnerError(
                        f"table {key} claimed by both {claimed[key]!r} and "
                        f"{owner_name!r} — one table, one owning module"
                    )
                claimed[key] = owner_name
                out.setdefault(schema, set()).add(table)
        return {schema: frozenset(tables) for schema, tables in out.items()}

    # ── Reading the registry ────────────────────────────────────────────────

    def owners(self) -> tuple[MigrationOwner, ...]:
        """Every migration owner in this composition (host owners included)."""
        return self._owners

    def module_schemas(self) -> tuple[str, ...]:
        """Every registered module schema, sorted — the set the post-migration
        live-catalog gate walks."""
        return tuple(sorted(o.db_schema for o in self._owners if o.db_schema))

    def owner_for_branch(self, label: str) -> MigrationOwner | None:
        """The owner a branch label attributes to — the mechanism that makes an
        `alembic_version` row explainable (ADR-0006 D1, item 5)."""
        for owner in self._owners:
            if owner.branch_label == label:
                return owner
        return None

    def owner_for_prefix(self, prefix: str) -> MigrationOwner | None:
        for owner in self._owners:
            if owner.prefix == prefix:
                return owner
        return None

    def get(self, owner: str) -> MigrationOwner | None:
        for candidate in self._owners:
            if candidate.owner == owner:
                return candidate
        return None

    def declared_tables(self, schema: str) -> frozenset[str]:
        """Every table the owning module declares in `schema`, BOTH planes
        (empty if it declares none)."""
        return self._tables_by_schema.get(schema, frozenset())

    def declared_platform_tables(self, schema: str) -> frozenset[str]:
        """The subset of `declared_tables` held to the PLATFORM contract.

        No `tenant_id`, no RLS, granted to the platform roles and REVOKEd from
        the tenant application role — see ADR-0023. Always a subset of
        `declared_tables(schema)`; everything not in it is tenant-scoped.
        """
        return self._platform_tables_by_schema.get(schema, frozenset())

    def tenant_plane_installed(self, schema: str) -> bool:
        """Whether this assembly explicitly installed the tenant plane."""
        return ModulePlane.TENANT in self._installed_planes_by_schema.get(
            schema, frozenset()
        )

    def platform_plane_installed(self, schema: str) -> bool:
        """Whether this assembly explicitly installed the platform plane."""
        return ModulePlane.PLATFORM in self._installed_planes_by_schema.get(
            schema, frozenset()
        )

    def expected_tables(self, schema: str) -> frozenset[str]:
        """The tables that should ACTUALLY exist here, not merely be declared.

        The assembly's plane selection — never prerequisite availability —
        determines this set. Atomic modules default to every declared plane.

        Deliberately a SEPARATE reader from `declared_tables`, which stays the
        full ownership claim that table-ownership and static checks need: who
        owns a name does not change per assembly, only what got built does.
        """
        expected: set[str] = set()
        platform = self.declared_platform_tables(schema)
        tenant = self.declared_tables(schema) - platform
        if self.tenant_plane_installed(schema):
            expected.update(tenant)
        if self.platform_plane_installed(schema):
            expected.update(platform)
        return frozenset(expected)

    def table_owner(self, schema: str, table: str) -> str | None:
        for owner in self._owners:
            if owner.db_schema == schema and table in self.declared_tables(schema):
                return owner.owner
        return None


__all__ = [
    "APPLICATION_DIRECTORY_MIGRATION_OWNER",
    "APPROVALS_MIGRATION_OWNER",
    "ASSEMBLY_MIGRATION_OWNER",
    "CAMPAIGNS_MIGRATION_OWNER",
    "CUSTOMERS_MIGRATION_OWNER",
    "FILES_MIGRATION_OWNER",
    "FULFILLMENT_MIGRATION_OWNER",
    "HOST_MIGRATION_OWNERS",
    "HOST_SCHEMA",
    "IMPORTS_MIGRATION_OWNER",
    "INTEGRATION_MIGRATION_OWNER",
    "INBOX_OPERATIONS_MIGRATION_OWNER",
    "KERNEL_MIGRATION_OWNER",
    "MAX_IDENTIFIER_LENGTH",
    "MAX_MIGRATION_PREFIX_LENGTH",
    "MAX_REVISION_ID_LENGTH",
    "MIGRATION_OWNER_LEDGER",
    "PEOPLE_MIGRATION_OWNER",
    "QUALIFICATION_MIGRATION_OWNER",
    "REFERRALS_MIGRATION_OWNER",
    "RESELLER_MANAGEMENT_MIGRATION_OWNER",
    "WEB_ANALYTICS_MIGRATION_OWNER",
    "SALES_MIGRATION_OWNER",
    "SUPPORT_ACCESS_MIGRATION_OWNER",
    "SERVICE_ACCESS_POLICY_MIGRATION_OWNER",
    "FORMS_MIGRATION_OWNER",
    "SUPPORT_FLOWS_MIGRATION_OWNER",
    "WORKFLOW_RUNTIME_MIGRATION_OWNER",
    "PLATFORM_HEALTH_MIGRATION_OWNER",
    "REMOTE_ACCESS_MIGRATION_OWNER",
    "COMPLIANCE_REPORTING_MIGRATION_OWNER",
    "AI_OPERATIONS_MIGRATION_OWNER",
    "BILLING_MIGRATION_OWNER",
    "COLLECTIONS_MIGRATION_OWNER",
    "ORDERS_MIGRATION_OWNER",
    "SUBSCRIPTIONS_MIGRATION_OWNER",
    "DOMAINS_MIGRATION_OWNER",
    "HOSTING_MIGRATION_OWNER",
    "SERVICE_CATALOG_MIGRATION_OWNER",
    "SERVICES_MIGRATION_OWNER",
    "SERVICE_ORDERS_MIGRATION_OWNER",
    "PAYMENTS_MIGRATION_OWNER",
    "SERVICE_CHANGES_MIGRATION_OWNER",
    "OPERATIONAL_ESCALATIONS_MIGRATION_OWNER",
    "RESPONSE_OBLIGATIONS_MIGRATION_OWNER",
    "LEARNING_MIGRATION_OWNER",
    "MONEY_FLOWS_MIGRATION_OWNER",
    "STAFF_LOANS_MIGRATION_OWNER",
    "LEAVE_MIGRATION_OWNER",
    "LEASES_MIGRATION_OWNER",
    "ATTENDANCE_MIGRATION_OWNER",
    "HR_LIFECYCLE_MIGRATION_OWNER",
    "PERFORMANCE_MIGRATION_OWNER",
    "RECRUITMENT_MIGRATION_OWNER",
    "EMPLOYEE_RELATIONS_MIGRATION_OWNER",
    "CALENDAR_MIGRATION_OWNER",
    "FLEET_MIGRATION_OWNER",
    "HELP_CENTRE_MIGRATION_OWNER",
    "WEBHOOKS_MIGRATION_OWNER",
    "STAFF_WORKSPACE_MIGRATION_OWNER",
    "NOTIFICATIONS_MIGRATION_OWNER",
    "REPORTING_MIGRATION_OWNER",
    "CUSTOM_FIELDS_MIGRATION_OWNER",
    "TICKETING_MIGRATION_OWNER",
    "RELEASE_CATALOG_MIGRATION_OWNER",
    "ENTITLEMENT_ALLOCATION_MIGRATION_OWNER",
    "MIGRATION_OWNER_LEDGER_DIGEST",
    "MIGRATION_OWNER_LEDGER_DIGEST_DOMAIN",
    "LedgerDigestError",
    "encode_migration_owner",
    "encode_migration_owner_ledger",
    "migration_owner_ledger_digest",
    "verify_migration_owner_ledger_digest",
    "MODULE_SCHEMA_PREFIX",
    "RESERVED_SCHEMAS",
    "REVISION_SEQUENCE_DIGITS",
    "DuplicateBranchLabelError",
    "DuplicateMigrationPrefixError",
    "DuplicateSchemaError",
    "DuplicateTableOwnerError",
    "DURABLE_TIMERS_MIGRATION_OWNER",
    "FX_POLICY_MIGRATION_OWNER",
    "HostSchemaClaimError",
    "InvalidMigrationPrefixError",
    "InvalidRevisionIdError",
    "InvalidSchemaError",
    "MigrationOwner",
    "NamespaceAllocationError",
    "NamespaceError",
    "NamespaceRegistry",
    "UnallocatedNamespaceError",
    "USAGE_MIGRATION_OWNER",
    "USAGE_RATING_MIGRATION_OWNER",
    "WORKFORCE_MIGRATION_OWNER",
    "module_schema",
    "qualified",
    "revision_id",
    "revision_id_pattern",
    "schema_table_args",
    "validate_branch_label",
    "validate_migration_prefix",
    "validate_schema",
    "validate_short_code",
]
