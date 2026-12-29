"""Installable module declaration for the approval-state owner.

`mod_approvals` / prefix `ap` / branch label `approvals` are allocated in
`dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER` (`APPROVALS_MIGRATION_OWNER`,
kernel `0.1.0a59`), and this manifest must match that row exactly or the module
cannot register at all.

Both plane tuples are populated. That is the ADR-0023 case this module exists to
demonstrate honestly: approvals are a real tenant capability in ERP AND a real
control-plane capability in the vendor control plane, so both planes are
DECLARED rather than one being inferred from a missing column.
"""

from dataclasses import replace

from dotmac_kernel.contributions import (
    Ask,
    CommandGround,
    ExtensionPoint,
    Follower,
)
from dotmac_kernel.history_rights import history_word
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    ROLE_RIGHTS_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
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
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

from dotmac_approvals import details as _details  # noqa: F401
from dotmac_approvals import record_kinds as _record_kinds  # noqa: F401
from dotmac_approvals import rounds
from dotmac_approvals.contracts import EVENT_FOR_STATE
from dotmac_approvals.lists import (
    FACT_CATALOGUE,
    ITEM_CATALOGUE,
    ITEM_RECORD,
    READ,
    RUN_CATALOGUE,
)
from dotmac_approvals.manage import MANAGE_CATALOGUES, PROCESS_READ
from dotmac_approvals.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_approvals.process_contracts import (
    MANAGE_DELEGATIONS_PERMISSION,
    MANAGE_LIMITS_PERMISSION,
    MANAGE_RUNS_PERMISSION,
    MANAGE_SETTINGS_PERMISSION,
    PUBLISH_PERMISSION,
)
from dotmac_approvals.processes import clear_for_command, hold_for_command
from dotmac_approvals.registry import (
    LINE_MANAGER_POINT,
    PROCESS_POINT,
    LineManagerSource,
    RegisteredProcess,
)
from dotmac_approvals.role_health import APPROVER_ROLES
from dotmac_approvals.web import LISTS
from dotmac_approvals.web import router as web_router

_PG_CATALOG = "pg_catalog"


def _base_type(name: str, formatted: str) -> PostgresTypeContractV1:
    return PostgresTypeContractV1(
        kind=PostgresTypeKind.BASE, schema=_PG_CATALOG, name=name, formatted=formatted
    )


_UUID = _base_type("uuid", "uuid")
_INT4 = _base_type("int4", "integer")
_BOOL = _base_type("bool", "boolean")
_TEXT = _base_type("text", "text")
_TIMESTAMPTZ = _base_type("timestamptz", "timestamp with time zone")
_JSON = _base_type("json", "json")
_DATE = _base_type("date", "date")


def _varchar(length: int) -> PostgresTypeContractV1:
    return _base_type("varchar", f"character varying({length})")


def _col(
    name: str, ordinal: int, pg_type: PostgresTypeContractV1, *, nullable: bool
) -> DatabaseColumnContractV1:
    return DatabaseColumnContractV1(
        name=name, ordinal=ordinal, postgres_type=pg_type, nullable=nullable
    )


def _timestamp_col(name: str, ordinal: int) -> DatabaseColumnContractV1:
    return DatabaseColumnContractV1(
        name=name,
        ordinal=ordinal,
        postgres_type=_TIMESTAMPTZ,
        nullable=False,
        generation=DatabaseColumnGeneration.DEFAULT,
        expression="now()",
    )


def _bool_default_false(name: str, ordinal: int) -> DatabaseColumnContractV1:
    return DatabaseColumnContractV1(
        name=name,
        ordinal=ordinal,
        postgres_type=_BOOL,
        nullable=False,
        generation=DatabaseColumnGeneration.DEFAULT,
        expression="false",
    )


