"""Template Studio's `ModuleManifest` — the first STATEFUL one (ADR-0006 M1).

Four fields make it stateful, and they must agree exactly with this module's row
in `dotmac_kernel.namespaces.MIGRATION_OWNER_LEDGER`
(`TEMPLATE_STUDIO_MIGRATION_OWNER`) or `NamespaceRegistry.from_manifests` refuses
the composition at boot:

- `short_code="tstudio"` → the derived, read-only schema `mod_tstudio`. There is
  no settable schema attribute; the namespace is never inferred from `code` or
  from any display name, because a namespace that moves is a data-loss event.
- `migration_prefix="ts"` → revision ids `ts_0001_…`, inside
  `alembic_version.version_num`'s 32-char budget.
- `migration_branch="template_studio"` → how an `alembic_version` row is
  attributed to this owner rather than to the kernel or the assembly.
- `tables=(...)` → the composed gate rejects a migration that creates anything
  outside this declaration, and the live-catalog gate checks it in BOTH
  directions after migrations run (a declared table that does not exist is as
  much a defect as an undeclared one that does).

`permissions` and `audit_actions` are declared and OWNED here: `require_permission`
fails the boot on an undeclared code, and `write_audit_event` refuses an
undeclared action at the write. Both are also checked for a real consumer, so a
code declared and never used fails the build rather than rotting.
"""

from __future__ import annotations

from dotmac_kernel.capabilities import CapabilitySpec
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.flags import FeatureFlagSpec
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.own_pages import OWN_PAGE_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_FEATURE_FLAGS_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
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

from dotmac_template_studio import blocked
from dotmac_template_studio import record_kinds as _record_kinds
from dotmac_template_studio import settings as _settings  # registers the spec
from dotmac_template_studio.lists import CATALOGUES, LISTS
from dotmac_template_studio.notice_web import router as notice_router
from dotmac_template_studio.notices import (
    NOTICE_CONTRIBUTIONS,
    NOTICE_EXTENSION_POINTS,
)
from dotmac_template_studio.own_pages import PAGES as OWN_PAGES
from dotmac_template_studio.router import router as api_router
from dotmac_template_studio.rule_effect import RULE_CONTRIBUTIONS
from dotmac_template_studio.text_health import MISSING_TEXTS
from dotmac_template_studio.web import router as web_router
from dotmac_template_studio.web import template_dir

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "template_studio.template.create": "Template added",
        "template_studio.template.update": "Template changed",
        "template_studio.template.delete": "Template deleted",
        "template_studio.version.create": "Version added",
        "template_studio.version.update": "Version changed",
        "template_studio.version.publish": "Version published",
        "template_studio.version.restore": "Version restored",
        "template_studio.version.publish_refused": "Publishing refused",
        "template_studio.version.test_send": "Test sent",
        "template_studio.notice.rule_saved": "Notice rule saved",
        "template_studio.notice.preference_saved": "Notice preference saved",
        "template_studio.notice.sent_again": "Notice sent again",
        "template": "Template",
        "template_version": "Template version",
    }
)

