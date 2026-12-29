"""Selectable dual-plane manifest for durable timer mechanics and the job runner.

Contract 2. Beyond the timer mechanics it declares the job runner's surface:
the ``durable_timers.job_due.v1`` event type this module consumes, its own
built-in retention jobs, the staff permissions and audit vocabulary, and the
staff API and page. It declares and reuses ``outbox_relay.v1`` for every claim,
lease, retry and dead-letter; it adds none of its own.
"""

from dataclasses import replace

from dotmac_kernel.contributions import EventHandlerSpec
from dotmac_kernel.module_absence import install_catch_up
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_KEPT_FAMILIES_V1,
    OUTBOX_RELAY_V1,
    OUTBOX_TYPED_CLAIM_V1,
    PLATFORM_AUDIT_LOG_V1,
    PLATFORM_OUTBOX_TYPED_CLAIM_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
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
from dotmac_kernel.wording import audit_words

from dotmac_durable_timers import record_kinds as _record_kinds  # noqa: F401
from dotmac_durable_timers.builtin import BUILTIN_JOBS
from dotmac_durable_timers.catch_up import start as start_catch_up
from dotmac_durable_timers.catch_up import state as catch_up_state
from dotmac_durable_timers.datasets import RUNS
from dotmac_durable_timers.health_page import JOBS, TITLE
from dotmac_durable_timers.jobs import (
    JOB_DUE_EVENT,
    OUTCOME_DEAD_LETTER,
    OUTCOME_FAILED,
    OUTCOME_OK,
    OUTCOME_SKIPPED_PAUSED,
)
from dotmac_durable_timers.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_durable_timers.router import router as api_router
from dotmac_durable_timers.signs import DOMAIN, PROGRAMS, SIGN_EVENT, SIGN_JOB
from dotmac_durable_timers.web import operator_router, template_dir
from dotmac_durable_timers.web import router as web_router

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "durable_timers.job.run_now": "Run now",
        "durable_timers.job.pause": "Paused",
        "durable_timers.job.resume": "Resumed",
        "durable_timers.job.schedule_change": "Schedule changed",
        "durable_timers.job.schedule_reset": "Schedule reset",
        "durable_timers.job.dead_letter": "Stopped after failing",
        "durable_timers.task.cancel": "Task cancelled",
        "durable_timers.task.outcome_checked": "Outcome checked",
        "durable_timers.task.repeat": "Task repeated",
        "job": "Background job",
        "task_run": "Task",
    }
)

install_catch_up(start_catch_up, catch_up_state)

