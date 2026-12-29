"""Commercial Agreements' `ModuleManifest` — the fourteenth stateful module.

Must match `COMMERCIAL_AGREEMENTS_MIGRATION_OWNER` in the kernel ledger exactly
or `NamespaceRegistry.from_manifests` refuses the composition at boot:
`short_code="agreements"` → `mod_agreements`, `migration_prefix="cg"` →
`cg_0001_…`, `migration_branch="commercial_agreements"`, and `tables` /
`platform_tables` bounding what the composed gate will accept the migration
creating.

## Platform plane only, declared and not inferred

`tables=()` is a DECLARATION that this module has no tenant plane, not an
oversight. ADR-0023 rejects inferring a plane from a missing `tenant_id`, and
ADR-0057 § 7 derives the plane from a consumer that exists today: the vendor
control plane owns vendor↔operator agreements, and no tenant data plane holds
one. Sub sells ISP service to subscribers, which is a different subject with a
different owner (`dotmac-subscriptions`, ruling A2(a)).

A tenant plane declared "for later" is a plane whose isolation nobody tests.

## `core=False`, and vendor-assembly-only beyond that

A data plane installing this module would be acquiring the wrong half of the
commercial relationship. Being non-core is the first guard; the import-linter
contract forbidding this repository's assembly from importing it is the second.

## One audit action, declared because it HAS a consumer

`commercial_agreement.transitioned` is written by every transition inside its
idempotent operation, so the declaration is live rather than aspirational —
which is the test ADR-0008's registries apply: a declared code with no consumer
is dead vocabulary that reads as a working gate.

It is deliberately ONE code and not ten. The action is "a commercial agreement
transitioned"; which transition is a detail in the record. Declaring a code per
verb would put the lifecycle in two places — the manifest and the status enum —
and leave them free to drift, which is the duplicate-vocabulary defect ADR-0008
exists to prevent rather than an application of it.

The two permissions are those of signed agreements (tenant plane); the platform
lifecycle still has no routers and no capability codes.

## Two logical prerequisites, both written at REQUEST time

Neither is created by this module's own migrations, and an undeclared runtime
dependency is still a dependency — it just has no DDL to betray it. An adopter
that runs its own lineage and never ran the kernel's would pass every gate this
module has, migrate cleanly, and die on `UndefinedTable` at the first
transition. Same defect as `dotmac-numbering` 0.1.0a1 and `dotmac-integration`
0.1.0a1..a3.

- Every command delegates at-most-once to the kernel (hard rule 23, ADR-0014),
  writing `public.platform_idempotency_records`.
- Every transition writes `public.platform_audit_events` through
  `write_platform_audit_event`, inside the same operation.

COMMON rather than `platform_requires`, for the reason
`dotmac-entitlement-allocation` records: this module has exactly one plane,
`supported_plane_sets` is unset, so the declared platform plane installs
atomically and there is no selection under which the requirement could lapse. A
plane-conditional list would condition on something that cannot vary.
"""

from __future__ import annotations

from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import LinkRef, ModuleManifest, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    PLATFORM_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.product_database_catalog import (
    DatabaseColumnContractV1,
    DatabaseColumnGeneration,
    DatabaseRelationKind,
    ModuleDatabaseCatalogContributionV1,
    ModuleDatabaseTableContractV1,
    PostgresTypeContractV1,
    PostgresTypeKind,
)
from dotmac_kernel.wording import audit_words

from dotmac_commercial_agreements import (
    contract_models as _contract_models,  # noqa: F401
)
from dotmac_commercial_agreements.facts import PUBLISHED_EVENT_TYPES
from dotmac_commercial_agreements.signature_models import (
    SEE,
    TENANT_TABLES,
    WITHDRAW,
)