# Facts observed live against PostgreSQL 16 (kernel + assembly + this module's
# migrations composed to head `ap_0002_outbox_relay`, both planes selected) via
# `dotmac_kernel.database_catalog_comparator.observe_postgres_tables_columns`,
# self-verified with `compare_module_database_catalog` before being frozen
# here. Never hand-derived from the migration source.
_APPROVAL_POLICIES_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("policy_code", 3, _varchar(120), nullable=False),
    _col("version", 4, _INT4, nullable=False),
    _col("levels", 5, _JSON, nullable=False),
    _bool_default_false("allow_self_approval", 6),
    _col("document_digest", 7, _varchar(71), nullable=False),
    _timestamp_col("created_at", 8),
    _timestamp_col("updated_at", 9),
)
_APPROVAL_REQUESTS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("policy_code", 3, _varchar(120), nullable=True),
    _col("policy_version", 4, _INT4, nullable=True),
    _col("subject_type", 5, _varchar(120), nullable=False),
    _col("subject_id", 6, _varchar(200), nullable=False),
    _col("content_digest", 7, _varchar(71), nullable=False),
    _col("requested_by", 8, _UUID, nullable=False),
    _col("state", 9, _varchar(16), nullable=False),
    _col("current_level", 10, _INT4, nullable=False),
    _col("idempotency_key", 11, _varchar(200), nullable=False),
    _col("completed_at", 12, _TIMESTAMPTZ, nullable=True),
    _col("note", 13, _TEXT, nullable=True),
    _timestamp_col("created_at", 14),
    _timestamp_col("updated_at", 15),
    _col("definition_id", 16, _UUID, nullable=True),
)
_APPROVAL_DECISIONS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("request_id", 3, _UUID, nullable=False),
    _col("level", 4, _INT4, nullable=False),
    _col("actor_id", 5, _UUID, nullable=False),
    _col("action", 6, _varchar(16), nullable=False),
    _col("comment", 7, _TEXT, nullable=True),
    _col("delegated_from", 8, _UUID, nullable=True),
    _bool_default_false("mfa_verified", 9),
    _col("decided_at", 10, _TIMESTAMPTZ, nullable=False),
    _timestamp_col("created_at", 11),
    _timestamp_col("updated_at", 12),
    _bool_default_false("own_approval", 13),
)
_PLATFORM_APPROVAL_POLICIES_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("policy_code", 2, _varchar(120), nullable=False),
    _col("version", 3, _INT4, nullable=False),
    _col("levels", 4, _JSON, nullable=False),
    _bool_default_false("allow_self_approval", 5),
    _col("document_digest", 6, _varchar(71), nullable=False),
    _timestamp_col("created_at", 7),
    _timestamp_col("updated_at", 8),
)
_PLATFORM_APPROVAL_REQUESTS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("policy_code", 2, _varchar(120), nullable=False),
    _col("policy_version", 3, _INT4, nullable=False),
    _col("subject_type", 4, _varchar(120), nullable=False),
    _col("subject_id", 5, _varchar(200), nullable=False),
    _col("content_digest", 6, _varchar(71), nullable=False),
    _col("requested_by", 7, _UUID, nullable=False),
    _col("state", 8, _varchar(16), nullable=False),
    _col("current_level", 9, _INT4, nullable=False),
    _col("idempotency_key", 10, _varchar(200), nullable=False),
    _col("completed_at", 11, _TIMESTAMPTZ, nullable=True),
    _col("note", 12, _TEXT, nullable=True),
    _timestamp_col("created_at", 13),
    _timestamp_col("updated_at", 14),
)
_PLATFORM_APPROVAL_DECISIONS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("request_id", 2, _UUID, nullable=False),
    _col("level", 3, _INT4, nullable=False),
    _col("actor_id", 4, _UUID, nullable=False),
    _col("action", 5, _varchar(16), nullable=False),
    _col("comment", 6, _TEXT, nullable=True),
    _col("delegated_from", 7, _UUID, nullable=True),
    _bool_default_false("mfa_verified", 8),
    _col("decided_at", 9, _TIMESTAMPTZ, nullable=False),
    _timestamp_col("created_at", 10),
    _timestamp_col("updated_at", 11),
)

