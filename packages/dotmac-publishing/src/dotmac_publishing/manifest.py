"""Tenant-only module declaration for the publication lifecycle owner."""

from dotmac_kernel.contributions import Ask, Contribution, ExtensionPoint, Partner
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import JobSpec
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import LocalizedText as T

from dotmac_publishing import details as _details  # noqa: F401
from dotmac_publishing import record_kinds as _record_kinds
from dotmac_publishing.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_publishing.connection_uses import HOLDS_CONNECTIONS
from dotmac_publishing.models import TENANT_TABLES
from dotmac_publishing.page import RELEASE, SOURCES_POINT, TARGETS_POINT, wire
from dotmac_publishing.settings import HOURS_TO_WAIT
from dotmac_publishing.waiting import NOTICE, SCREEN_TEXT, SENDS, TEXT

_TITLE = T("publishing.settings", "Publishing")

module = module_manifest(
    RELEASE,
    permissions=_record_kinds.RIGHTS,
    code="publishing",
    version="0.1.0a1",
    core=False,
    short_code="publishing",
    migration_prefix="pb",
    migration_branch="publishing",
    works_with=("content", "integration", "staff_workspace", "template_studio"),
    contributions=(
        Contribution(
            "integration.capability_contracts",
            Partner("publishing", (_ASKED_FOR, {})),
        ),
        Contribution("integration.connection_uses", HOLDS_CONNECTIONS),
        Contribution(WORK_POINT, SENDS),
        Contribution(NOTICE_DECLARATIONS_POINT, NOTICE),
        Contribution(MESSAGE_TEXTS_POINT, TEXT),
        Contribution(MESSAGE_TEXTS_POINT, SCREEN_TEXT),
    ),
    tables=TENANT_TABLES,
    platform_tables=(),
    outbox_event_types=("publishing.dispatch.v1",),
    extension_points=(
        ExtensionPoint(
            SOURCES_POINT,
            Partner,
            asks=(
                Ask("offered", when="page"),
                Ask("snapshot", when="save"),
                Ask("still", when="save"),
            ),
        ),
        ExtensionPoint(
            TARGETS_POINT,
            Partner,
            asks=(
                Ask("offered", when="page"),
                Ask("waits_for_person", when="save"),
                Ask("close", when="save", writes=True),
                Ask("take_back", when="save", writes=True),
                Ask("going", when="save"),
            ),
        ),
    ),
    setting_domains=("publishing",),
    settings_groups=(SettingsGroup("publishing", _TITLE, order=62),),
    settings_pages=(
        SettingsPageSpec(
            code="publishing.waiting",
            title=_TITLE,
            group="publishing",
            fields=(
                SettingsField(
                    "publishing",
                    HOURS_TO_WAIT.key,
                    "number",
                    section="waiting",
                    manage="publishing.release.change",
                ),
            ),
            sections=(SettingsSection("waiting", _TITLE),),
            read="publishing.release.change",
            manage="publishing.release.change",
        ),
    ),
    jobs=(
        JobSpec(
            code="publishing.send_due",
            handler="dotmac_publishing.page:send_job",
            plane="tenant",
            interval_seconds=60,
            max_interval_seconds=300,
            description="Hand publications that are due to the sending road.",
        ),
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
)

wire(module)

__all__ = ["module"]