# The three `cg_0001_agreements` tables were transcribed verbatim from
# `observe_postgres_tables_columns(conn, schemas=("mod_agreements",))` against a
# disposable PostgreSQL 16 database at that composed head. The
# `agreement_approval_withdrawals` table (`cg_0002_approval_withdrawals`) was
# DRAFTED from its migration and is verified against a live observation by
# `tests/test_commercial_agreements_platform_isolation.py` in CI — a
# repository-local claim resting on that test, not on a local observation.
_VARCHAR = "pg_catalog", "varchar"
_UUID = "pg_catalog", "uuid"
_INT4 = "pg_catalog", "int4"
_TEXT = "pg_catalog", "text"
_JSONB = "pg_catalog", "jsonb"
_DATE = "pg_catalog", "date"
_TIMESTAMPTZ = "pg_catalog", "timestamptz"
_BOOL = "pg_catalog", "bool"


def _base_type(schema: str, name: str, formatted: str) -> PostgresTypeContractV1:
    return PostgresTypeContractV1(
        kind=PostgresTypeKind.BASE, schema=schema, name=name, formatted=formatted
    )


def _column(
    name: str,
    ordinal: int,
    type_: tuple[str, str],
    formatted: str,
    *,
    nullable: bool,
    generated_now: bool = False,
) -> DatabaseColumnContractV1:
    return DatabaseColumnContractV1(
        name=name,
        ordinal=ordinal,
        postgres_type=_base_type(type_[0], type_[1], formatted),
        nullable=nullable,
        generation=(
            DatabaseColumnGeneration.DEFAULT
            if generated_now
            else DatabaseColumnGeneration.NONE
        ),
        expression="now()" if generated_now else "",
    )