# Candidate ap_0003 declaration. These column coordinates are UNVERIFIED until
# Git-hosted PostgreSQL 16 observes and compares the migrated catalogue.
_APPROVAL_WITHDRAWALS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("request_id", 3, _UUID, nullable=False),
    _col("actor_id", 4, _UUID, nullable=False),
    _col("authority_ref", 5, _varchar(200), nullable=False),
    _col("reason", 6, _TEXT, nullable=False),
    _col("effective_at", 7, _TIMESTAMPTZ, nullable=False),
    _col("external_ref", 8, _varchar(200), nullable=False),
    _col("approved_at", 9, _TIMESTAMPTZ, nullable=False),
    _timestamp_col("created_at", 10),
)
_PLATFORM_APPROVAL_WITHDRAWALS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("request_id", 2, _UUID, nullable=False),
    _col("actor_id", 3, _UUID, nullable=False),
    _col("authority_ref", 4, _varchar(200), nullable=False),
    _col("reason", 5, _TEXT, nullable=False),
    _col("effective_at", 6, _TIMESTAMPTZ, nullable=False),
    _col("external_ref", 7, _varchar(200), nullable=False),
    _col("approved_at", 8, _TIMESTAMPTZ, nullable=False),
    _timestamp_col("created_at", 9),
)


