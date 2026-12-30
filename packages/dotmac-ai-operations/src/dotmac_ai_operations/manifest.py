"""Installable declaration for tenant AI Operations.

Its own tables hang on no other module's: the assistant reads other records only
through their declared data and actions (`tools`)."""

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import TaskSpec
from dotmac_kernel.lists import ListContext
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.records import RecordButton
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.web_surfaces import (
    BrowserCapabilityRequirement,
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)

from dotmac_ai_operations import assistant_settings as settings
from dotmac_ai_operations import details as _details  # noqa: F401
from dotmac_ai_operations import record_kinds as _record_kinds
from dotmac_ai_operations import tools
from dotmac_ai_operations.assistant import TurnArgs
from dotmac_ai_operations.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_ai_operations.models import TENANT_TABLES
from dotmac_ai_operations.web import SETTINGS_READ, USE, router, template_dir

_PAGE = LocalizedText("ai_operations.page.ask", "Assistant")
_QUESTION = LocalizedText("ai_operations.page.question", "Question")
_SETTINGS = LocalizedText("ai_operations.settings", "Assistant")
_SETTINGS_MANAGE = "ai_operations.settings.manage"

_SENT = LocalizedText("ai_operations.page.released", "What the assistant sends")
_SUMMARISE = LocalizedText("ai_operations.button.summary", "Summarise")
_REPLY = LocalizedText("ai_operations.button.reply", "Propose a reply")


def _offered(ctx: ListContext, list_code: str, record_id: str) -> bool:
    """A record page shows the buttons only for data released to the chosen
    connection, with the assistant on. The page already read the record."""
    db, tenant_id = ctx.db, ctx.tenant_id
    if not resolve(db, settings.ENABLED, tenant_id=tenant_id):
        return False
    offered = tools.sharable(
        resolve(db, settings.RELEASED, tenant_id=tenant_id),
        resolve(db, settings.CONNECTION, tenant_id=tenant_id),
    )
    return any(data.code == list_code for data in offered)


def _button(key: str, word: LocalizedText) -> RecordButton:
    return RecordButton(
        key,
        word,
        "*",  # every record page: no module is named
        route="ask",
        permission=USE,
        query={"use": key},
        when=_offered,
    )


module = module_manifest(
    code="ai_operations",
    contributions=(
        Contribution(
            "integration.capability_contracts",
            Partner("ai_operations", (_ASKED_FOR, {})),
        ),
    ),
    version="0.1.0a3",
    core=False,
    short_code="aiops",
    migration_prefix="ao",
    migration_branch="ai_operations",
    tables=TENANT_TABLES,
    platform_tables=(),
    dependencies=("durable_timers",),
    works_with=("integration",),
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    permissions=(
        *_record_kinds.RIGHTS,
        PermissionSpec(
            code=USE,
            description="Ask the assistant; it reads only what the asker may read.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=SETTINGS_READ,
            description="See the assistant's settings.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=_SETTINGS_MANAGE,
            description="Switch the assistant on and say what it may read.",
            default_roles=("admin",),
        ),
    ),
    setting_domains=(str(settings.DOMAIN),),
    # the page's group, declared here too: integration need not be installed
    # (its own words, so a company's renaming holds either way)
    settings_groups=(
        SettingsGroup(
            "integrations",
            LocalizedText("integration.group_integrations", "Integrations"),
            order=85,
        ),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="ai_operations.assistant",
            title=_SETTINGS,
            group="integrations",
            sections=(SettingsSection("assistant", _SETTINGS),),
            fields=tuple(
                SettingsField(str(spec.domain), spec.key, widget, section="assistant")
                for spec, widget in (
                    (settings.ENABLED, "switch"),
                    (settings.CONNECTION, "text"),
                    (settings.RELEASED, "text"),
                    (settings.RELEASED_FREE_TEXT, "text"),
                    (settings.PERSON_MONTHLY, "number"),
                    (settings.MONTHLY, "number"),
                )
            ),
            read=SETTINGS_READ,
            manage=_SETTINGS_MANAGE,
        ),
    ),
    tasks=(
        TaskSpec(
            code="turn",
            handler="dotmac_ai_operations.assistant:turn",
            args_model=TurnArgs,
            mode="own_session",
            lane="outside",
            max_attempts=1,
            soft_limit_seconds=120,
            hard_limit_seconds=150,
            safe_to_repeat=False,  # a second send is paid twice
            description="Ask the model for one turn of a question.",
        ),
    ),
    web_surfaces=(
        WebSurfaceContribution(
            # "staff" is the surface its records' pages are drawn on
            code="assistant",
            facet="staff_admin",
            routers=(router,),
            navigation=(
                WebNavItem(
                    code="ai_operations.ask",
                    region="primary",
                    label=None,
                    route_name="ask",
                    order=85,
                ),
            ),
            pages=(
                WebPage("ask", _PAGE),
                WebPage("question", _QUESTION),
                WebPage("released", _SENT),
            ),
            templates=TemplatePackage(namespace="ai_operations", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
        ),
    ),
    record_buttons=(_button("summary", _SUMMARISE), _button("reply", _REPLY)),
    words=(_PAGE, _QUESTION, _SETTINGS, _SENT, _SUMMARISE, _REPLY),
)
__all__ = ["module"]