_AGREEMENT_EVENTS = ModuleDatabaseTableContractV1(
    name="agreement_events",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("agreement_id", 2, _UUID, "uuid", nullable=False),
        _column("sequence", 3, _INT4, "integer", nullable=False),
        _column("event_type", 4, _VARCHAR, "character varying(60)", nullable=False),
        _column("from_status", 5, _VARCHAR, "character varying(24)", nullable=True),
        _column("to_status", 6, _VARCHAR, "character varying(24)", nullable=False),
        _column("actor_ref", 7, _VARCHAR, "character varying(200)", nullable=True),
        _column("reason", 8, _TEXT, "text", nullable=True),
        _column("evidence", 9, _JSONB, "jsonb", nullable=True),
        _column("command_id", 10, _VARCHAR, "character varying(200)", nullable=False),
        _column(
            "created_at",
            11,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column(
            "updated_at",
            12,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
    ),
)

_AGREEMENT_LINES = ModuleDatabaseTableContractV1(
    name="agreement_lines",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("agreement_id", 2, _UUID, "uuid", nullable=False),
        _column("line_no", 3, _INT4, "integer", nullable=False),
        _column("product_code", 4, _VARCHAR, "character varying(120)", nullable=False),
        _column("release_ref", 5, _VARCHAR, "character varying(200)", nullable=True),
        _column("offer_ref", 6, _VARCHAR, "character varying(200)", nullable=True),
        _column(
            "capability_code", 7, _VARCHAR, "character varying(120)", nullable=False
        ),
        _column("quantity", 8, _INT4, "integer", nullable=False),
        _column("unit_amount", 9, _VARCHAR, "character varying(40)", nullable=False),
        _column(
            "unit_currency_code", 10, _VARCHAR, "character varying(3)", nullable=False
        ),
        _column(
            "created_at",
            11,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column(
            "updated_at",
            12,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
    ),
)

_AGREEMENTS = ModuleDatabaseTableContractV1(
    name="agreements",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("reference", 2, _VARCHAR, "character varying(120)", nullable=False),
        _column("agreement_family_id", 3, _UUID, "uuid", nullable=False),
        _column("agreement_version", 4, _INT4, "integer", nullable=False),
        _column(
            "counterparty_ref", 5, _VARCHAR, "character varying(200)", nullable=False
        ),
        _column(
            "agreement_type", 6, _VARCHAR, "character varying(120)", nullable=False
        ),
        _column("status", 7, _VARCHAR, "character varying(24)", nullable=False),
        _column("effective_date", 8, _DATE, "date", nullable=False),
        _column("expiry_date", 9, _DATE, "date", nullable=False),
        _column("accepted_snapshot", 10, _JSONB, "jsonb", nullable=True),
        _column("content_hash", 11, _VARCHAR, "character varying(64)", nullable=True),
        _column(
            "approval_policy_code",
            12,
            _VARCHAR,
            "character varying(120)",
            nullable=True,
        ),
        _column("approval_policy_version", 13, _INT4, "integer", nullable=True),
        _column(
            "approval_decision_ref",
            14,
            _VARCHAR,
            "character varying(200)",
            nullable=True,
        ),
        _column(
            "approved_at", 15, _TIMESTAMPTZ, "timestamp with time zone", nullable=True
        ),
        _column(
            "activation_rule", 16, _VARCHAR, "character varying(120)", nullable=True
        ),
        _column(
            "activation_reference",
            17,
            _VARCHAR,
            "character varying(200)",
            nullable=True,
        ),
        _column(
            "activated_at", 18, _TIMESTAMPTZ, "timestamp with time zone", nullable=True
        ),
        _column("suspension_reason", 19, _TEXT, "text", nullable=True),
        _column("termination_reason", 20, _TEXT, "text", nullable=True),
        _column("last_reason", 21, _TEXT, "text", nullable=True),
        _column("supersedes_id", 22, _UUID, "uuid", nullable=True),
        _column("superseded_by_id", 23, _UUID, "uuid", nullable=True),
        _column("record_version", 24, _INT4, "integer", nullable=False),
        _column(
            "created_at",
            25,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column(
            "updated_at",
            26,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
    ),
)

_AGREEMENT_APPROVAL_WITHDRAWALS = ModuleDatabaseTableContractV1(
    name="agreement_approval_withdrawals",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("agreement_id", 2, _UUID, "uuid", nullable=False),
        _column(
            "approval_request_ref",
            3,
            _VARCHAR,
            "character varying(200)",
            nullable=False,
        ),
        _column(
            "approval_decision_ref",
            4,
            _VARCHAR,
            "character varying(200)",
            nullable=False,
        ),
        _column(
            "approval_policy_code",
            5,
            _VARCHAR,
            "character varying(120)",
            nullable=False,
        ),
        _column("approval_policy_version", 6, _INT4, "integer", nullable=False),
        _column("subject_ref", 7, _VARCHAR, "character varying(200)", nullable=False),
        _column("content_hash", 8, _VARCHAR, "character varying(64)", nullable=False),
        _column(
            "withdrawal_ref", 9, _VARCHAR, "character varying(200)", nullable=False
        ),
        _column("reason", 10, _TEXT, "text", nullable=False),
        _column(
            "withdrawn_at",
            11,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
        ),
        _column(
            "status_at_record", 12, _VARCHAR, "character varying(24)", nullable=False
        ),
        _column("approval_carried", 13, _BOOL, "boolean", nullable=False),
        _column("command_id", 14, _VARCHAR, "character varying(200)", nullable=False),
        _column("actor_ref", 15, _VARCHAR, "character varying(200)", nullable=True),
        _column(
            "created_at",
            16,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column(
            "updated_at",
            17,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
    ),
)

_SIGNED_AGREEMENTS = ModuleDatabaseTableContractV1(
    name="signed_agreements",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("tenant_id", 2, _UUID, "uuid", nullable=False),
        _column("customer_ref", 3, _VARCHAR, "character varying(200)", nullable=False),
        _column("signed_in_as", 4, _UUID, "uuid", nullable=False),
        _column("order_ref", 5, _VARCHAR, "character varying(200)", nullable=False),
        _column("terms_ref", 6, _VARCHAR, "character varying(200)", nullable=False),
        _column("text_shown", 7, _TEXT, "text", nullable=False),
        _column("text_sha256", 8, _VARCHAR, "character varying(64)", nullable=False),
        _column("signer_name", 9, _VARCHAR, "character varying(200)", nullable=False),
        _column("signer_email", 10, _VARCHAR, "character varying(320)", nullable=False),
        _column(
            "signed_at", 11, _TIMESTAMPTZ, "timestamp with time zone", nullable=False
        ),
        _column(
            "withdrawn_at", 12, _TIMESTAMPTZ, "timestamp with time zone", nullable=True
        ),
        _column("withdrawn_by", 13, _UUID, "uuid", nullable=True),
        _column("withdraw_reason", 14, _TEXT, "text", nullable=True),
    ),
)

_SIGNED_EVIDENCE = ModuleDatabaseTableContractV1(
    name="signed_agreement_evidence",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("agreement_id", 1, _UUID, "uuid", nullable=False),
        _column("tenant_id", 2, _UUID, "uuid", nullable=False),
        _column(
            "internet_address", 3, _VARCHAR, "character varying(80)", nullable=False
        ),
        _column("browser", 4, _VARCHAR, "character varying(500)", nullable=True),
    ),
)

_CUSTOMER_CONTRACTS = ModuleDatabaseTableContractV1(
    name="customer_contracts",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("tenant_id", 2, _UUID, "uuid", nullable=False),
        _column("number", 3, _VARCHAR, "character varying(40)", nullable=False),
        _column("customer_id", 4, _UUID, "uuid", nullable=True),
        _column("title", 5, _VARCHAR, "character varying(200)", nullable=False),
        _column("starts_on", 6, _DATE, "date", nullable=False),
        _column("ends_on", 7, _DATE, "date", nullable=True),
        _column("renews_months", 8, _INT4, "integer", nullable=False),
        _column("notice_days", 9, _INT4, "integer", nullable=False),
        _column("status", 10, _VARCHAR, "character varying(16)", nullable=False),
        _column("notice_on", 11, _DATE, "date", nullable=True),
        _column("notice_by", 12, _VARCHAR, "character varying(16)", nullable=True),
        _column("notice_ref", 13, _VARCHAR, "character varying(300)", nullable=True),
        _column("last_day", 14, _DATE, "date", nullable=True),
        _column("reminded_for", 15, _DATE, "date", nullable=True),
        _column("told_for", 16, _DATE, "date", nullable=True),
        _column(
            "created_at",
            17,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column(
            "updated_at",
            18,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column("wording_id", 19, _UUID, "uuid", nullable=True),
    ),
)

_CONTRACT_SERVICES = ModuleDatabaseTableContractV1(
    name="contract_services",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("tenant_id", 2, _UUID, "uuid", nullable=False),
        _column("contract_id", 3, _UUID, "uuid", nullable=False),
        _column("subscription_id", 4, _UUID, "uuid", nullable=True),
        _column("description", 5, _VARCHAR, "character varying(300)", nullable=False),
        _column("removed_on", 6, _DATE, "date", nullable=True),
        _column(
            "created_at",
            7,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column(
            "updated_at",
            8,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
    ),
)

_CONTRACT_VERSIONS = ModuleDatabaseTableContractV1(
    name="contract_versions",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("tenant_id", 2, _UUID, "uuid", nullable=False),
        _column("contract_id", 3, _UUID, "uuid", nullable=False),
        _column("version", 4, _INT4, "integer", nullable=False),
        _column("wording", 5, _TEXT, "text", nullable=False),
        _column("body", 6, _TEXT, "text", nullable=False),
        _column("ends_on", 7, _DATE, "date", nullable=True),
        _column("renews_months", 8, _INT4, "integer", nullable=False),
        _column("notice_days", 9, _INT4, "integer", nullable=False),
        _column(
            "signed_at", 10, _TIMESTAMPTZ, "timestamp with time zone", nullable=True
        ),
        _column("signed_name", 11, _VARCHAR, "character varying(200)", nullable=True),
        _column(
            "created_at",
            12,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column(
            "updated_at",
            13,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column("wording_id", 14, _UUID, "uuid", nullable=True),
        DatabaseColumnContractV1(
            name="changed_wording",
            ordinal=15,
            postgres_type=_base_type(*_BOOL, "boolean"),
            nullable=False,
            generation=DatabaseColumnGeneration.DEFAULT,
            expression="false",
        ),
    ),
)

_CONTRACT_WORDINGS = ModuleDatabaseTableContractV1(
    name="contract_wordings",
    relation_kind=DatabaseRelationKind.TABLE,
    columns=(
        _column("id", 1, _UUID, "uuid", nullable=False),
        _column("tenant_id", 2, _UUID, "uuid", nullable=False),
        _column("name", 3, _VARCHAR, "character varying(120)", nullable=False),
        _column("version", 4, _INT4, "integer", nullable=True),
        _column("body", 5, _TEXT, "text", nullable=False),
        _column("status", 6, _VARCHAR, "character varying(16)", nullable=False),
        _column(
            "created_at",
            7,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
        _column(
            "updated_at",
            8,
            _TIMESTAMPTZ,
            "timestamp with time zone",
            nullable=False,
            generated_now=True,
        ),
    ),
)

database_catalog = ModuleDatabaseCatalogContributionV1(
    lineage_head="cg_0005_contract_wordings",
    tables=(
        _AGREEMENT_APPROVAL_WITHDRAWALS,
        _AGREEMENT_EVENTS,
        _AGREEMENT_LINES,
        _AGREEMENTS,
        _CONTRACT_SERVICES,
        _CONTRACT_VERSIONS,
        _CONTRACT_WORDINGS,
        _CUSTOMER_CONTRACTS,
        _SIGNED_EVIDENCE,
        _SIGNED_AGREEMENTS,
    ),
)

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "commercial_agreement.transitioned": "Status changed",
        "commercial_agreement.approval_withdrawal_recorded": "Approval withdrawn",
        "commercial_agreement": "Agreement",
    }
)

module = ModuleManifest(
    links=(
        LinkRef(
            "dotmac_commercial_agreements.customer_had_link:module",
            ("commercial_agreements", "customers"),
        ),
        LinkRef(
            "dotmac_commercial_agreements.campaign_dates_link:module",
            ("commercial_agreements", "customers", "party"),
        ),
        LinkRef(
            "dotmac_commercial_agreements.customers_link:module",
            ("commercial_agreements", "customers", "party"),
        ),
    ),
    # the control plane's clock; the app with signing screens does not take it
    jobs=(
        JobSpec(
            code="commercial_agreements.expire",
            handler="dotmac_commercial_agreements.jobs:expire_ended",
            plane="platform",
            interval_seconds=3600,
            description="Expire agreements whose term has ended.",
        ),
    ),
    code="commercial_agreements",
    keeps_money=True,
    still_open=(
        OpenWork(
            "agreements",
            "status IN ('proposed', 'approved', 'active', 'suspended')",
            "agreements in force or on their way; ended by terminating or cancelling",
        ),
        OpenWork(
            "customer_contracts",
            "status IN ('open', 'notice')",
            "customer contracts running; ended by ending or cancelling them",
        ),
    ),
    version="0.1.0a4",
    core=False,
    short_code="agreements",
    migration_prefix="cg",
    migration_branch="commercial_agreements",
    tables=TENANT_TABLES,
    # In an app without a control plane the platform tables stay empty: they
    # have no right, page, job or list there.
    platform_tables=(
        "agreements",
        "agreement_lines",
        "agreement_events",
        "agreement_approval_withdrawals",
    ),
    requires=(IDEMPOTENCY_LEDGER_V1.name, PLATFORM_AUDIT_LOG_V1.name),
    tenant_requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
    ),
    # cg_0001 and cg_0002 are released and always make the platform tables, so
    # the tenant plane can't be taken alone.
    supported_plane_sets=(
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
    permissions=(
        PermissionSpec(
            code=SEE,
            description="See signed agreements.",
            default_roles=(SEE,),
            sensitive=True,
        ),
        PermissionSpec(
            code=WITHDRAW,
            description="Withdraw a signed agreement.",
            default_roles=(WITHDRAW,),
            sensitive=True,
        ),
    ),
    outbox_event_types=tuple(sorted(PUBLISHED_EVENT_TYPES)),
    words=_AUDIT_WORDS,
    audit_actions=(
        "commercial_agreement.transitioned",
        "commercial_agreement.approval_withdrawal_recorded",
    ),
    database_catalog=database_catalog,
)

__all__ = ["module"]