# ap_0005 / ap_0006 declarations (including the changes to the request and
# decision tables above). UNVERIFIED until compared with a migrated PostgreSQL
# 16 catalogue by `tests/test_approvals_isolation.py`.
_APPROVAL_DELEGATIONS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("from_person", 3, _UUID, nullable=False),
    _col("to_person", 4, _UUID, nullable=False),
    _col("starts_on", 5, _DATE, nullable=False),
    _col("ends_on", 6, _DATE, nullable=False),
    _col("created_by", 7, _UUID, nullable=False),
    _col("revoked_at", 8, _TIMESTAMPTZ, nullable=True),
    _timestamp_col("created_at", 9),
    _timestamp_col("updated_at", 10),
)
_PROCESS_SETTINGS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("process_code", 3, _varchar(120), nullable=False),
    _col("approval_required", 4, _BOOL, nullable=False),
    _col("allow_own_approval", 5, _BOOL, nullable=False),
    _col("allow_repeat_approver", 6, _BOOL, nullable=False),
    _col("updated_by", 7, _UUID, nullable=False),
    _timestamp_col("created_at", 8),
    _timestamp_col("updated_at", 9),
    _bool_default_false("require_approver_limit", 10),
    _col("fallback_approver", 11, _UUID, nullable=True),
    DatabaseColumnContractV1(
        name="above_approved",
        ordinal=12,
        postgres_type=_varchar(16),
        nullable=False,
        generation=DatabaseColumnGeneration.DEFAULT,
        expression="'approve_again'::character varying",
    ),
    _bool_default_false("skip_within_approved", 13),
)
_AUTHORITY_LIMITS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("process_code", 3, _varchar(120), nullable=False),
    _col("holder_kind", 4, _varchar(16), nullable=False),
    _col("holder_ref", 5, _varchar(200), nullable=False),
    _col("period", 6, _varchar(16), nullable=False),
    _col("currency_code", 7, _varchar(3), nullable=False),
    _col("limit_value", 8, _JSON, nullable=False),
    _col("set_by", 9, _UUID, nullable=False),
    _timestamp_col("created_at", 10),
    _timestamp_col("updated_at", 11),
)
_PROCESS_DEFINITIONS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("process_code", 3, _varchar(120), nullable=False),
    _col("version", 4, _INT4, nullable=True),
    _col("document", 5, _JSON, nullable=False),
    _col("created_by", 6, _UUID, nullable=False),
    _col("published_by", 7, _UUID, nullable=True),
    _col("published_at", 8, _TIMESTAMPTZ, nullable=True),
    _timestamp_col("created_at", 9),
    _timestamp_col("updated_at", 10),
)
_PROCESS_RUNS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("process_code", 3, _varchar(120), nullable=False),
    _col("definition_id", 4, _UUID, nullable=False),
    _col("definition_version", 5, _INT4, nullable=False),
    _col("subject_type", 6, _varchar(120), nullable=False),
    _col("subject_id", 7, _varchar(200), nullable=False),
    _col("content_digest", 8, _varchar(71), nullable=False),
    _col("command", 9, _varchar(120), nullable=False),
    _col("submitted_by", 10, _UUID, nullable=False),
    _col("own_people", 11, _JSON, nullable=False),
    _col("approval_required", 12, _BOOL, nullable=False),
    _col("allow_own_approval", 13, _BOOL, nullable=False),
    _col("allow_repeat_approver", 14, _BOOL, nullable=False),
    _col("facts", 15, _JSON, nullable=False),
    _col("state", 16, _varchar(16), nullable=False),
    _col("basis", 17, _varchar(16), nullable=True),
    _col("outcome_reason", 18, _TEXT, nullable=True),
    _col("idempotency_key", 19, _varchar(200), nullable=False),
    _col("completed_at", 20, _TIMESTAMPTZ, nullable=True),
    _col("acted_at", 21, _TIMESTAMPTZ, nullable=True),
    _col("acted_by", 22, _UUID, nullable=True),
    _col("act_key", 23, _varchar(200), nullable=True),
    _timestamp_col("created_at", 24),
    _timestamp_col("updated_at", 25),
    _col("title", 26, _varchar(200), nullable=True),
)
_PROCESS_RUN_STEPS_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("run_id", 3, _UUID, nullable=False),
    _col("position", 4, _INT4, nullable=False),
    _col("kind", 5, _varchar(16), nullable=False),
    _col("label", 6, _varchar(200), nullable=False),
    _col("assignees", 7, _JSON, nullable=False),
    _col("how_many", 8, _INT4, nullable=False),
    _col("due_in_days", 9, _INT4, nullable=True),
    _col("due_on", 10, _DATE, nullable=True),
    _col("state", 11, _varchar(16), nullable=False),
    _col("request_id", 12, _UUID, nullable=True),
    _col("completed_by", 13, _UUID, nullable=True),
    _col("completed_at", 14, _TIMESTAMPTZ, nullable=True),
    _col("note", 15, _TEXT, nullable=True),
    _timestamp_col("created_at", 16),
    _timestamp_col("updated_at", 17),
)


_PUT_ASIDE_COLUMNS = (
    _col("id", 1, _UUID, nullable=False),
    _col("tenant_id", 2, _UUID, nullable=False),
    _col("person_id", 3, _UUID, nullable=False),
    _col("item", 4, _varchar(120), nullable=False),
    _col("until", 5, _DATE, nullable=False),
    _timestamp_col("created_at", 6),
    _timestamp_col("updated_at", 7),
)