module = ModuleManifest(
    code="template_studio",
    version="0.2.0a6+dev",
    api_routers=[api_router],
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(notice_router, web_router),
            navigation=(
                WebNavItem(
                    code="template_studio.templates",
                    region="primary",
                    label=None,
                    route_name="list",
                    order=40,
                ),
                WebNavItem(
                    code="template_studio.notices",
                    region="primary",
                    label=None,
                    route_name="notices",
                    order=41,
                ),
                WebNavItem(
                    code="template_studio.messages",
                    region="primary",
                    label=None,
                    route_name="messages",
                    order=42,
                ),
                WebNavItem(
                    code="template_studio.my_messages",
                    region="primary",
                    label=None,
                    route_name="my_messages",
                    order=43,
                ),
                WebNavItem(
                    code="template_studio.blocked_addresses",
                    region="primary",
                    label=None,
                    route_name="blocked_addresses",
                    order=44,
                ),
            ),
            pages=(
                WebPage(
                    "list",
                    LocalizedText("template_studio.templates.nav", "Templates"),
                ),
                WebPage(
                    "detail",
                    LocalizedText("template_studio.templates.one", "Template"),
                ),
                WebPage(
                    "messages",
                    LocalizedText("template_studio.page.messages", "Messages"),
                ),
                WebPage(
                    "blocked_addresses",
                    LocalizedText(
                        "template_studio.page.blocked_addresses", "Blocked addresses"
                    ),
                ),
                WebPage(
                    "my_messages",
                    LocalizedText("template_studio.page.my_messages", "My messages"),
                ),
                WebPage(
                    "notices",
                    LocalizedText("template_studio.notices.nav", "Notices"),
                ),
                WebPage(
                    "preferences",
                    LocalizedText("template_studio.preferences_title", "My notices"),
                ),
                WebPage(
                    "notice",
                    LocalizedText("template_studio.notice_title", "Notice"),
                ),
            ),
            templates=TemplatePackage(namespace="template_studio", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
            fragments=("bell",),
        ),
    ),
    lists=(*LISTS, blocked.LIST),
    column_catalogues=(*CATALOGUES, blocked.CATALOGUE),
    # ── D1 database identity ────────────────────────────────────────────────
    short_code="tstudio",
    migration_prefix="ts",
    migration_branch="template_studio",
    tables=(
        "templates",
        "template_versions",
        "notice_rules",
        "notice_opt_outs",
        "notice_messages",
    ),
    # Notice types are declared by the modules that raise them.
    extension_points=(
        *NOTICE_EXTENSION_POINTS,
        # a guard: still asked where the module that answers is switched off
        ExtensionPoint(
            blocked.SCOPE_POINT,
            Partner,
            single=True,
            absent=Absence.STILL_ASKED,
            asks=(
                Ask("rights", when="page", shown="own_right"),
                Ask("within", when="page", shown="own_right"),
            ),
        ),
    ),
    health_sections=(MISSING_TEXTS,),
    contributions=(
        *NOTICE_CONTRIBUTIONS,
        *RULE_CONTRIBUTIONS,
        # where a portal is composed: a customer's messages and own choices
        *(Contribution(OWN_PAGE_POINT, page) for page in OWN_PAGES),
    ),
    works_with=("portal",),
    # Optional maker-checker setting (default OFF; never compulsory).
    setting_domains=(_settings.TEMPLATE_STUDIO_DOMAIN.value,),
    # ── Entitlement ─────────────────────────────────────────────────────────
    # The licensable capability code this module owns. A capability code may
    # never be invented outside its owning module's manifest, so an entitlement
    # grant, a deployment profile or a signed licence may only REFERENCE this.
    # Asked only where something new is made (a template or a version, on the
    # API and on the pages): reading and closing off never ask a licence.
    capabilities=(
        CapabilitySpec(
            code="template_studio.use",
            description="Author, publish and render tenant notification templates.",
            # Bundled in the reference assembly, like custom fields. A product
            # that sells Template Studio as an add-on sets this False and the
            # module's routes 403 until an operator grants the capability —
            # no code change, no branch in a route.
            default_granted=True,
        ),
    ),
    # ── Feature flags ───────────────────────────────────────────────────────
    # A real operational switch, not a demo. Rendering is STRICT by default: a
    # missing variable raises rather than sending a half-substituted message.
    # During an incident — a caller stopped supplying a variable a published
    # template still references — an operator flips this off and messages go
    # out with the placeholder intact instead of failing outright. That is a
    # deliberate, temporary degradation someone chooses; the default stays
    # strict.
    #
    # `operational=True`, so evaluating it emits no exposure event: this is
    # read on every render, and one audit row per outbound message would bury
    # the decisions in traffic.
    feature_flags=(
        FeatureFlagSpec(
            code="template_studio.strict_render",
            value_type=bool,
            default=True,
            description=(
                "Raise on a missing template variable instead of leaving the "
                "placeholder in the rendered output."
            ),
            operational=True,
        ),
    ),
    # ── Authorization ───────────────────────────────────────────────────────
    permissions=[
        *_record_kinds.RIGHTS,
        # The kernel's kind of record, listed here: its two rights are this
        # module's where it is composed.
        PermissionSpec(
            code=blocked.READ,
            description="See which addresses nothing is sent to, and why.",
        ),
        PermissionSpec(
            code=blocked.CHANGE,
            description=(
                "Send to a blocked address again, after a bounce or a block set "
                "by hand, with a reason."
            ),
        ),
        PermissionSpec(
            code="template_studio.templates.read",
            description="List and read the tenant's templates and their versions.",
        ),
        PermissionSpec(
            code="template_studio.templates.manage",
            description="Create templates and author new versions of them.",
        ),
        PermissionSpec(
            code="template_studio.templates.publish",
            description=(
                "Make a version the published one — the revision every caller "
                "renders. Separate from `manage` on purpose: authoring a draft "
                "and changing what customers actually receive are different "
                "decisions, and a deployment may want to bind them to different "
                "roles."
            ),
        ),
        PermissionSpec(
            code="template_studio.templates.render",
            description="Render a template's published version.",
        ),
        PermissionSpec(
            code="template_studio.notices.manage",
            description="Decide how each notice type is sent.",
        ),
        PermissionSpec(
            code="template_studio.notices.preferences",
            description="Choose which notices to get.",
        ),
    ],
    # The trail's vocabulary for this module. Rendering is deliberately absent:
    # it reads state, and one audit row per outbound message would flood the
    # tenant's log with traffic rather than decisions.
    audit_actions=[
        "template_studio.template.create",
        "template_studio.template.update",
        "template_studio.template.delete",
        "template_studio.version.create",
        "template_studio.version.update",
        "template_studio.version.publish",
        "template_studio.version.restore",
        "template_studio.version.publish_refused",
        "template_studio.version.test_send",
        "template_studio.notice.rule_saved",
        "template_studio.notice.preference_saved",
        "template_studio.notice.sent_again",
    ],
    # Deletable: a deployment that authors no templates should not carry the
    # module's surface. Its DATA survives disablement — ADR-0003 is explicit
    # that disabling a module preserves its data.
    core=False,
    # The one setting this module owns has a page in the Settings area.
    settings_pages=(
        SettingsPageSpec(
            code="template_studio.publishing",
            title=LocalizedText("template_studio.page_publishing", "Publishing"),
            group="templates",
            order=10,
            fields=(
                SettingsField(
                    "template_studio",
                    "require_separate_publisher",
                    "switch",
                    shown="common",
                    section="publishing",
                ),
                SettingsField(
                    "template_studio",
                    "group_thousands",
                    "switch",
                    section="formats",
                ),
                SettingsField(
                    "template_studio",
                    "late_event_days",
                    "number",
                    section="late",
                ),
                SettingsField(
                    "template_studio",
                    "no_right_note",
                    "text",
                    section="late",
                ),
            ),
            sections=(
                SettingsSection(
                    "publishing",
                    LocalizedText(
                        "template_studio.section_publishing", "Who publishes"
                    ),
                ),
                SettingsSection(
                    "formats",
                    LocalizedText("template_studio.section_formats", "Formats"),
                ),
                SettingsSection(
                    "late",
                    LocalizedText("template_studio.section_late", "Late messages"),
                ),
            ),
            search=("template", "publish", "second person"),
            read="template_studio.templates.read",
            manage="template_studio.templates.publish",
        ),
    ),
    settings_groups=(
        SettingsGroup(
            "templates",
            LocalizedText("template_studio.group_templates", "Templates"),
            order=80,
        ),
    ),
    settings_exempt=(
        SettingsExempt(
            "wording", "template_studio.notice_message.values", "words_page"
        ),
        SettingsExempt("wording", "template_studio.words", "words_page"),
    ),
    status_vocabularies=(
        StatusVocabularySpec(
            "template_studio.notice_message",
            (
                StatusState(
                    "queued",
                    LocalizedText("template_studio.notice_message.queued", "Queued"),
                    "info",
                ),
                StatusState(
                    "no_address",
                    LocalizedText(
                        "template_studio.notice_message.no_address", "No address"
                    ),
                    "warning",
                ),
                StatusState(
                    "opted_out",
                    LocalizedText(
                        "template_studio.notice_message.opted_out", "Opted out"
                    ),
                    "neutral",
                ),
                StatusState(
                    "sent",
                    LocalizedText("template_studio.notice_message.sent", "Sent"),
                    "positive",
                ),
                StatusState(
                    "stale",
                    LocalizedText("template_studio.notice_message.stale", "Too old"),
                    "warning",
                ),
                StatusState(
                    "withdrawn",
                    LocalizedText(
                        "template_studio.notice_message.withdrawn", "Withdrawn"
                    ),
                    "neutral",
                ),
                StatusState(
                    "no_recipient",
                    LocalizedText(
                        "template_studio.notice_message.no_recipient", "Reached nobody"
                    ),
                    "negative",
                ),
                StatusState(
                    "same_address",
                    LocalizedText(
                        "template_studio.notice_message.same_address", "Same address"
                    ),
                    "neutral",
                ),
                StatusState(
                    "failed",
                    LocalizedText("template_studio.notice_message.failed", "Failed"),
                    "negative",
                ),
            ),
        ),
    ),
    words=(
        *_AUDIT_WORDS,
        LocalizedText("template_studio.module_name", "Templates"),
        LocalizedText("template_studio.page_publishing", "Publishing"),
        LocalizedText("template_studio.section_publishing", "Who publishes"),
        LocalizedText("template_studio.group_templates", "Templates"),
        LocalizedText(
            "template_studio.field_template_studio_require_separate_publisher",
            "A different person publishes",
        ),
        LocalizedText("template_studio.section_formats", "Formats"),
        LocalizedText(
            "template_studio.field_template_studio_group_thousands",
            "Group thousands",
        ),
    ),
    # Needs a tenant catalogue for its foreign keys and roles to grant to —
    # tenant audit storage is required by its audit writer. The assembly binds
    # these effects to provider revisions (ADR-0006 D1 amendment).
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
        TENANT_FEATURE_FLAGS_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
)

__all__ = ["module"]