module = ModuleManifest(
    code="durable_timers",
    stays_on="it runs every module's jobs",
    settings_pages=(
        SettingsPageSpec(
            code="durable_timers.signs",
            title=LocalizedText("durable_timers.settings.title", "Background jobs"),
            group="durable_timers",
            fields=(
                SettingsField(str(DOMAIN), "silent_minutes", "text", section="signs"),
            ),
            sections=(
                SettingsSection(
                    "signs",
                    LocalizedText("durable_timers.settings.signs", "Health"),
                ),
            ),
            search=("silent", "background", "health"),
            read="durable_timers.settings.read",
            manage="durable_timers.settings.manage",
        ),
    ),
    settings_groups=(
        SettingsGroup(
            "durable_timers",
            LocalizedText("durable_timers.settings.group", "Background jobs"),
            order=95,
        ),
    ),
    settings_exempt=(
        SettingsExempt("wording", "durable_timers.words", "words_page"),
        SettingsExempt("wording", "durable_timers.task_run.values", "words_page"),
        SettingsExempt("wording", "durable_timers.job_outcome.values", "words_page"),
    ),
    status_vocabularies=(
        StatusVocabularySpec(
            "durable_timers.job_outcome",
            (
                StatusState(
                    OUTCOME_OK,
                    LocalizedText("durable_timers.job_outcome.ok", "Succeeded"),
                    "positive",
                ),
                StatusState(
                    OUTCOME_FAILED,
                    LocalizedText("durable_timers.job_outcome.failed", "Failed"),
                    "negative",
                ),
                StatusState(
                    OUTCOME_DEAD_LETTER,
                    LocalizedText("durable_timers.job_outcome.dead_letter", "Stopped"),
                    "negative",
                ),
                StatusState(
                    OUTCOME_SKIPPED_PAUSED,
                    LocalizedText(
                        "durable_timers.job_outcome.skipped_paused", "Skipped"
                    ),
                    "neutral",
                ),
            ),
        ),
        StatusVocabularySpec(
            "durable_timers.task_run",
            (
                StatusState(
                    "queued",
                    LocalizedText("durable_timers.task_run.queued", "Queued"),
                    "neutral",
                ),
                StatusState(
                    "running",
                    LocalizedText("durable_timers.task_run.running", "Running"),
                    "info",
                ),
                StatusState(
                    "waiting",
                    LocalizedText("durable_timers.task_run.waiting", "Waiting"),
                    "warning",
                ),
                StatusState(
                    "succeeded",
                    LocalizedText("durable_timers.task_run.succeeded", "Succeeded"),
                    "positive",
                ),
                StatusState(
                    "failed",
                    LocalizedText("durable_timers.task_run.failed", "Failed"),
                    "negative",
                ),
                StatusState(
                    "cancelled",
                    LocalizedText("durable_timers.task_run.cancelled", "Cancelled"),
                    "neutral",
                ),
                StatusState(
                    "expired",
                    LocalizedText("durable_timers.task_run.expired", "Expired"),
                    "neutral",
                ),
                StatusState(
                    "refused",
                    LocalizedText("durable_timers.task_run.refused", "Refused"),
                    "negative",
                ),
            ),
        ),
    ),
    version="0.1.0a6",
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
        OUTBOX_KEPT_FAMILIES_V1.name,
    ),
    tenant_requires=(TENANT_SCOPE_CATALOG_V1.name, TENANT_AUDIT_LOG_V1.name),
    platform_requires=(
        PLATFORM_OUTBOX_TYPED_CLAIM_V1.name,
        PLATFORM_AUDIT_LOG_V1.name,
    ),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
    outbox_event_types=(JOB_DUE_EVENT, SIGN_EVENT),
    event_handlers=(
        EventHandlerSpec(
            event_type=SIGN_EVENT,
            name="durable_timers.process_sign",
            handler="dotmac_durable_timers.signs:seen",
        ),
    ),
    # The runner's job wake-ups and its task wake-ups, one type per lane.
    claimed_event_prefixes=("durable_timers.",),
    jobs=(*BUILTIN_JOBS, SIGN_JOB),
    health_sections=(JOBS, PROGRAMS),
    setting_domains=(str(DOMAIN),),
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
                    "list", LocalizedText("durable_timers.page.list", "Background jobs")
                ),
                WebPage("runs", LocalizedText("durable_timers.page.runs", "Job runs")),
            ),
            templates=TemplatePackage(namespace="durable_timers", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
        ),
    ),
    datasets=(RUNS,),
    permissions=[
        # nobody holds these until an administrator gives them
        PermissionSpec(
            "durable_timers.settings.read",
            "Read background job settings.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            "durable_timers.settings.manage",
            "Change background job settings.",
            held_by_nobody=True,
        ),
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
                "Pause and resume a job's scheduling, cancel a run and mark an "
                "unknown outcome checked. Applies to EVERY module's jobs in the "
                "tenant, not only this module's."
            ),
        ),
        PermissionSpec(
            code="durable_timers.jobs.schedule",
            description=(
                "Change how often a job runs, within the range it declares, or "
                "go back to its declared schedule. Applies to EVERY module's "
                "scheduled jobs in the tenant."
            ),
        ),
    ],
    words=(*_AUDIT_WORDS, TITLE, PROGRAMS.title),
    audit_actions=[
        "durable_timers.job.run_now",
        "durable_timers.job.pause",
        "durable_timers.job.resume",
        "durable_timers.job.schedule_change",
        "durable_timers.job.schedule_reset",
        "durable_timers.job.dead_letter",
        "durable_timers.task.cancel",
        "durable_timers.task.outcome_checked",
        "durable_timers.task.repeat",
    ],
)

#: The platform's own jobs, for the operator. An app that has platform jobs
#: composes ``module_with_operator_pages`` instead of ``module`` and names
#: ``durable_timers`` in ``platform_web_modules``. Not part of ``module``: an
#: app without an operator area could not compose it.
OPERATOR_SURFACE = WebSurfaceContribution(
    code="operator",
    facet="platform_admin",
    routers=(operator_router,),
    navigation=(
        WebNavItem(
            code="durable_timers.operator_jobs",
            region="primary",
            label=None,
            route_name="list",
            order=90,
        ),
    ),
    pages=(
        WebPage("list", LocalizedText("durable_timers.page.list", "Background jobs")),
        WebPage("runs", LocalizedText("durable_timers.page.runs", "Job runs")),
    ),
    templates=TemplatePackage(namespace="durable_timers", root=template_dir()),
    supported_ui_contract_versions=frozenset({1}),
    browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
)
module_with_operator_pages = replace(
    module, web_surfaces=(*module.web_surfaces, OPERATOR_SURFACE)
)

__all__ = ["OPERATOR_SURFACE", "module", "module_with_operator_pages"]
