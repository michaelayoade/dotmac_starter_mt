"""Selectable dual-plane manifest for durable timer mechanics and the job runner.

Contract 2. Beyond the timer mechanics it declares the job runner's surface:
the ``durable_timers.job_due.v1`` event type this module consumes, its own
built-in retention jobs, the staff permissions and audit vocabulary, and the
staff API and page. It declares and reuses ``outbox_relay.v1`` for every claim,
lease, retry and dead-letter; it adds none of its own.
"""

from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    OUTBOX_TYPED_CLAIM_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.status_vocabulary import StatusState, StatusVocabularySpec
from dotmac_kernel.web_surfaces import (
    BrowserCapabilityRequirement,
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)

from dotmac_durable_timers.builtin import BUILTIN_JOBS
from dotmac_durable_timers.jobs import (
    JOB_DUE_EVENT,
    OUTCOME_DEAD_LETTER,
    OUTCOME_FAILED,
    OUTCOME_OK,
    OUTCOME_SKIPPED_PAUSED,
)
from dotmac_durable_timers.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_durable_timers.router import router as api_router
from dotmac_durable_timers.web import router as web_router
from dotmac_durable_timers.web import template_dir

#: How a job's last outcome reads on the staff page. The stored codes are the
#: `OUTCOME_*` constants (and the `ck_job_states_last_outcome` CHECK values);
#: `never_run` is the page-only state for a job with no outcome yet.
JOB_OUTCOME_VOCABULARY = StatusVocabularySpec(
    code="durable_timers.job_outcome",
    states=(
        StatusState(
            OUTCOME_OK,
            LocalizedText("durable_timers.outcome.ok", "Succeeded"),
            "positive",
        ),
        StatusState(
            OUTCOME_FAILED,
            LocalizedText("durable_timers.outcome.failed", "Failed, will retry"),
            "warning",
        ),
        StatusState(
            OUTCOME_DEAD_LETTER,
            LocalizedText(
                "durable_timers.outcome.dead_letter", "Stopped after retries"
            ),
            "negative",
        ),
        StatusState(
            OUTCOME_SKIPPED_PAUSED,
            LocalizedText("durable_timers.outcome.skipped_paused", "Skipped (paused)"),
            "neutral",
        ),
        StatusState(
            "never_run",
            LocalizedText("durable_timers.outcome.never_run", "Never run"),
            "neutral",
        ),
    ),
    absent="never_run",
)

module = ModuleManifest(
    code="durable_timers",
    version="0.1.0a3",
    contract_version=2,
    core=False,
    short_code="timers",
    migration_prefix="dt",
    migration_branch="durable_timers",
    tables=TENANT_TABLES,
    platform_tables=PLATFORM_TABLES,
    requires=(
        MODULE_DATABASE_ROLES_V1.name,
        OUTBOX_RELAY_V1.name,
        OUTBOX_TYPED_CLAIM_V1.name,
    ),
    tenant_requires=(TENANT_SCOPE_CATALOG_V1.name, TENANT_AUDIT_LOG_V1.name),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
    outbox_event_types=(JOB_DUE_EVENT,),
    jobs=BUILTIN_JOBS,
    status_vocabularies=(JOB_OUTCOME_VOCABULARY,),
    api_routers=[api_router],
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(web_router,),
            navigation=(
                WebNavItem(
                    code="durable_timers.jobs",
                    region="primary",
                    label=None,
                    route_name="list",
                    order=90,
                ),
            ),
            pages=(
                WebPage(
                    "list",
                    LocalizedText("durable_timers.jobs.title", "Background jobs"),
                ),
            ),
            templates=TemplatePackage(namespace="durable_timers", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
        ),
    ),
    permissions=[
        PermissionSpec(
            code="durable_timers.jobs.read",
            description="List declared jobs, next due, last outcome and dead letters.",
        ),
        PermissionSpec(
            code="durable_timers.jobs.run",
            description=(
                "Run a job now (makes its next generation due immediately). "
                "Applies to EVERY module's scheduled jobs in the tenant, not "
                "only this module's."
            ),
        ),
        PermissionSpec(
            code="durable_timers.jobs.manage",
            description=(
                "Pause and resume a job's scheduling. Applies to EVERY "
                "module's scheduled jobs in the tenant, not only this module's."
            ),
        ),
    ],
    audit_actions=[
        "durable_timers.job.run_now",
        "durable_timers.job.pause",
        "durable_timers.job.resume",
        "durable_timers.job.dead_letter",
    ],
)

__all__ = ["JOB_OUTCOME_VOCABULARY", "module"]
