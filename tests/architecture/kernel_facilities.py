"""What every kernel public entrypoint is, and what calling it obliges.

`test_facility_prerequisites.py` is the gate; this module is the vocabulary it
reads. Kept separate because the classification is DATA a reviewer argues with,
and a reviewer should not have to read assertions to find it.

## The problem being solved

`dotmac_kernel.idempotency.execute_once` writes `public.idempotency_records` at
REQUEST time. Nothing in a calling module's DDL touches that table, so the
dependency is invisible to every migration gate: the module installs, migrates
cleanly against an adopter running its own lineage, and dies on `UndefinedTable`
at the first guarded call — in production, not at deploy.

Three modules shipped in exactly that state before anything checked
(`dotmac-numbering`, `dotmac-integration`, `dotmac-entitlement-allocation` for
the ledger; `dotmac-approvals` for the relay). The first three were found by
grepping the ledger facility. The fourth was found only because somebody
enumerated the kernel instead of the modules, which is what this file exists to
do permanently.

## Why classification is DERIVED, not listed

`PERSISTENCE_BACKED` is not a hand-written list of interesting functions. The
detector reads the kernel's own source and calls an entrypoint
persistence-backed when it takes a `Session`/`Connection` — the parameter a
caller must supply for the function to reach storage at all. A hand-written list
answers "which facilities did somebody think of?"; the derivation answers "which
facilities are there?", and only the second one fails when the kernel grows.

Every derived entrypoint must then appear in exactly ONE of `MAPPED` or
`FROZEN`. An entrypoint in neither fails the completeness gate by name — that is
the difference between a guard and an allowlist.

Pure helpers are never in either, and are never asked for a prerequisite: a
false requirement on `fingerprint_of` would teach authors that the guard is
noise, which is how a guard stops being read.

## The two obligations, and why both are checked

A module that calls a MAPPED facility must

1. declare the prerequisite on its `ModuleManifest` (`requires` for a stateful
   module; `runtime_requires` for a STATELESS one, which owns no lineage), so
   composition can refuse an assembly that cannot supply the effect; AND
2. verify it in a migration's requires tuple, so DEPLOY refuses a database that
   does not have it.

Neither implies the other. A manifest declaration with no verifying migration
is a promise nothing checks against a real catalogue; a verifying migration with
no manifest declaration leaves the composed gate blind. Both halves are asserted
separately, and their failure messages say which half is missing.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Final

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
KERNEL_SRC: Final = REPO_ROOT / "packages/dotmac-kernel/src/dotmac_kernel"
PACKAGES: Final = REPO_ROOT / "packages"

#: Modules whose public callables are NOT module-callable facilities, with the
#: premise that makes each exclusion enforceable rather than convenient
#: (ADR-0018). An exclusion here is a claim a reviewer can check, not a
#: shortening of the list.
NOT_MODULE_FACILITIES: Final[dict[str, str]] = {
    "db": (
        "SUPPLIES the Session rather than consuming one. A module receives a "
        "session from its caller and never builds one; `dotmac_kernel.db` is "
        "the assembly's transaction authority (hard rule 8), and a module "
        "importing it would be creating a second session factory, which a "
        "different gate already refuses."
    ),
    "session_runtime": (
        "SUPPLIES the Session rather than consuming one — the class that "
        "`dotmac_kernel.db` is one instance of. Same premise as `db` above, "
        "and the same gate refuses a module that constructs its own: a module "
        "receives a session from its caller, so instantiating a runtime would "
        "make it the second session factory in its own process."
    ),
    "testing/harness": (
        "Test kit. It builds engines for suites, is never imported by shipped "
        "module code, and an import-linter contract keeps it that way."
    ),
    "testing/fakes": "Test kit; no storage of its own.",
    "testing/provisioning": "Test kit; contract checker, no storage.",
    "testing/licensing": "Test kit; signing fixtures, no storage.",
    "app_factory": (
        "Builds the FastAPI application. An assembly concern: a module that "
        "called it would be assembling a second app inside the first."
    ),
}


@dataclass(frozen=True, slots=True)
class Facility:
    """One kernel entrypoint a module can call, and what it obliges."""

    #: `module.path:symbol`, e.g. `idempotency:execute_once`.
    key: str
    #: The prerequisite a caller must declare, or None when none exists yet.
    prerequisite: str | None
    #: Why, in the reviewer's terms.
    note: str


#: Facilities whose storage HAS a named prerequisite. Calling one obliges the
#: caller to declare it (manifest) and verify it (migration).
#:
#: Aliases are listed as their own entries rather than resolved to a canonical
#: name, because a caller writes the alias and the failure message must name
#: what the caller wrote. `messaging.inbox.process_once` is an adapter over
#: `idempotency.execute_once` (ADR-0014, hard rule 21) and carries the same
#: obligation for the same reason.
MAPPED: Final[tuple[Facility, ...]] = (
    Facility(
        "role_rights:codes_of_roles",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:role_slugs",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:held_codes",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:holds",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:roles_with",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:sensitive_roles",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:super_administrators",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:is_super_administrator",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:has_super_role",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:require_may_act_on_super",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:administrators",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:lock_access",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:keeping_an_administrator",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:require_may_change_role",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:give_right",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:take_right",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:give_staff",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "role_rights:super_role",
        "role_rights.v1",
        "reads or writes which role has which right",
    ),
    Facility(
        "dataset_export:export_dataset",
        "tenant_settings.v1",
        "SETTINGS — the export limit and how values are shown. It also writes the "
        "export's audit line in public.audit_events, so a caller needs "
        "tenant_audit_log.v1 too; one entry names one prerequisite.",
    ),
    Facility(
        "dataset_export:check_dataset_export",
        "tenant_settings.v1",
        "SETTINGS — export_dataset's checks without reading: the export limit, "
        "and a refusal's audit line.",
    ),
    Facility(
        "settings_resolver:resolve_strict",
        "tenant_settings.v1",
        "SETTINGS — the refusing form of `resolve_value`: the same tables.",
    ),
    Facility(
        "settings_resolver:resolve",
        "tenant_settings.v1",
        "SETTINGS — the typed form of `resolve_value`: the same tables.",
    ),
    Facility(
        "settings_resolver:write_owned",
        "tenant_settings.v1",
        "SETTINGS — the owning command's write: the same tables and history.",
    ),
    Facility(
        "flag_models:resolve_flag",
        "tenant_feature_flags.v1",
        "reads public.feature_flag_overrides; the flag specs are registered in "
        "Python by the assembly.",
    ),
    Facility(
        "settings_resolver:resolve_value",
        "tenant_settings.v1",
        "SETTINGS — a prerequisite (Michael, 2026-12-22: Sub and ERP host the "
        "kernel's own settings tables). This replaces the 2026-08-16 ruling. "
        "The prerequisite proves the STORAGE only. The setting specs are "
        "registered in Python by the assembly, so each application must also "
        "prove at start that every spec its modules read is registered. "
        "ADR-0023's refusal of a nullable tenant_id still holds for MODULE "
        "tables; `domain_settings` is the kernel's own.",
    ),
    Facility(
        "dataset_export:preview_layout",
        "tenant_settings.v1",
        "reads the tenant's time zone and date format",
    ),
    Facility(
        "display:get_request_display",
        "tenant_settings.v1",
        "reads or writes the kernel settings tables",
    ),
    Facility(
        "display:settings_display",
        "tenant_settings.v1",
        "reads the display settings from the kernel settings tables",
    ),
    Facility(
        "web_deps:page_date",
        "tenant_settings.v1",
        "reads the display time zone from the kernel settings tables",
    ),
    Facility(
        "settings_resolver:resolve_many",
        "tenant_settings.v1",
        "reads or writes the kernel settings tables",
    ),
    Facility(
        "settings_resolver:seed_settings_from_env",
        "tenant_settings.v1",
        "reads or writes the kernel settings tables",
    ),
    Facility(
        "settings_resolver:missing_required_settings",
        "tenant_settings.v1",
        "reads or writes the kernel settings tables",
    ),
    Facility(
        "settings_resolver:validate_required_settings",
        "tenant_settings.v1",
        "reads or writes the kernel settings tables",
    ),
    Facility(
        "tenancy:resolve_single_tenant",
        "tenant_scope_catalog.v1",
        "reads public.tenants; meant for the assembly's process start",
    ),
    Facility(
        "idempotency:execute_once",
        "idempotency_ledger.v1",
        "writes public.idempotency_records",
    ),
    Facility(
        "list_bulk:run_bulk",
        "idempotency_ledger.v1",
        "spends a bulk confirmation token once through the idempotency ledger",
    ),
    Facility(
        "list_action:run_action",
        "idempotency_ledger.v1",
        "records each action's key through the idempotency ledger",
    ),
    Facility(
        "list_action:run_target",
        "idempotency_ledger.v1",
        "the run of one action behind run_action: the same key ledger",
    ),
    Facility(
        "commands:run_command",
        "idempotency_ledger.v1",
        "does a command once through the idempotency ledger. It also writes the "
        "audit line in public.audit_events, so a caller needs "
        "tenant_audit_log.v1 too; one entry names one prerequisite.",
    ),
    Facility(
        "idempotency:execute_once_platform",
        "idempotency_ledger.v1",
        "writes public.platform_idempotency_records",
    ),
    Facility(
        "idempotency:purge_expired",
        "idempotency_ledger.v1",
        "deletes from the ledger; retention is still the ledger",
    ),
    Facility(
        "source_import:import_record",
        "idempotency_ledger.v1",
        "adapter over execute_once: writes public.idempotency_records under "
        "scope import:<source>:<type> (ADR-0079)",
    ),
    Facility(
        "messaging/inbox:process_once",
        "idempotency_ledger.v1",
        "adapter over execute_once — the ledger has one owner (hard rule 21)",
    ),
    Facility(
        "messaging/platform:process_once_platform",
        "idempotency_ledger.v1",
        "adapter over execute_once_platform",
    ),
    Facility(
        "messaging/outbox:enqueue_event",
        "outbox_relay.v1",
        "writes public.outbox_events",
    ),
    Facility(
        "messaging/outbox:enqueue_platform_event",
        "outbox_relay.v1",
        "writes public.platform_outbox_events",
    ),
    Facility(
        "messaging/relay:claim_batch",
        "outbox_relay.v1",
        "calls claim_outbox_batch",
    ),
    Facility(
        "messaging/relay:record_success",
        "outbox_relay.v1",
        "calls settle_outbox_event",
    ),
    Facility(
        "messaging/relay:record_failure",
        "outbox_relay.v1",
        "calls settle_outbox_event",
    ),
    Facility(
        "messaging/relay:record_deferral",
        "outbox_relay.v1",
        "calls settle_outbox_event",
    ),
    Facility(
        "messaging/relay:record_dead_letter",
        "outbox_relay.v1",
        "calls settle_outbox_event",
    ),
    Facility(
        "messaging/platform_relay:claim_platform_batch",
        "outbox_relay.v1",
        "calls claim_platform_outbox_batch",
    ),
    Facility(
        "messaging/platform_relay:claim_platform_batch_by_type",
        "platform_outbox_typed_claim.v1",
        "calls claim_platform_outbox_batch_by_type; event_types is required",
    ),
    Facility(
        "messaging/platform_relay:record_success",
        "outbox_relay.v1",
        "platform peer of relay.record_success",
    ),
    Facility(
        "messaging/platform_relay:record_failure",
        "outbox_relay.v1",
        "platform peer of relay.record_failure",
    ),
    Facility(
        "audit:write_audit_event",
        "tenant_audit_log.v1",
        "writes the append-only public.audit_events tenant trail",
    ),
    Facility(
        "identity_admin:create_person",
        "identity_admin.v1",
        "governed command: flushes the Party and person subtype rows; a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:ensure_grant",
        "identity_admin.v1",
        "governed command: inserts a PartyRoleGrant under the party lock; "
        "a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:find_party_normalized_email",
        "identity_admin.v1",
        "governed command: reads Party by normalised email; a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:lock_grants",
        "identity_admin.v1",
        "governed command: locks PartyRoleGrant rows under party locks; "
        "a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:lock_parties",
        "identity_admin.v1",
        "governed command: locks Party rows in UUID order; a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:remove_grants",
        "identity_admin.v1",
        "governed command: deletes an exact PartyRoleGrant cohort; "
        "a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:revoke_party_sessions",
        "identity_admin.v1",
        "governed command: updates the AuthSession cohort's revoked_at; a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:set_party_active",
        "identity_admin.v1",
        "governed command: updates Party.is_active under the party lock; "
        "a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:create_tenant_role",
        "identity_admin.v1",
        "governed command: inserts a tenant Role; a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "identity_admin:rename_tenant_role",
        "identity_admin.v1",
        "governed command: updates a tenant Role name; a stateless "
        "caller declares it in `runtime_requires`",
    ),
    Facility(
        "messaging/relay:claim_batch_by_type",
        "outbox_typed_claim.v1",
        "calls claim_outbox_batch_by_type; a separate effect from "
        "outbox_relay.v1 (the function and its dispatcher grant arrive later)",
    ),
    Facility(
        "messaging/worker:run_once_by_type",
        "outbox_typed_claim.v1",
        "claims through claim_batch_by_type; event_types is required",
    ),
    Facility(
        "messaging/platform_worker:run_once_by_type",
        "platform_outbox_typed_claim.v1",
        "claims through claim_platform_batch_by_type; event_types is required",
    ),
    Facility(
        "messaging/worker:run_forever_by_type",
        "outbox_typed_claim.v1",
        "claims through claim_batch_by_type; event_types is required",
    ),
    Facility(
        "audit:write_platform_audit_event",
        "platform_audit_log.v1",
        "writes the append-only public.platform_audit_events trail",
    ),
    Facility(
        "app_keys:start_check",
        "app_key_guard.v1",
        "APP KEY: reads public.app_key_checks and this process's key files; "
        "writes nothing to the database",
    ),
    Facility(
        "app_keys:outside_paused",
        "app_key_guard.v1",
        "APP KEY: reads public.app_key_checks (and the database mark below); "
        "writes nothing",
    ),
    Facility(
        "app_keys:last_restore",
        "app_restores.v1",
        "APP KEY: reads public.app_restores; writes nothing",
    ),
    Facility(
        "app_keys:restores",
        "app_restores.v1",
        "APP KEY: reads public.app_restores; writes nothing",
    ),
    Facility(
        "app_keys:restore_numbers",
        "app_restores.v1",
        "APP KEY: reads public.app_restores; writes nothing",
    ),
    Facility(
        "app_keys:platform_restore_numbers",
        "app_restores.v1",
        "APP KEY: reads public.app_restores; writes nothing",
    ),
    Facility(
        "app_keys:pause_of",
        "app_key_guard.v1",
        "APP KEY: reads public.app_key_checks; writes nothing",
    ),
    Facility(
        "app_keys:database_mark",
        "app_key_guard.v1",
        "APP KEY: reads the cluster and database numbers (pg_control_system, "
        "pg_database) and the number of public.app_key_checks; writes nothing",
    ),
    Facility(
        "settings_resolver:stored_at",
        "tenant_settings.v1",
        "SETTINGS — reads the kernel settings tables; writes nothing",
    ),
    Facility(
        "audit:insert_platform_audit_event",
        "platform_audit_log.v1",
        "the offline form of write_platform_audit_event: appends to "
        "public.platform_audit_events",
    ),
    Facility(
        "audit_record:set_audit_actor",
        "tenant_audit_log.v1",
        "names who is changing records; itself writes only session.info, which "
        "the flush then writes into public.audit_events",
    ),
    Facility(
        "audit_record:set_audit_person",
        "tenant_audit_log.v1",
        "set_audit_actor for a signed-in person",
    ),
)

#: Facilities that touch storage and have NO prerequisite to declare yet.
#:
#: This is not an exemption list. Each entry freezes the EXACT set of module
#: files that call it today, and `test_frozen_facilities_gain_no_new_callers`
#: fails in both directions: a new caller fails because the debt would grow
#: unnoticed, and a departed caller fails because the frozen set has to be
#: lowered deliberately rather than drift (ADR-0018's two-directional ratchet).
#:
#: An empty set means "no module calls this today", which is a claim worth
#: holding: it is how the next caller becomes a visible diff.
FROZEN: Final[dict[str, tuple[str, frozenset[str]]]] = {
    "identity_provisioning:bootstrap_tenant": (
        "Offline bootstrap writes canonical tenant/person/RBAC/credential/audit rows "
        "under an issued platform root and installed policy. No declared "
        "prerequisite supplies that combined authority/storage contract; the local "
        "catalog revalidator is not a module prerequisite. No installable module "
        "calls this entrypoint today; freeze the empty set until a real prerequisite "
        "binds any proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:find_party_exact_email": (
        "Reads Party email by exact equality. party_person_catalog.v1 supplies "
        "identity references and SELECT, but does not declare the email lookup "
        "contract. No installable module calls this entrypoint today; freeze the "
        "empty set until a real prerequisite binds any proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:find_party_normalized_email": (
        "Reads Party email with caller-supplied normalization. "
        "party_person_catalog.v1 does not declare the email lookup contract or "
        "normalization semantics. No installable module calls this entrypoint today; "
        "freeze the empty set until a real prerequisite binds any proposed module "
        "adoption.",
        frozenset(),
    ),
    "identity_storage:lock_parties": (
        "Locks tenant-qualified Party rows in UUID order. party_person_catalog.v1 "
        "declares SELECT references, not the row-lock privileges and caller-owned "
        "locking contract. No installable module calls this entrypoint today; freeze "
        "the empty set until a real prerequisite binds any proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:lock_person": (
        "Locks the tenant-qualified PartyPerson subtype. party_person_catalog.v1 "
        "declares SELECT references, not the row-lock privileges and caller-owned "
        "locking contract. No installable module calls this entrypoint today; freeze "
        "the empty set until a real prerequisite binds any proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:lock_roles": (
        "Locks the tenant role catalog. No declared prerequisite supplies canonical "
        "roles or their locking contract. No installable module calls this "
        "entrypoint today; freeze the empty set until a real prerequisite binds any "
        "proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:lock_grants": (
        "Locks tenant PartyRoleGrant rows under caller-held Party locks. No declared "
        "prerequisite supplies canonical grants or that locking contract. No "
        "installable module calls this entrypoint today; freeze the empty set until "
        "a real prerequisite binds any proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:credential_member_ids": (
        "Locks complete tenant account credential membership and returns IDs only. "
        "No declared prerequisite supplies user_credentials or membership-lock "
        "participation; observations confer no issuance authority. No installable "
        "module calls this entrypoint today; freeze the empty set until a real "
        "prerequisite binds any proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:create_person": (
        "Flushes canonical Party and PartyPerson rows. party_person_catalog.v1 "
        "supplies SELECT references, not insertion privileges or caller-owned "
        "authorization and rollback. No installable module calls this entrypoint "
        "today; freeze the empty set until a real prerequisite binds any proposed "
        "module adoption.",
        frozenset(),
    ),
    "identity_storage:provision_missing_roles": (
        "Extends the freshly locked canonical role catalog with caller-decided "
        "names. No declared prerequisite supplies Role writes and the required "
        "catalog-lock contract. No installable module calls this entrypoint today; "
        "freeze the empty set until a real prerequisite binds any proposed module "
        "adoption.",
        frozenset(),
    ),
    "identity_storage:ensure_grant": (
        "Reads and inserts a canonical PartyRoleGrant under a caller-held Party "
        "lock. No declared prerequisite supplies grant writes or role admission "
        "authority. No installable module calls this entrypoint today; freeze the "
        "empty set until a real prerequisite binds any proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:remove_grants": (
        "Deletes an exact detached tenant/Party GrantFact cohort in the caller's "
        "active conflict SAVEPOINT, with clean ORM state and caller-held locks. "
        "No declared prerequisite supplies canonical grant DELETE privileges or "
        "the caller authority/locking contract. No installable module calls it "
        "in this source inventory; freeze that exact empty caller set.",
        frozenset(),
    ),
    "identity_storage:revoke_party_sessions": (
        "Updates only the explicit tenant/Party AuthSession cohort in the caller's "
        "active conflict SAVEPOINT. None/all and tuple/exact are selectors, not "
        "authority. No declared prerequisite supplies session UPDATE privileges "
        "or the caller authority/locking contract. Reference app auth logout is "
        "an assembly caller, not an installable module; the module caller set "
        "is empty in this source inventory and remains frozen exactly.",
        frozenset(),
    ),
    "identity_storage:end_grants": (
        "Removes named grants and writes their history in the caller's save. No "
        "rights check and no lock: identity_admin and role_rights have both. No "
        "installable module calls this entrypoint.",
        frozenset(),
    ),
    "identity_storage:delete_person": (
        "Deletes exactly the tenant-bound person Party, relying on incoming owner FK "
        "policy. party_person_catalog.v1 supplies SELECT references, not deletion "
        "privileges, proof or retention/rollback authority. No installable module "
        "calls this entrypoint today; freeze the empty set until a real prerequisite "
        "binds any proposed module adoption.",
        frozenset(),
    ),
    "identity_storage:create_tenant": (
        "Flushes a canonical Tenant from caller-decided values. "
        "tenant_scope_catalog.v1 supplies a reference catalog shape, not offline "
        "bootstrap insertion privileges or authority. No installable module calls "
        "this entrypoint today; freeze the empty set until a real prerequisite binds "
        "any proposed module adoption.",
        frozenset(),
    ),
    "display:load_display": (
        "SETTINGS — tenant_settings.v1 exists; this caller does not declare it "
        "yet. Hold the named files until its next release does.",
        frozenset(
            {
                # Declares tenant_settings.v1 (ap_0005).
                "dotmac-approvals/src/dotmac_approvals/organisation_time.py",
                # Declares tenant_settings.v1 (rp_0004).
                "dotmac-reporting/src/dotmac_reporting/datasets.py",
                "dotmac-durable-timers/src/dotmac_durable_timers/jobs.py",
            }
        ),
    ),
    "settings_resolver:upsert_by_key": (
        "SETTINGS — tenant_settings.v1 exists; this caller does not declare it "
        "yet. Hold the named files until its next release does.",
        frozenset(
            {
                "dotmac-accounting/src/dotmac_accounting/posting_config.py",
            }
        ),
    ),
    "settings_resolver:clear_by_key": (
        "SETTINGS — tenant_settings.v1 exists; this caller does not declare it "
        "yet. Hold the named files until its next release does.",
        frozenset(
            {
                "dotmac-settings-admin/src/dotmac_settings_admin/service.py",
            }
        ),
    ),
    "deps:require_user_auth": (
        "IDENTITY — inventory authorized, not yet run (Michael, 2026-08-16). "
        "Reads `auth_sessions`, `parties` and `party_role_grants`; whether that "
        "is one prerequisite, three, or the wrong instrument entirely is what "
        "the inventory decides.",
        frozenset(),
    ),
    "web_deps:require_web_auth": (
        "IDENTITY — the portal seam over `require_user_auth`; frozen with it "
        "and decided by the same inventory.",
        frozenset(),
    ),
    "web_deps:require_web_party": (
        "IDENTITY — the pure authenticated-party seam the facet runtime "
        "introduced (ADR-0006, 2026-08-25 amendment). It is what "
        "`require_web_auth` became once the hardcoded `admin` role moved out "
        "of authentication and into a facet's declared admission permission, "
        "so it inherits that entry's freeze and is decided by the same "
        "identity inventory rather than a new one.",
        frozenset(),
    ),
}

#: Facilities that touch storage, have no prerequisite, and are OUT of scope
#: for the module-facility question — because no installable module may call
#: them at all. Kept explicit so the completeness gate can account for every
#: derived entrypoint rather than quietly skipping a subsystem.
#:
#: Each is enforced elsewhere, and the enforcing gate is named: an entry whose
#: premise nothing checks would be a prose exemption.
OUT_OF_SCOPE: Final[dict[str, str]] = {
    "dataset_export:snapshot_refusal": (
        "reads only the transaction's isolation level and tenant setting; no "
        "kernel-owned storage"
    ),
    # The three below take the adopting module's own declared data and the
    # caller's session. Neither module imports a kernel model: what they read
    # are the tables the module's declaration names.
    "dataset_query:read_list": (
        "reads the adopting module's own declared data; no kernel-owned storage"
    ),
    "dataset_query:all_records": (
        "counts chosen records of the adopting module's own declared data; no "
        "kernel-owned storage"
    ),
    "list_of:dataset_for": (
        "looks the installed data declaration up; reads and writes no storage"
    ),
    "runner_rights": (
        "reads PostgreSQL's catalogue and writes rights on the objects the "
        "app's list names; no kernel-owned storage"
    ),
    "channels:outward": (
        "asks the integrator's installed reader what reaches real people; the "
        "kernel reads and writes no storage"
    ),
    "deps:authenticate_request": "identity seam; the auth tier owns it",
    "deps:authorize_party": "identity seam; the auth tier owns it",
    "platform_auth:require_platform_admin": "platform identity seam",
    # Same seam, cookie side. It moved from `platform_web` to `platform_auth`
    # when the platform surface became a declared facet, which is why it reads
    # as a new entrypoint; no installable module may call it either.
    "platform_auth:require_platform_web_auth": "platform identity seam",
    "external_identity": "kernel-owned identity binding; no module calls it",
    # Same shape as the two identity seams above: the table is the KERNEL's
    # own (migration 0027), and a module never sees the credential row — it
    # receives a MachinePrincipal from a route dependency. There is no
    # cross-module prerequisite to declare because there is no cross-module
    # storage dependency.
    "machine_auth": (
        "kernel-owned machine identity seam; modules receive a "
        "MachinePrincipal, never the credential row"
    ),
    # The WRITE half of the same kernel-owned table, split out of `machine_auth`
    # so that module can keep its one-SELECT contract. Out of scope for the same
    # reason and by the same premise: `machine_credentials` is the kernel's own
    # (migrations 0027/0028), no module may issue, rotate or revoke another
    # application's credential, and no module sees the row at all. The premise
    # is enforceable — a module calling any of these would have to import
    # `dotmac_kernel.machine_rotation`, which is not in the assembly-facing
    # SUPPORTED_MODULES set that `test_kernel_public_surface.py` polices.
    "machine_rotation": (
        "kernel-owned machine identity seam, write side; credential issuance "
        "and rotation are operator/assembly operations, never a module's"
    ),
    # Reads the CALLER's own declared model through a ResourceDeclaration and
    # touches no kernel-owned table, so there is no kernel storage to name a
    # prerequisite for. The premise is enforceable: the helpers take the model
    # from the declaration and import no kernel model (ADR-0079).
    "resource_api": (
        "reads the adopting module's own declared model; no kernel-owned "
        "storage, so no cross-module prerequisite"
    ),
    "entitlements": "kernel-owned grants; modules read decisions, not tables",
    "consent": "kernel-owned suppression; delivery reads decisions",
    "delivery": "kernel-owned receipts",
    "delivery_dispatch": (
        "kernel-owned dispatch identity, same tenant-RLS storage owner as "
        "delivery receipts"
    ),
    "delivery_relay": (
        "kernel-owned dispatch relay transport, same tenant-RLS storage owner "
        "as dispatch identity"
    ),
    "delivery_requeue": (
        "kernel-owned dispatch requeue, same tenant-RLS storage owner as "
        "dispatch identity"
    ),
    "delivery_providers": "provider transport, not storage of a module's own",
    "branding": "assembly presentation seam",
    "channel_policy": "kernel-owned policy read",
    "settings_crypto": "tenant_settings.v1 storage; no module caller",
    "settings_shadow": "tenant_settings.v1 storage; no module caller",
    # Words, value lists and column choices are kernel-domain setting rows.
    "wording": "settings storage; tenant_settings.v1, see MAPPED",
    # The export limit and the bulk cap are kernel-domain settings; the reader
    # they call is the module's own. `run_bulk` is MAPPED above: it writes the
    # ledger.
    "list_export": "settings read; tenant_settings.v1, see MAPPED",
    "tabular": "pure CSV and Excel writer; reads and stores nothing",
    "map_settings": "settings reads; tenant_settings.v1, see MAPPED",
    "list_bulk:bulk_cap": "settings read; tenant_settings.v1, see MAPPED",
    "list_bulk:preview_bulk": "settings read; tenant_settings.v1, see MAPPED",
    "lists:filter_options": (
        "runs the module's own options function; no kernel-owned storage"
    ),
    "lists:read_filters": "checks a filter value against the offered options; no write",
    # The three below and `run_one` run the module's own callables with the
    # caller's context; none touches a kernel table. `run_action`, which writes
    # the ledger, is MAPPED above.
    "lists:action_field_options": (
        "runs the module's own options function; no kernel-owned storage"
    ),
    "lists:action_initial": (
        "runs the module's own initial-values function; no kernel-owned storage"
    ),
    "lists:clean_action_values": (
        "checks typed values through the module's own lookups; no write"
    ),
    "lists:asked_fields": "settings read; tenant_settings.v1, see MAPPED",
    "lists:counted_seal": "keyed hash of the shown numbers; reads and writes nothing",
    "list_action:run_one": (
        "runs the module's own command in a savepoint; no kernel-owned storage"
    ),
    "list_bulk:select_ids": "settings read; tenant_settings.v1, see MAPPED",
    "flag_models": "flag storage; see the flags entry in FROZEN",
    # The marker columns are on the CALLER's own tables, named by the caller.
    # The premise is checked: `recycle_bin` imports no kernel model
    # (tests/unit/test_recycle_bin_kernel.py).
    "recycle_bin": (
        "marks and restores rows of the adopting module's own models; no "
        "kernel-owned storage, so no cross-module prerequisite"
    ),
    # Key-granular, NOT the whole module: the typed worker entry points are
    # MAPPED to `outbox_typed_claim.v1` above, so a caller that names event types
    # is visible to the gate. Only the all-types loop stays exempt.
    "messaging/worker:run_once": "the dispatcher process, not a module call path",
    "messaging/worker:run_forever": "the dispatcher process, not a module call path",
    "messaging/platform_worker:run_once": (
        "the dispatcher process, not a module call path"
    ),
    "messaging/platform_worker:run_forever": (
        "the dispatcher process, not a module call path"
    ),
    "messaging/relay_process": "the dispatcher process, not a module call path",
    "messaging/handlers": "run by the dispatcher process, not a module call path",
}


def _exported(tree: ast.Module) -> set[str]:
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            getattr(t, "id", "") == "__all__" for t in node.targets
        ):
            return {
                element.value
                for element in node.value.elts  # type: ignore[attr-defined]
                if isinstance(element, ast.Constant)
            }
    return set()


_WEB_REQUEST_TYPE: Final = re.compile(r"\bHTTPConnection\b")


def _takes_a_session(node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Does this entrypoint accept a database handle?

    The discriminator, and deliberately a structural one. A function that
    reaches storage needs a `Session` or `Connection` from its caller — the
    kernel builds neither for a module (`dotmac_kernel.db` is the assembly's,
    see NOT_MODULE_FACILITIES) — so the parameter IS the dependency, visible in
    the signature without reading the body.

    Reading bodies was the alternative and is worse: it drags in every helper a
    function happens to call, and it cannot see through a call into another
    module without becoming a whole-program analysis.
    """
    for argument in [*node.args.posonlyargs, *node.args.args, *node.args.kwonlyargs]:
        if argument.annotation is None:
            continue
        # `HTTPConnection` is the web request, not a database handle: skip that
        # exact name only. `Connection`, `Session` and anything else still count.
        annotation = _WEB_REQUEST_TYPE.sub("", ast.unparse(argument.annotation))
        # `ListContext` carries the request's session (and tenant) into a list
        # reader, export and bulk: it IS the database handle for those.
        if "Session" in annotation or "Connection" in annotation:
            return True
        if annotation == "ListContext":
            return True
    return False


def derive_persistence_backed() -> dict[str, str]:
    """Every kernel public entrypoint that takes a database handle.

    Returns `{facility key: source file}`. The completeness gate compares this
    against `MAPPED | FROZEN | OUT_OF_SCOPE`, so a kernel release that adds a
    storage-touching public function fails until somebody classifies it.
    """
    found: dict[str, str] = {}
    for path in sorted([*KERNEL_SRC.glob("*.py"), *KERNEL_SRC.glob("*/*.py")]):
        relative = path.relative_to(KERNEL_SRC).with_suffix("").as_posix()
        if relative in NOT_MODULE_FACILITIES or relative.startswith("migrations"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        exported = _exported(tree)
        for node in tree.body:
            if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                continue
            if node.name.startswith("_") or node.name not in exported:
                continue
            if _takes_a_session(node):
                found[f"{relative}:{node.name}"] = str(path.relative_to(REPO_ROOT))
    return found


def classified() -> dict[str, Facility | None]:
    """Every classified facility: `MAPPED` entries, `FROZEN` as None."""
    result: dict[str, Facility | None] = {f.key: f for f in MAPPED}
    for key in FROZEN:
        result[key] = None
    return result