_DATABASE_CATALOG = ModuleDatabaseCatalogContributionV1(
    lineage_head="ap_0009_put_aside",
    tables=(
        ModuleDatabaseTableContractV1(
            name="approval_decisions",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_APPROVAL_DECISIONS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="approval_delegations",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_APPROVAL_DELEGATIONS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="approval_policies",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_APPROVAL_POLICIES_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="approval_put_aside",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PUT_ASIDE_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="approval_requests",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_APPROVAL_REQUESTS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="approval_withdrawals",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_APPROVAL_WITHDRAWALS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="authority_limits",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_AUTHORITY_LIMITS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="platform_approval_decisions",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PLATFORM_APPROVAL_DECISIONS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="platform_approval_policies",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PLATFORM_APPROVAL_POLICIES_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="platform_approval_requests",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PLATFORM_APPROVAL_REQUESTS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="platform_approval_withdrawals",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PLATFORM_APPROVAL_WITHDRAWALS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="process_definitions",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PROCESS_DEFINITIONS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="process_run_steps",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PROCESS_RUN_STEPS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="process_runs",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PROCESS_RUNS_COLUMNS,
        ),
        ModuleDatabaseTableContractV1(
            name="process_settings",
            relation_kind=DatabaseRelationKind.TABLE,
            columns=_PROCESS_SETTINGS_COLUMNS,
        ),
    ),
)

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "approvals.action_taken": "Approval action taken",
        "approvals.amounts_allowed": "Amounts allowed by an approval",
        "approvals.definition_published": "Approval process published",
        "approvals.delegation_created": "Delegation added",
        "approvals.delegation_revoked": "Delegation ended",
        "approvals.limit_removed": "Approval limit removed",
        "approvals.limit_set": "Approval limit set",
        "approvals.own_approval": "Own request approved",
        "approvals.own_limit_changed": "Own limit changed",
        "approvals.run_cancelled": "Approval cancelled",
        "approvals.run_started": "Approval requested",
        "approvals.settings_changed": "Approval settings changed",
        "approvals.step_reassigned": "Approval step reassigned",
        "approvals.task_completed": "Approval task completed",
        "approvals.vote_recorded": "Vote recorded",
        "approvals.process": "Approval process",
        "approvals.process_run": "Approval",
        "approvals.delegation": "Delegation",
    }
)

