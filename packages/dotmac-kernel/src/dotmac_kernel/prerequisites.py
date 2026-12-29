"""Logical migration prerequisites — what a lineage needs, not who provides it.

A module lineage that needs another lineage's *effects* has, until now, had one
way to say so: a physical Alembic edge naming a foreign revision.

```python
depends_on = ("0001_initial_tenant_schema",)   # dotmac-files, before this module
```

That edge is a lie in every assembly that does not run the named lineage. It
says "files needs kernel revision 0001", when what files actually needs is a
tenant catalogue to point a foreign key at and three database roles to grant to.
Kernel 0001 is one *provider* of those effects. It is not the requirement.

## Why the distinction is load-bearing

ERP hosts `public.tenants` in its own lineage (`20260813_tenant_projection`) and
therefore can never run kernel 0001 — that revision creates `public.tenants`
unconditionally as its first table, so the collision is permanent and structural.
Under the physical-edge model, `dotmac-files` is simply not installable in ERP,
and the only ways out are all forbidden: stamp the revision, patch the kernel
migration with a product conditional, or converge ERP's whole identity/RBAC/audit
estate onto kernel 0001 — coupling byte storage to credentials, sessions, roles
and audit for no domain reason.

Naming the requirement instead of the provider dissolves that. `dotmac-files`
requires `tenant_scope_catalog.v1`; the Starter binds it to kernel 0001's effects
and ERP binds it to `20260813_tenant_projection`. Both are truthful, and the
module names neither.

## The three parts

1. **Vocabulary** — a `PrerequisiteSpec` naming one verifiable database
   capability. An open **declaration registry**, never an enum (ADR-0008): a
   product names a new prerequisite without a kernel change.
2. **Declaration** — a module's `ModuleManifest.requires`, and the answering
   `MigrationOwner.provides`.
3. **Binding** — per assembly, checked in, installed at Alembic startup. This is
   what turns the logical requirement back into a real physical edge, so
   ordering stays exactly as correct as a hand-authored `depends_on`.

## A binding may not merely assert

The declaration is precisely the thing that can lie, so it is never the only
control. Two independent guards sit underneath it, both in
`dotmac_kernel.migrations.verify`:

- a **fail-closed live verifier** that inspects real catalog state before the
  requiring migration proceeds — the table shape, the function semantics, the
  roles — so a stamped or aliased provider fails against the database; and
- an **order canary** asserting the provider revision is already recorded in
  `alembic_version`, so a binding cannot point at a revision that has not run.

A binding that names a revision which neither exists nor ran fails at
`alembic upgrade`, loudly, before any DDL.

## A binding never moves once released

Alembic counts everything a recorded revision waits for as applied. Pointing an
existing binding at a newer provider revision therefore makes a database that
already holds the requiring revision skip that provider revision, without a word.
So a released prerequisite keeps its provider AND its verifier: a verifier that
asks more than the bound revision supplies would force the binding to move. A
stronger contract is a new `.vN`, required by a new module revision.
`dotmac_kernel.migrations.revisions.moved_dependencies` checks an assembly.

Pure and in-memory, like `namespaces`: no database, no I/O, no FastAPI app. The
SQL that verifies these prerequisites lives in `dotmac_kernel.migrations.verify`,
which is imported by migrations only.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from importlib import import_module
from typing import Final

from dotmac_kernel.planes import ModulePlane, selected_module_planes

#: Dotted `module.path:ATTRIBUTE` naming this assembly's binding sequence, for
#: entry points that never run `env.py` (`alembic heads`, `history`, `show`).
BINDINGS_ENV_VAR: Final[str] = "DOTMAC_MIGRATION_BINDINGS"

# ── Name shape ──────────────────────────────────────────────────────────────

# `<name>.v<major>`. The version is part of the identity, not metadata: a
# prerequisite whose verified contract changes is a NEW prerequisite, because
# every existing binding was accepted against the old contract and silently
# re-pointing them is the drift this module exists to prevent.
_PREREQUISITE_RE: Final[re.Pattern[str]] = re.compile(
    r"^[a-z][a-z0-9_]{2,47}\.v[1-9][0-9]{0,2}$"
)

# Alembic revision ids. Kept deliberately permissive about *shape* — a binding
# may legitimately name a legacy host revision (`0001_initial_tenant_schema`) or
# a strict D1 module revision (`fi_0001_stored_files`).
#
# LENGTH is deliberately NOT capped at 32 here, and the distinction matters.
# `namespaces.MAX_REVISION_ID_LENGTH` caps a MODULE's own revision ids at 32,
# because a module must install into *anyone's* assembly, including one using
# Alembic's default `alembic_version` table — `alembic/ddl/impl.py` declares
# `Column("version_num", String(32))`, and a module that overran it would be
# uninstallable rather than merely inconvenient. That rule is right and stays.
#
# `provider_revision` is a different thing: it names the HOST assembly's own
# revision, recorded in the HOST's own `alembic_version` table, whose width the
# host controls. Applying the module-portability cap to it refuses a binding
# the host can satisfy perfectly well. Dotmac Sub is the case in point — it
# creates `version_num` as `VARCHAR(255)` and ALTERs pre-existing tables to
# match, and carries dozens of revision ids over 32 characters (longest 44).
# Both of the revisions it wrote specifically to supply module prerequisites
# are 37 and 38 characters, so the cap made a correct binding unexpressible.
#
# The 32-char bound is therefore enforced where a foreign table's width is
# genuinely at stake, and not where it is not.
_REVISION_RE: Final[re.Pattern[str]] = re.compile(r"^[a-z0-9][a-z0-9_]{0,254}$")


# ── Errors ──────────────────────────────────────────────────────────────────


class PrerequisiteError(ValueError):
    """Base for every fail-closed prerequisite declaration/binding error."""


class InvalidPrerequisiteNameError(PrerequisiteError):
    """A prerequisite name is malformed or carries no explicit version."""


class UnknownPrerequisiteError(PrerequisiteError):
    """A lineage declared a prerequisite that no spec registers."""


class DuplicatePrerequisiteError(PrerequisiteError):
    """Two specs registered the same prerequisite name."""


class UnboundPrerequisiteError(PrerequisiteError):
    """This assembly composes a module requiring a prerequisite it never bound.

    Fail-closed by construction: an assembly that provides no tenant scope
    cannot silently compose a module that needs one.
    """


class DuplicateBindingError(PrerequisiteError):
    """One prerequisite was bound to two providers in one assembly."""


class InvalidRevisionReferenceError(PrerequisiteError):
    """A binding names a provider revision that cannot be a revision id."""


# ── Vocabulary ──────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PrerequisiteSpec:
    """One named, verifiable database capability a lineage may require.

    `summary` is not decoration — it is what a reviewer reads when deciding
    whether a proposed binding is truthful, so it states the observable effects,
    not the intent.
    """

    name: str
    summary: str
    #: The code of the module whose lineage makes the effect. Needed for an
    #: effect a step asks about with `is_bound` (`refuse_unbound_partners`).
    owner: str = ""

    def __post_init__(self) -> None:
        validate_prerequisite_name(self.name)
        if not self.summary.strip():
            raise PrerequisiteError(
                f"prerequisite {self.name!r} needs a summary describing the "
                "observable database effects a provider must supply"
            )


def validate_prerequisite_name(name: str) -> None:
    if not _PREREQUISITE_RE.match(name):
        raise InvalidPrerequisiteNameError(
            f"prerequisite name {name!r} must match {_PREREQUISITE_RE.pattern} "
            "— an explicit `.vN` is required because the version is part of the "
            "identity, not metadata"
        )


def validate_revision_reference(revision: str) -> None:
    if not _REVISION_RE.match(revision):
        raise InvalidRevisionReferenceError(
            f"provider revision {revision!r} is not a usable Alembic revision id"
        )


#: `dotmac-files` needs a foreign-key target and an RLS predicate. Kernel 0001
#: supplies both; so does ERP's `20260813_tenant_projection`, in ERP's own
#: lineage, without any kernel identity/RBAC/audit table existing at all.
TENANT_SCOPE_CATALOG_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="tenant_scope_catalog.v1",
    summary=(
        "public.tenants with the kernel Tenant column, key and index contract, "
        "and public.app_current_tenant_id() returning the app.current_tenant "
        "GUC as uuid (NULL when unset or malformed). No RLS on the catalogue."
    ),
)

#: The three roles module grants name. A module never creates them: creating a
#: role needs privileges a module migration must not assume, and a module that
#: invents its own roles is a second authority over cluster access.
MODULE_DATABASE_ROLES_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="module_database_roles.v1",
    summary=(
        "Database roles app_admin (BYPASSRLS, offline/migration), app_user "
        "(online tenant routes, RLS-enforced) and platform_api (online platform "
        "routes) exist and can be granted to. Passwords are never set here."
    ),
)

#: The at-most-once ledger `dotmac_kernel.idempotency` reads and writes.
#:
#: A module that calls `execute_once` or `execute_once_platform` depends on
#: these tables at RUNTIME, not at migration time — so without this spec the
#: lineage migrates cleanly and the first guarded call dies on `UndefinedTable`
#: against any adopter that never ran the kernel's own migrations. That is
#: exactly the state ADR-0027 exists to make impossible, and it was reachable
#: because there was no name for a module to declare.
#:
#: Both planes are named in one spec because `dotmac_kernel.idempotency`
#: publishes both entry points from one module: a consumer cannot take the
#: tenant half without linking code that references the platform table.
IDEMPOTENCY_LEDGER_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="idempotency_ledger.v1",
    summary=(
        "public.idempotency_records and public.platform_idempotency_records "
        "with the kernel at-most-once contract: a unique key over "
        "(tenant_id, scope, key) and (scope, key) respectively, a nullable "
        "fingerprint column distinct from the key, a JSON result column, "
        "an expires_at index, and the plane posture of ADR-0014: the tenant "
        "ledger carries FORCEd row-level security, the platform ledger carries "
        "no tenant column and no policy. Supplies the storage "
        "dotmac_kernel.idempotency reads and writes; it does not decide what "
        "any scope means."
    ),
)

#: The relay `dotmac_kernel.messaging` claims, leases, retries and dead-letters
#: through — the machinery a module reuses instead of writing a second claim
#: loop.
#:
#: ADR-0030 § 4a rules that `dotmac-durable-timers` REUSES this relay rather
#: than shipping its own leasing. That ruling is unimplementable while the
#: facility has no name: a module cannot declare a dependency on something the
#: kernel has never named, which is the identical defect
#: `idempotency_ledger.v1` closed one release earlier. Same runtime shape too —
#: nothing in a consuming lineage's DDL touches these tables or functions, so an
#: undeclared consumer migrates cleanly and dies on the first claim.
#:
#: Both planes are named in one spec on the same structural grounds as the
#: ledger: `dotmac_kernel.messaging`'s `__init__` publishes `enqueue_event` and
#: `enqueue_platform_event`, `claim_batch` and `claim_platform_batch` from ONE
#: module, and `platform_relay` imports `RelayPolicy`/`FailureOutcome`/
#: `_backoff_seconds` from `relay` — so a consumer cannot take the tenant half
#: without linking code that references the platform table and functions.
#:
#: The privilege posture is part of the effect, not decoration. The claim is
#: cross-tenant by design, so it is reachable only through `SECURITY DEFINER`
#: functions the dispatcher may EXECUTE and nothing else; a provider that
#: supplies the tables and lets the dispatcher read them directly has handed a
#: NOBYPASSRLS role the whole outbox.
OUTBOX_RELAY_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="outbox_relay.v1",
    summary=(
        "public.outbox_events and public.platform_outbox_events with the relay "
        "contract: the lease columns (leased_by, leased_at), the retry columns "
        "(attempts, available_at defaulted to now(), last_error) and the status "
        "column the dead-letter outcome is recorded in, plus the "
        "(status, available_at) claim index and the (status, leased_at) "
        "stale-lease reclaim index on each plane. The claim/settle pair per "
        "plane — claim_outbox_batch(text, integer, integer) / "
        "settle_outbox_event(uuid, text, text, timestamptz, integer, text) and "
        "their claim_platform_outbox_batch / settle_platform_outbox_event peers "
        "— exists, is SECURITY DEFINER owned by app_admin, and carries "
        "SET search_path = pg_catalog, pg_temp (pg_temp last; the empty path no "
        "longer satisfies it, kernel 0037). Plane posture: the tenant table has "
        "FORCEd row-level security under a policy keyed on "
        "app_current_tenant_id(); the platform "
        "table carries no policy at all and is isolated by a revoked app_user "
        "grant. Roles outbox_dispatcher and platform_outbox_dispatcher exist "
        "NOBYPASSRLS and NOSUPERUSER, hold EXECUTE on their own pair, hold no "
        "table or column privilege on either relay table, and EXECUTE is not "
        "held by PUBLIC. Supplies the machinery dotmac_kernel.messaging drains; "
        "it does not decide what any event means or when it is delivered."
    ),
)

#: The append-only platform audit trail used by installable control-plane
#: modules. The tenant audit table is a separate effect: Fulfillment and
#: Template Studio already consume its public writer, and Academy Learning
#: requires it too. The two entrypoints remain independently bindable.
PLATFORM_AUDIT_LOG_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="platform_audit_log.v1",
    summary=(
        "public.platform_audit_events with its id primary key, nullable "
        "actor_admin_id foreign key to public.platform_admins ON DELETE SET "
        "NULL, actor lookup index, action/entity/details/created_at column "
        "contract, and platform-plane posture: no row-level security, no "
        "app_user table or column privilege, and platform_api holding "
        "table-level SELECT and INSERT only. Supplies the append-only online "
        "write path used by dotmac_kernel.audit.write_platform_audit_event; "
        "it does not define any module's audit-action vocabulary."
    ),
)


#: The existing tenant audit trail written by `write_audit_event`. Adopters
#: supply this Kernel-owned shape through an explicit provider binding; an
#: independently owned product audit table is not an equivalent provider.
TENANT_AUDIT_LOG_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="tenant_audit_log.v1",
    summary=(
        "public.audit_events with the existing 18-column tenant audit contract: "
        "non-null UUID id primary key and tenant_id referencing "
        "public.tenants.id ON DELETE CASCADE; nullable actor_type VARCHAR(32), "
        "actor_id VARCHAR(120), actor_label VARCHAR(160), actor_party_id UUID "
        "with no actor foreign key, and source_application VARCHAR(64); "
        "non-null action VARCHAR(120) and entity_type VARCHAR(160), both open "
        "vocabularies; nullable entity_id and request_id VARCHAR(120), "
        "status_code INTEGER, is_success BOOLEAN, ip_address VARCHAR(64), "
        "user_agent VARCHAR(255); non-null details JSONB defaulted to an empty "
        "object; nullable occurred_at and created_at timezone-aware timestamps "
        "with transaction-time defaults. Nonunique, nonpartial indexes on "
        "tenant_id, actor_type, actor_id, actor_label, actor_party_id, "
        "source_application, request_id and occurred_at. Historical unknown "
        "attribution and timestamps remain nullable. ENABLE and FORCE row-level "
        "security with applicable tenant-equality USING and WITH CHECK policies "
        "against public.app_current_tenant_id(), with no permissive bypass. "
        "app_user and platform_api are NOSUPERUSER and NOBYPASSRLS, have schema "
        "USAGE and tenant-function EXECUTE, and effective SELECT/INSERT only: "
        "no UPDATE, DELETE, TRUNCATE, REFERENCES or TRIGGER privilege through "
        "table, column, PUBLIC or inherited grants. Deployment owns complete "
        "role-reachability and SET ROLE closure. Supplies the append-only online "
        "write path used by dotmac_kernel.audit.write_audit_event, independently "
        "of platform_audit_log.v1; it does not define audit-action vocabulary."
    ),
)

#: Tenant-scoped configuration as `dotmac_kernel.settings_resolver` stores it.
#: The effect is the storage only: the setting specs are registered in Python by
#: the assembly and no database check can prove them.
TENANT_SETTINGS_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="tenant_settings.v1",
    summary=(
        "public.domain_settings and public.domain_setting_history with the "
        "kernel's exact columns and defaults; non-enum domain and key; exactly "
        "one of value_text and value_json; scope_kind and tenant_id agreeing; "
        "one unique index over tenant, scope kind, scope id, domain and key; "
        "tenant_id referencing public.tenants.id ON DELETE CASCADE; history "
        "links to the setting and to public.parties.id ON DELETE SET NULL. "
        "ENABLE and FORCE row-level security on both, with the kernel's tenant "
        "policies and the platform_api policy for platform rows. app_user and "
        "platform_api are NOSUPERUSER and NOBYPASSRLS and hold SELECT, INSERT, "
        "UPDATE, DELETE on settings but only SELECT and INSERT on history."
    ),
)

#: Its own effect: `tenant_settings.v1` holds before and after kernel `0048`,
#: and must stay bound where it is.
TENANT_SETTINGS_SECRET_ROWS_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="tenant_settings_secret_rows.v1",
    summary=(
        "tenant_settings.v1, and public.domain_settings holds the restrictive "
        "row policy under which a role without table-level UPDATE sees no row "
        "with is_secret."
    ),
)

#: The narrow identity surface a tenant employment directory may reference.
#: `dotmac-people` does not own a second person record: its employee row points
#: at the kernel Party and requires the person subtype to exist.  This effect is
#: separate from the tenant catalogue because an assembly may supply tenancy
#: without adopting the kernel identity estate (ERP already does exactly that).
PARTY_PERSON_CATALOG_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="party_person_catalog.v1",
    summary=(
        "public.parties with id, tenant_id, party_type, display_name and "
        "is_active, a composite unique identity on (tenant_id, id), and "
        "public.party_persons with its party_id primary key and cascading "
        "foreign key to public.parties.id. party_type admits person, both "
        "tables have forced row-level security tied to the tenant catalogue, "
        "and app_user can SELECT both. Supplies identity references and the "
        "person profile; it does not supply employment state, authentication "
        "or RBAC."
    ),
)

#: The storage `dotmac_kernel.identity_admin` reads and writes. A STATELESS
#: module that calls those governed commands declares it in
#: `ModuleManifest.runtime_requires` (it owns no lineage, so `requires` is
#: refused for it). The frozen `identity_storage` primitives stay frozen with
#: empty caller sets: modules call the governed commands, never the primitives.
IDENTITY_ADMIN_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="identity_admin.v1",
    summary=(
        "public.parties, public.party_persons, public.party_role_grants, "
        "public.roles and public.auth_sessions with the kernel identity "
        "contract: the unique functional index uq_parties_tenant_lower_email "
        "over (tenant_id, lower(email)) and the unique constraint "
        "uq_party_role_grants_member over (tenant_id, party_id, role_id); "
        "ENABLE and FORCE row-level security on each of the five tables; and "
        "app_user (NOSUPERUSER, NOBYPASSRLS) holding exactly the privileges "
        "the commands use — SELECT, INSERT and row-lock (UPDATE) on parties, "
        "SELECT and INSERT on party_persons, SELECT, INSERT, DELETE and "
        "row-lock (UPDATE) on party_role_grants, SELECT and INSERT on roles, "
        "and UPDATE of parties.is_active, roles.name and "
        "auth_sessions.revoked_at (plus SELECT on auth_sessions). Supplies the storage "
        "dotmac_kernel.identity_admin commands write; it does not decide who "
        "may call them or what any role confers."
    ),
)

#: The event-type-scoped claim `dotmac_kernel.messaging.relay.claim_batch_by_type`
#: calls. A separate effect from `outbox_relay.v1` (whose contract it leaves
#: unchanged): a database at kernel 0011 or later satisfies the relay and still
#: lacks this function, and the dispatcher's EXECUTE on it is a later grant.
OUTBOX_TYPED_CLAIM_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="outbox_typed_claim.v1",
    summary=(
        "outbox_relay.v1 holds, and "
        "public.claim_outbox_batch_by_type(text, integer, integer, text[]) "
        "exists, is SECURITY DEFINER with SET search_path = pg_catalog, "
        "pg_temp, is owned by app_admin, and carries EXECUTE for "
        "outbox_dispatcher and for no other role: not PUBLIC, not app_user, "
        "not platform_api. It applies the existing claim's predicate plus "
        "event_type = ANY(array) to both claim arms. Supplies the typed claim a "
        "single-type consumer (the durable-timers job runner) uses so a foreign "
        "event is never leased."
    ),
)

#: The platform peer of ``outbox_typed_claim.v1``.
PLATFORM_OUTBOX_TYPED_CLAIM_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="platform_outbox_typed_claim.v1",
    summary=(
        "public.claim_platform_outbox_batch_by_type(text, integer, integer, "
        "text[]) exists, is SECURITY DEFINER with SET search_path = pg_catalog, "
        "pg_temp, is owned by app_admin, and carries EXECUTE for "
        "platform_outbox_dispatcher and for no other role. Supplies the typed "
        "claim the platform job runner uses so a foreign platform event is "
        "never leased."
    ),
)

#: What a module needs to declare what goes with a removed record.
RECORD_REMOVAL_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="record_removal.v1",
    summary=(
        "public.record_removal_tables and record_removal_guards exist with no "
        "privilege for app_user or platform_api, and public.remove_binned_record(text, text, uuid, uuid, text) is "
        "SECURITY DEFINER with SET search_path = pg_catalog, pg_temp, owned by "
        "app_admin, with EXECUTE for app_user and not for PUBLIC or platform_api."
    ),
)

#: The database guard over values held under an application's main key. A module
#: with a `sealed_value` column attaches it to its own table.
APP_KEY_GUARD_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="app_key_guard.v1",
    summary=(
        "public.app_key_checks with key_id and status, and public.app_key_guard() "
        "returning trigger, not SECURITY DEFINER, with SET search_path = "
        "pg_catalog, pg_temp. The trigger refuses a new value written under an "
        "app key that is not the active one."
    ),
)

#: When this database was put back, and what is known about the numbers it had
#: given out. A module that asks `app_keys.last_restore` declares it.
APP_RESTORES_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="app_restores.v1",
    summary=(
        "public.app_restores with mark, restored_from, restored_until, "
        "confirmed_at, numbers and times; SELECT and nothing else for app_user "
        "and platform_api, no privilege for PUBLIC."
    ),
)

#: The guard a tree of records attaches: no circle, also with two edits at once.
TREE_GUARD_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="tree_guard.v1",
    summary=(
        "public.dotmac_lock_tree() and public.dotmac_refuse_circle() returning "
        "trigger."
    ),
)

#: The trigger function a module puts on its road tables
#: (`command_guard.road_table_statements`).
ROAD_ONLY_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="road_only.v1",
    summary="public.dotmac_road_only() returning trigger.",
)

#: Flag overrides, the storage `dotmac_kernel.flag_models.resolve_flag` reads.
TENANT_FEATURE_FLAGS_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="tenant_feature_flags.v1",
    summary=(
        "public.feature_flag_overrides with the kernel's exact columns; "
        "tenant_id nullable (NULL is the deployment's row) and referencing "
        "public.tenants.id ON DELETE CASCADE; one partial unique index per "
        "flag for the deployment and one per tenant and flag; row-level "
        "security forced, app_user reading its own and the deployment's rows "
        "and writing only its own, platform_api only the deployment's."
    ),
)

#: Which files a record holds, asked through a function so that a module never
#: names the schema of the module that stores them. `dotmac-files` provides it.
#: The function's published name. A consumer takes it from here; a migration may
#: create objects only in its own schema, so it is not in `public`.
RECORD_FILE_IDS_FUNCTION: Final = "mod_files.record_file_ids"

TENANT_RECORD_FILES_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="tenant_record_files.v1",
    summary=(
        "mod_files.record_file_ids(uuid, uuid[]) returns the uuid[] of files "
        "attached to any of those records, or released in this transaction. It "
        "is SECURITY INVOKER with SET search_path = pg_catalog, pg_temp, with "
        "EXECUTE for app_admin and not for PUBLIC, app_user or platform_api."
    ),
)

#: Its own effect: a database can hold either relay and still hand every event to
#: whoever claims everything.
OUTBOX_KEPT_FAMILIES_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="outbox_kept_families.v1",
    summary=(
        "public.claimed_event_prefixes exists, and public.claim_outbox_batch and "
        "public.claim_platform_outbox_batch leave out every event type under a "
        "prefix listed there. A module keeps its own events with it."
    ),
)

#: The kernel's list of places, for a module whose record points at one.
PLACES_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="places.v1",
    summary=(
        "public.places with id and tenant_id, a unique identity on "
        "(tenant_id, id), forced row-level security, and SELECT for app_user. "
        "Supplies what a key from another schema to a place needs."
    ),
)

#: The kernel's list of regions, for a module whose record points at one.
REGIONS_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="regions.v1",
    summary=(
        "public.regions with id and tenant_id, a unique identity on "
        "(tenant_id, id), forced row-level security, and SELECT for app_user. "
        "Supplies what a key from another schema to a region needs."
    ),
)

#: The company's working days and days off, which a lineage may carry its own
#: list of days into.
COMPANY_CALENDAR_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="company_calendar.v1",
    summary=(
        "public.company_calendars and public.company_days_off (one row per "
        "tenant and day) under forced row-level security."
    ),
)

#: The storage `dotmac_kernel.role_rights` answers from and writes. A module that
#: asks who holds a right declares it.
ROLE_RIGHTS_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="role_rights.v1",
    summary=(
        "public.role_rights beside public.roles and public.party_role_grants, "
        "unique per (tenant_id, role_id, code), under ENABLE and FORCE row-level "
        "security, with SELECT, INSERT and DELETE for app_user."
    ),
)

#: Where an ended grant is written. A requirement of its own, met at the
#: revision that makes the table and asked for by no migration: raising
#: `identity_admin.v1` would let a database that already has a module's step
#: depending on it skip the kernel steps in between.
ROLE_GRANT_HISTORY_V1: Final[PrerequisiteSpec] = PrerequisiteSpec(
    name="role_grant_history.v1",
    summary=(
        "public.party_role_grant_history under ENABLE and FORCE row-level "
        "security, with SELECT and INSERT for app_user and nothing that changes "
        "a row. A module that takes a role away declares it."
    ),
)

KERNEL_PREREQUISITES: Final[tuple[PrerequisiteSpec, ...]] = (
    TENANT_SCOPE_CATALOG_V1,
    MODULE_DATABASE_ROLES_V1,
    IDEMPOTENCY_LEDGER_V1,
    OUTBOX_RELAY_V1,
    PLATFORM_AUDIT_LOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SETTINGS_V1,
    TENANT_SETTINGS_SECRET_ROWS_V1,
    PARTY_PERSON_CATALOG_V1,
    IDENTITY_ADMIN_V1,
    OUTBOX_TYPED_CLAIM_V1,
    PLATFORM_OUTBOX_TYPED_CLAIM_V1,
    OUTBOX_KEPT_FAMILIES_V1,
    RECORD_REMOVAL_V1,
    APP_KEY_GUARD_V1,
    APP_RESTORES_V1,
    TENANT_FEATURE_FLAGS_V1,
    TENANT_RECORD_FILES_V1,
    TREE_GUARD_V1,
    ROAD_ONLY_V1,
    PLACES_V1,
    COMPANY_CALENDAR_V1,
    REGIONS_V1,
    ROLE_RIGHTS_V1,
    ROLE_GRANT_HISTORY_V1,
)


_lock = threading.Lock()
_registry: dict[str, PrerequisiteSpec] = {
    spec.name: spec for spec in KERNEL_PREREQUISITES
}


def register_prerequisites(specs: Iterable[PrerequisiteSpec]) -> None:
    """Register product-owned prerequisites (ADR-0008: a registry, not an enum).

    Re-registering an identical spec is a no-op so module import order cannot
    matter; re-registering the same NAME with a different summary is a
    duplicate-authority error.
    """
    with _lock:
        for spec in specs:
            existing = _registry.get(spec.name)
            if existing is not None and existing != spec:
                raise DuplicatePrerequisiteError(
                    f"prerequisite {spec.name!r} is already registered with a "
                    "different contract — a changed contract is a new `.vN`, "
                    "never a redefinition of the accepted one"
                )
            _registry[spec.name] = spec


def prerequisite(name: str) -> PrerequisiteSpec:
    """Resolve a registered spec, or fail closed naming the fix."""
    validate_prerequisite_name(name)
    try:
        return _registry[name]
    except KeyError:
        raise UnknownPrerequisiteError(
            f"prerequisite {name!r} is not registered — register a "
            "PrerequisiteSpec for it before any lineage declares it"
        ) from None


def registered_prerequisites() -> tuple[PrerequisiteSpec, ...]:
    """Every registered spec, name-sorted (deterministic for gates and tests)."""
    with _lock:
        return tuple(sorted(_registry.values(), key=lambda spec: spec.name))


def validate_prerequisites(names: Sequence[str]) -> tuple[str, ...]:
    """Validate a lineage's declared `requires`/`provides` list.

    Duplicates are rejected rather than de-duplicated: a list that names one
    prerequisite twice was written by someone who believed they were different.
    """
    seen: set[str] = set()
    for name in names:
        prerequisite(name)
        if name in seen:
            raise DuplicatePrerequisiteError(
                f"prerequisite {name!r} is declared twice in one list"
            )
        seen.add(name)
    return tuple(names)


# ── Binding ─────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class PrerequisiteBinding:
    """This assembly's answer to "who provides it?".

    `provider_revision` is the revision whose effects satisfy the prerequisite —
    the one the order canary requires in `alembic_version`, and the one the
    resolved physical `depends_on` edge points at. `provider_owner` is the
    lineage owner that revision belongs to, carried so a review diff shows the
    binding crossing a lineage boundary rather than hiding it in a revision id.
    """

    prerequisite: str
    provider_revision: str
    provider_owner: str

    def __post_init__(self) -> None:
        validate_prerequisite_name(self.prerequisite)
        validate_revision_reference(self.provider_revision)
        if not self.provider_owner.strip():
            raise PrerequisiteError(
                f"binding for {self.prerequisite!r} must name the lineage owner "
                "that supplies it"
            )


_bindings: dict[str, PrerequisiteBinding] = {}
#: The effects `is_bound` was asked about since the bindings were installed.
_asked: set[str] = set()


#: Kernel `0001` creates `tenants`/`tenant_domains` and `app_current_tenant_id()`
#: (`_create_tenants_table`, `_create_current_tenant_function`) and the three
#: database roles (`_ensure_roles`). It supplies far more than this — people,
#: credentials, sessions, RBAC, audit — which is exactly why a module requiring
#: a foreign-key target declares the effect rather than the revision.
#:
#: For an application that runs the kernel's lineage. One whose own lineage holds
#: these tables binds its own revisions instead. A line here is never changed
#: once a revision that uses it is in a released set.
KERNEL_LINEAGE_BINDINGS: Final[tuple[PrerequisiteBinding, ...]] = (
    PrerequisiteBinding(
        prerequisite=TENANT_SCOPE_CATALOG_V1.name,
        provider_revision="0001_initial_tenant_schema",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=MODULE_DATABASE_ROLES_V1.name,
        provider_revision="0001_initial_tenant_schema",
        provider_owner="kernel",
    ),
    # Settings storage is whole only at `0021`: `0002` created the table,
    # `0014` the history, and `0021` the scope alignment check and default.
    PrerequisiteBinding(
        prerequisite=TENANT_SETTINGS_V1.name,
        provider_revision="0021_setting_scope_alignment",
        provider_owner="kernel",
    ),
    # Flag overrides exist from `0013`. Bound where settings are: a lineage
    # needing both would otherwise depend on a revision and on its ancestor,
    # which Alembic cannot record.
    PrerequisiteBinding(
        prerequisite=TENANT_FEATURE_FLAGS_V1.name,
        provider_revision="0021_setting_scope_alignment",
        provider_owner="kernel",
    ),
    # Kernel `0003` replaces the former Person table with Party plus the person
    # subtype and applies the inherited RLS/grant contract.  A module names the
    # effect; this assembly alone names the physical provider revision.
    PrerequisiteBinding(
        prerequisite=PARTY_PERSON_CATALOG_V1.name,
        provider_revision="0003_party_identity",
        provider_owner="kernel",
    ),
    # The at-most-once ledger arrives later in the same lineage — kernel `0018`
    # created `idempotency_records`/`platform_idempotency_records` (ADR-0014),
    # replacing the WS3 inbox tables. A binding names the revision that
    # SUPPLIES the effect, not the lineage's root, so this one is `0018`: bind
    # it to `0001` and the order canary would pass against a database stopped
    # at `0017`, where the tables do not exist.
    PrerequisiteBinding(
        prerequisite=IDEMPOTENCY_LEDGER_V1.name,
        provider_revision="0018_idempotency_one_owner",
        provider_owner="kernel",
    ),
    # The relay is assembled across THREE kernel revisions and the binding names
    # the last of them, for the same reason the ledger names `0018` rather than
    # the lineage root: `0008` created `outbox_events`, `0011` added the lease
    # columns, the reclaim index, the `outbox_dispatcher` role and the tenant
    # SECURITY DEFINER pair, and `0012` added the entire platform peer — table,
    # indexes, `platform_outbox_dispatcher` and its own function pair. Only
    # after `0012` is the effect whole. Kernel `0037` then re-pins every
    # definer to `search_path = pg_catalog, pg_temp`, which the verifier now
    # requires (the empty path no longer satisfies it), so the effect is whole
    # only at `0037`. Bound to `0011`, a database stopped
    # there would pass the order canary with no platform plane at all, which is
    # precisely the half `verify_outbox_relay` would then refuse — loudly, but
    # one layer later than it should.
    PrerequisiteBinding(
        prerequisite=OUTBOX_RELAY_V1.name,
        provider_revision="0037_definer_search_path_pg_temp",
        provider_owner="kernel",
    ),
    # Kernel `0009` created `platform_audit_events`, but that historical shape
    # still let the online platform role rewrite and delete rows.  Revision
    # `0026` completes the named append-only effect by reducing that role to
    # SELECT + INSERT and removing column-level mutation paths.  Bind the
    # effect to the revision that makes the complete contract true.
    PrerequisiteBinding(
        prerequisite=PLATFORM_AUDIT_LOG_V1.name,
        provider_revision="0026_platform_audit_log",
        provider_owner="kernel",
    ),
    # Current tenant-audit history width and nullable historical persistence time
    # arrive in 0029. A stamp or the original table alone is insufficient.
    PrerequisiteBinding(
        prerequisite=TENANT_AUDIT_LOG_V1.name,
        provider_revision="0029_audit_history_shape",
        provider_owner="kernel",
    ),
    # The identity storage `dotmac_kernel.identity_admin` writes: parties and
    # person subtype (0003), role grants with `uq_party_role_grants_member`
    # (0022) and the session provenance columns on `auth_sessions` (0025). No
    # later kernel revision changes any of the five tables, so `0025` is the
    # revision after which the whole effect is true.
    PrerequisiteBinding(
        prerequisite=ROLE_GRANT_HISTORY_V1.name,
        provider_revision="0069_grant_history",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=ROLE_RIGHTS_V1.name,
        provider_revision="0067_role_rights",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=IDENTITY_ADMIN_V1.name,
        provider_revision="0025_session_provenance",
        provider_owner="kernel",
    ),
    # The event-type-scoped claim exists at `0035`, but the dispatcher may only
    # EXECUTE it after `0036`'s grant, so the effect is true at `0036`; `0037`
    # re-pins the path the verifier now requires, so it is the binding revision.
    PrerequisiteBinding(
        prerequisite=OUTBOX_TYPED_CLAIM_V1.name,
        provider_revision="0037_definer_search_path_pg_temp",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=PLATFORM_OUTBOX_TYPED_CLAIM_V1.name,
        provider_revision="0045_platform_typed_claim",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=OUTBOX_KEPT_FAMILIES_V1.name,
        provider_revision="0045_platform_typed_claim",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=TENANT_SETTINGS_SECRET_ROWS_V1.name,
        provider_revision="0048_secret_setting_rows",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=RECORD_REMOVAL_V1.name,
        provider_revision="0043_record_removal",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=APP_KEY_GUARD_V1.name,
        provider_revision="0042_app_key_check",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=APP_RESTORES_V1.name,
        provider_revision="0080_app_restores",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=PLACES_V1.name,
        provider_revision="0050_places",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=REGIONS_V1.name,
        provider_revision="0064_regions",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=COMPANY_CALENDAR_V1.name,
        provider_revision="0060_company_calendar",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=ROAD_ONLY_V1.name,
        provider_revision="0052_road_only",
        provider_owner="kernel",
    ),
    PrerequisiteBinding(
        prerequisite=TREE_GUARD_V1.name,
        provider_revision="0050_places",
        provider_owner="kernel",
    ),
)


def install_prerequisite_bindings(
    bindings: Iterable[PrerequisiteBinding],
) -> None:
    """Install this assembly's bindings. Call from Alembic `env.py`, once.

    Same shape as the kernel's other product-supplied seams
    (`install_secret_source`, `install_key_provider`): the kernel ships no
    binding of its own, because only the assembly knows which of its revisions
    supplies an effect. Replaces any previously installed set, so a test can
    install its own without leaking into the next one.
    """
    resolved: dict[str, PrerequisiteBinding] = {}
    for binding in bindings:
        prerequisite(binding.prerequisite)
        if binding.prerequisite in resolved:
            raise DuplicateBindingError(
                f"prerequisite {binding.prerequisite!r} is bound twice — one "
                "assembly has exactly one provider for one effect"
            )
        resolved[binding.prerequisite] = binding
    with _lock:
        _bindings.clear()
        _bindings.update(resolved)
        _asked.clear()


def installed_bindings() -> tuple[PrerequisiteBinding, ...]:
    """Every installed binding, prerequisite-sorted."""
    with _lock:
        return tuple(sorted(_bindings.values(), key=lambda b: b.prerequisite))


def binding_for(name: str) -> PrerequisiteBinding:
    """The binding for one prerequisite, or fail closed.

    The error names the assembly-side fix, because the reader hitting this is
    composing a module into an assembly that has not said how it supplies the
    effect — not editing the module.
    """
    prerequisite(name)
    with _lock:
        found = _bindings.get(name)
    if found is None:
        raise UnboundPrerequisiteError(
            f"this assembly composes a lineage requiring {name!r} but binds no "
            "provider for it — declare a PrerequisiteBinding naming the "
            "revision that supplies the effect, and install it from "
            "`env.py` via install_prerequisite_bindings()"
        )
    return found


def autoload_bindings() -> bool:
    """Install bindings named by ``DOTMAC_MIGRATION_BINDINGS``, if set.

    ``module.path:ATTRIBUTE``. Returns True when bindings were installed.

    This exists because `env.py` is not the only entry point into a revision
    map. `alembic heads`, `alembic history` and `alembic show` build the map
    WITHOUT running `env.py`, so a migration that resolved its edge purely from
    `install_prerequisite_bindings` made those commands crash. An environment
    variable is the one channel available to both paths.
    """
    spec = os.environ.get(BINDINGS_ENV_VAR, "").strip()
    if not spec:
        return False
    module_path, _, attribute = spec.partition(":")
    if not module_path or not attribute:
        raise PrerequisiteError(
            f"{BINDINGS_ENV_VAR}={spec!r} must be 'module.path:ATTRIBUTE' naming "
            "this assembly's PrerequisiteBinding sequence"
        )
    module = import_module(module_path)
    try:
        bindings = getattr(module, attribute)
    except AttributeError:
        raise PrerequisiteError(
            f"{BINDINGS_ENV_VAR} names {attribute!r} in {module_path!r}, which "
            "does not define it"
        ) from None
    install_prerequisite_bindings(bindings)
    return True


def is_bound(name: str) -> bool:
    """Has this assembly bound a provider for ``name``?

    This is observation only. Provider availability never selects a module
    plane; ``ModulePlaneSelection`` owns that independent assembly decision.
    """
    prerequisite(name)
    with _lock:
        installed = bool(_bindings)
    loaded = installed or autoload_bindings()
    with _lock:
        _asked.add(name)
        return loaded and name in _bindings


def refuse_no_bindings(modules: Iterable[object]) -> None:
    """Refuse a migration with no bindings at all where a composed module
    requires something: every step would be ordered by nothing."""
    with _lock:
        if _bindings:
            return
    for module in modules:
        for field_name in ("requires", "tenant_requires", "platform_requires"):
            names = getattr(module, field_name, ())
            if names:
                raise UnboundPrerequisiteError(
                    f"module {module.code!r} requires {names[0]!r} and this "  # type: ignore[attr-defined]
                    "assembly binds nothing: declare its prerequisite bindings"
                )


def refuse_unbound_partners(modules: Iterable[object]) -> None:
    """After the steps are loaded: an effect one asked about with `is_bound`
    must be bound where its module is composed, or the step silently leaves out
    what joins the two."""
    composed = {getattr(module, "code", "") for module in modules}
    with _lock:
        missing = sorted(_asked - set(_bindings))
    for name in missing:
        owner = prerequisite(name).owner
        if not owner:
            raise PrerequisiteError(
                f"a step asks whether {name!r} is bound and its specification "
                "names no owner module"
            )
        if owner in composed:
            raise UnboundPrerequisiteError(
                f"module {owner!r} is composed and {name!r}, which it supplies "
                "and a composed step joins to, is not bound"
            )


def all_bound(names: Iterable[str]) -> bool:
    """True when every name is bound. Empty means True."""
    return all(is_bound(name) for name in names)


def resolve_depends_on(
    names: Sequence[str],
    *,
    module: str | None = None,
    tenant: Sequence[str] = (),
    platform: Sequence[str] = (),
) -> tuple[str, ...]:
    """Turn a lineage's logical `requires` into real Alembic `depends_on`.

    Called at module scope by a requiring migration:

    ```python
    depends_on = resolve_depends_on(
        ("tenant_scope_catalog.v1", "module_database_roles.v1")
    )
    ```

    This is the whole point of the indirection: the physical ordering edge still
    exists and Alembic orders exactly as it always did, but the edge is authored
    by the assembly that knows the answer rather than by the module that cannot.

    ## Why an unbound assembly does not raise here

    Raising at import looked right and broke `alembic heads`, `alembic history`
    and `alembic show`, none of which run `env.py` — so none of them had any
    bindings, and merely INSPECTING the graph crashed. A revision map built for
    inspection must not explode.

    So: nothing installed at all means nobody has answered yet, which is the
    graph-inspection case, and the edge resolves empty. Something installed but
    not THIS prerequisite is a real assembly misconfiguration and still raises.

    Ordering correctness does not rest on this function refusing. It rests on
    `env.py` installing bindings before every `alembic upgrade`, on the composed
    gate rejecting an unbound requirement at build time, and on
    `require_prerequisites` proving the effects against the database before any
    DDL. Set `DOTMAC_MIGRATION_BINDINGS` to keep the inspected graph faithful too.

    ``tenant`` and ``platform`` are not optional requirements. They are strict
    requirements of an explicitly selected module plane. The assembly selects
    through ``ModulePlaneSelection``; every requirement of that selection must
    then have a binding. This keeps provider availability from becoming an
    implicit installation flag.
    """
    validate_prerequisites(names)
    validate_prerequisites(tenant)
    validate_prerequisites(platform)
    groups = (set(names), set(tenant), set(platform))
    overlap = {
        name
        for name in set().union(*groups)
        if sum(name in group for group in groups) > 1
    }
    if overlap:
        raise DuplicatePrerequisiteError(
            f"{sorted(overlap)} declared in more than one prerequisite list — "
            "an effect is common, tenant-only, or platform-only"
        )
    if (tenant or platform) and not module:
        raise PrerequisiteError(
            "plane-specific prerequisites require the module code whose "
            "ModulePlaneSelection controls them"
        )
    with _lock:
        installed = bool(_bindings)
    if not installed and not autoload_bindings():
        return ()
    selected_names = list(names)
    # a module with one fixed set of planes is given no selection
    if module is not None and (tenant or platform):
        planes = selected_module_planes(module)
        if ModulePlane.TENANT in planes:
            selected_names.extend(tenant)
        if ModulePlane.PLATFORM in planes:
            selected_names.extend(platform)
    return tuple(binding_for(name).provider_revision for name in selected_names)


def binding_map() -> Mapping[str, str]:
    """`{prerequisite: provider_revision}` — for gates and diagnostics."""
    return {b.prerequisite: b.provider_revision for b in installed_bindings()}


__all__ = [
    "BINDINGS_ENV_VAR",
    "KERNEL_LINEAGE_BINDINGS",
    "KERNEL_PREREQUISITES",
    "all_bound",
    "autoload_bindings",
    "IDEMPOTENCY_LEDGER_V1",
    "IDENTITY_ADMIN_V1",
    "MODULE_DATABASE_ROLES_V1",
    "OUTBOX_RELAY_V1",
    "OUTBOX_KEPT_FAMILIES_V1",
    "APP_KEY_GUARD_V1",
    "APP_RESTORES_V1",
    "OUTBOX_TYPED_CLAIM_V1",
    "PLATFORM_OUTBOX_TYPED_CLAIM_V1",
    "RECORD_FILE_IDS_FUNCTION",
    "RECORD_REMOVAL_V1",
    "PARTY_PERSON_CATALOG_V1",
    "COMPANY_CALENDAR_V1",
    "PLACES_V1",
    "PLATFORM_AUDIT_LOG_V1",
    "REGIONS_V1",
    "ROLE_GRANT_HISTORY_V1",
    "ROLE_RIGHTS_V1",
    "TENANT_AUDIT_LOG_V1",
    "TENANT_FEATURE_FLAGS_V1",
    "TENANT_RECORD_FILES_V1",
    "TENANT_SCOPE_CATALOG_V1",
    "TENANT_SETTINGS_V1",
    "ROAD_ONLY_V1",
    "TREE_GUARD_V1",
    "TENANT_SETTINGS_SECRET_ROWS_V1",
    "DuplicateBindingError",
    "DuplicatePrerequisiteError",
    "InvalidPrerequisiteNameError",
    "InvalidRevisionReferenceError",
    "PrerequisiteBinding",
    "PrerequisiteError",
    "PrerequisiteSpec",
    "UnboundPrerequisiteError",
    "UnknownPrerequisiteError",
    "binding_for",
    "binding_map",
    "install_prerequisite_bindings",
    "installed_bindings",
    "is_bound",
    "prerequisite",
    "refuse_no_bindings",
    "refuse_unbound_partners",
    "register_prerequisites",
    "registered_prerequisites",
    "resolve_depends_on",
    "validate_prerequisite_name",
    "validate_prerequisites",
    "validate_revision_reference",
]