module = ModuleManifest(
    # a round ends when its record leaves it, whichever road moved the record
    followers=(
        Follower("after_flush", rounds.noted, even_off=True),
        Follower("before_commit", rounds.settle, even_off=True),
    ),
    code="approvals",
    version="0.1.0a11",
    core=False,
    short_code="approvals",
    migration_prefix="ap",
    migration_branch="approvals",
    health_sections=(APPROVER_ROLES,),
    tables=TENANT_TABLES,
    platform_tables=PLATFORM_TABLES,
    command_grounds=(
        CommandGround("approvals.clearance", clear_for_command, hold_for_command),
    ),
    outbox_event_types=tuple(sorted(EVENT_FOR_STATE.values())),
    database_catalog=_DATABASE_CATALOG,
    # Split by plane, but NEVER used as the selector. Vendor CP truthfully has
    # the kernel tenant catalogue in its composed database and still selects
    # only PLATFORM here; the assembly's ModulePlaneSelection owns that intent.
    # Roles are common, while only the tenant plane needs the tenant catalogue.
    #
    # Deliberately NOT an identity or RBAC prerequisite either way: role
    # membership arrives on the `Actor` value at the call site, so this module
    # installs beside a product whose RBAC the kernel has never seen.
    #
    # `outbox_relay.v1` (kernel a67) is the effect this module has always
    # needed and could never name: `dotmac_approvals.outbox` enqueues into
    # `public.outbox_events` / `public.platform_outbox_events` at REQUEST time
    # and `ap_0001` creates neither. COMMON because both planes enqueue — the
    # tenant plane through `enqueue_event`, the control plane through
    # `enqueue_platform_event` — so a PLATFORM-only install needs it too.
    requires=(MODULE_DATABASE_ROLES_V1.name, OUTBOX_RELAY_V1.name),
    # The tenant audit trail arrives with `ap_0005` (delegations and processes),
    # and so does reading the organisation's kernel settings.
    tenant_requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
        ROLE_RIGHTS_V1.name,
    ),
    # A module adds the processes it owns; whoever keeps reporting lines may say
    # who somebody's manager is.
    extension_points=(
        ExtensionPoint(
            PROCESS_POINT,
            RegisteredProcess,
            asks=(
                Ask("decide", when="save", writes=True, shown="nothing"),
                Ask("complete", when="save", writes=True, shown="nothing"),
                Ask("cancel", when="save", writes=True, shown="nothing"),
                # both are given on the approvals list's own screen, to who
                # is asked to decide now (`lists`)
                Ask(
                    "lowerable",
                    when="save",
                    writes="locks",
                    shown="asker:approvals.items",
                ),
                Ask("explain", when="page", shown="asker:approvals.items"),
            ),
        ),
        ExtensionPoint(
            LINE_MANAGER_POINT,
            LineManagerSource,
            asks=(
                Ask("line_above", when="save", shown="asker:approvals.items"),
                Ask("passed", when="save", writes=True, shown="nothing"),
            ),
        ),
    ),
    column_catalogues=(
        ITEM_CATALOGUE,
        FACT_CATALOGUE,
        RUN_CATALOGUE,
        *MANAGE_CATALOGUES,
    ),
    lists=LISTS,
    records=(ITEM_RECORD,),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(web_router,),
            navigation=(
                WebNavItem(
                    code="approvals.items",
                    region="primary",
                    label=None,
                    route_name="approvals_items",
                    order=60,
                ),
            ),
            pages=(
                WebPage(
                    "approvals_items",
                    LocalizedText("approvals.page.items", "Approvals"),
                ),
                WebPage(
                    "approvals_item",
                    LocalizedText("approvals.page.item", "Approval"),
                ),
                WebPage(
                    "approvals_delegations",
                    LocalizedText("approvals.page.delegations", "Delegations"),
                ),
                WebPage(
                    "approvals_runs",
                    LocalizedText("approvals.page.runs", "All requests"),
                ),
                WebPage(
                    "approvals_limits",
                    LocalizedText("approvals.page.limits", "Approval limits"),
                ),
                WebPage(
                    "approvals_processes",
                    LocalizedText("approvals.page.processes", "Approval processes"),
                ),
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    # Whoever may change something may also open its page.
    permissions=(
        PermissionSpec(
            code=READ,
            description="See and decide the approvals that concern you.",
            default_roles=("admin", "staff"),
        ),
        PermissionSpec(
            code=PROCESS_READ,
            description="See approval processes, their settings and steps.",
        ),
        PermissionSpec(
            code=MANAGE_SETTINGS_PERMISSION,
            description="Turn approval and own approval on or off for a process.",
            opens=(PROCESS_READ,),
        ),
        PermissionSpec(
            code=PUBLISH_PERMISSION,
            description="Edit and publish a process definition.",
            opens=(PROCESS_READ,),
        ),
        PermissionSpec(
            code=MANAGE_RUNS_PERMISSION,
            description="Cancel or reassign another person's process item.",
            opens=(READ,),
        ),
        PermissionSpec(
            code=MANAGE_LIMITS_PERMISSION,
            description="Set how much a person or role may approve.",
        ),
        PermissionSpec(
            code=MANAGE_DELEGATIONS_PERMISSION,
            description="Record or revoke a delegation for another person.",
            opens=(READ,),
        ),
    ),
    words=_AUDIT_WORDS,
    audit_actions=(
        "approvals.action_taken",
        "approvals.amounts_allowed",
        "approvals.definition_published",
        "approvals.delegation_created",
        "approvals.delegation_revoked",
        "approvals.limit_removed",
        "approvals.limit_set",
        "approvals.own_approval",
        "approvals.own_limit_changed",
        "approvals.run_cancelled",
        "approvals.run_started",
        "approvals.settings_changed",
        "approvals.step_reassigned",
        "approvals.task_completed",
        "approvals.vote_recorded",
    ),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
)

#: For an assembly that takes the platform plane only: the tenant plane's pages
#: and what draws them are left out.
module_without_screens = replace(
    module, web_surfaces=(), lists=(), records=(), column_catalogues=()
)

__all__ = ["module", "module_without_screens"]

# the words this module's history lines are written under, and their records
history_word("approvals.delegation", "approval_delegation")
