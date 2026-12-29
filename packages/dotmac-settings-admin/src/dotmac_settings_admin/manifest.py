"""Settings-admin's `ModuleManifest` (module contract 2), STATELESS.

No `short_code`, `migration_*` or `tables`: this module owns no schema. It
administers the kernel's `domain_settings` / `domain_setting_history` rows and
writes kernel audit events, so it needs no migration-namespace allocation.

It declares and owns: the staff surface (`staff` on `staff_admin`), three
permissions, the audit vocabulary, and the setting domains `branding`,
`display`, `organisation` and `settings_admin` (see `specs`).
"""

from __future__ import annotations

from dotmac_kernel import phone_numbers as _phone  # noqa: F401  (its settings)
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.status_vocabulary import StatusState, StatusVocabularySpec
from dotmac_kernel.web_surfaces import (
    SETTINGS_PAGE_READS,
    BrowserCapabilityRequirement,
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

from dotmac_settings_admin import specs as _specs  # registers the specs
from dotmac_settings_admin.router import router as api_router
from dotmac_settings_admin.service import AUDIT_ACTIONS
from dotmac_settings_admin.web import router as web_router
from dotmac_settings_admin.web import template_dir
from dotmac_settings_admin.workspace_web import frame_context
from dotmac_settings_admin.workspace_web import router as workspace_router
from dotmac_settings_admin.workspace_words import WORDS, default_words, word_id

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "settings_admin.setting.update": "Setting changed",
        "settings_admin.setting.clear": "Setting cleared",
        "settings_admin.setting.restore": "Setting restored",
        "settings_admin.import.apply": "Settings imported",
        "settings_admin.proposal.create": "Change proposed",
        "settings_admin.proposal.approve": "Proposal approved",
        "settings_admin.proposal.reject": "Proposal rejected",
        "setting": "Setting",
    }
)


module = ModuleManifest(
    code="settings_admin",
    stays_on="the settings pages",
    # No page, with the reason. The retired Branding and Organisation values are
    # kept (nothing deletes them) and shown read-only by the export; the Brand
    # profile pages are the one way to change the brand and organisation now.
    settings_workspace=frame_context,
    settings_exempt=(
        SettingsExempt("wording", "settings_admin.import_entry.values", "words_page"),
        SettingsExempt("wording", "settings_admin.words", "words_page"),
        SettingsExempt("settings_admin", "pending_changes", "system"),
        SettingsExempt("map", "file_directory", "system"),
        *(
            SettingsExempt("organisation", key, "system")
            for key in (
                "legal_name",
                "trading_name",
                "registered_address",
                "country_code",
                "contact_email",
                "contact_phone",
            )
        ),
    ),
    version="0.1.0a1",
    # Stateless: reads and writes the kernel's settings tables at request time.
    # The settings tables, and the flags a page's condition may read.
    runtime_requires=("tenant_settings.v1", "tenant_feature_flags.v1"),
    api_routers=[api_router],
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(web_router, workspace_router),
            pages=tuple(
                WebPage(route, LocalizedText(word_id(word), default_words()[word]))
                for route, word in (
                    ("index", "title"),
                    ("page", "title_page"),
                    ("field_history", "history_title"),
                    ("proposals", "setting_approvals"),
                    ("words", "tool_words"),
                )
            ),
            navigation=(
                WebNavItem(
                    code="settings_admin.settings",
                    region="primary",
                    label=None,
                    route_name="index",
                    order=90,
                    # Anyone who may read at least one settings page sees the entry.
                    required_any_permissions=(
                        "settings_admin.read",
                        SETTINGS_PAGE_READS,
                    ),
                ),
            ),
            templates=TemplatePackage(namespace="settings_admin", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
            browser_capabilities=(BrowserCapabilityRequirement("htmx", 2),),
        ),
    ),
    setting_domains=_specs.OWNED_DOMAINS,
    permissions=[
        PermissionSpec(
            code="settings_admin.read",
            description="View declared settings, their history, flags and exports.",
        ),
        PermissionSpec(
            code="settings_admin.manage",
            description=(
                "Change, clear, restore and import settings. Every change needs a "
                "reason and is audited."
            ),
            sensitive=True,
        ),
        PermissionSpec(
            code="settings_admin.approve",
            description=(
                "Apply or reject any proposed change of a setting, whoever's page "
                "it is on, when the optional maker-checker is on; also lets the "
                "holder write directly, while it is on, the settings they may "
                "change."
            ),
            sensitive=True,
        ),
    ],
    settings_pages=(
        SettingsPageSpec(
            code="settings.regional",
            title=LocalizedText(word_id("page_regional"), "Time and formats"),
            group="regional",
            order=10,
            fields=(
                SettingsField(
                    "display",
                    "timezone",
                    "searchable_choice",
                    shown="common",
                    section="time",
                ),
                SettingsField(
                    "display",
                    "currency",
                    "searchable_choice",
                    shown="common",
                    section="formats",
                ),
                SettingsField(
                    "display",
                    "country",
                    "text",
                    shown="common",
                    section="formats",
                ),
                SettingsField(
                    "display",
                    "date_format",
                    "choice",
                    shown="common",
                    section="formats",
                ),
                SettingsField(
                    "display",
                    "datetime_format",
                    "choice",
                    shown="common",
                    section="formats",
                ),
            ),
            sections=(
                SettingsSection("time", LocalizedText(word_id("section_time"), "Time")),
                SettingsSection(
                    "formats", LocalizedText(word_id("section_formats"), "Formats")
                ),
            ),
            search=("time zone", "date", "format", "clock"),
            read="settings_admin.read",
            manage="settings_admin.manage",
        ),
        SettingsPageSpec(
            code="settings.map",
            title=LocalizedText(word_id("page_map"), "Maps"),
            group="regional",
            order=30,
            fields=(
                SettingsField(
                    "map",
                    "background_address",
                    "text",
                    shown="common",
                    section="background",
                ),
                SettingsField(
                    "map",
                    "background_credit",
                    "text",
                    shown="common",
                    section="background",
                ),
                SettingsField(
                    "map",
                    "show_points",
                    "switch",
                    shown="common",
                    section="look",
                ),
                SettingsField(
                    "map",
                    "show_lines",
                    "switch",
                    shown="common",
                    section="look",
                ),
                SettingsField(
                    "map",
                    "show_areas",
                    "switch",
                    shown="common",
                    section="look",
                ),
                SettingsField(
                    "map",
                    "colour_neutral",
                    "colour",
                    shown="common",
                    section="look",
                ),
                SettingsField(
                    "map",
                    "colour_info",
                    "colour",
                    shown="common",
                    section="look",
                ),
                SettingsField(
                    "map",
                    "colour_positive",
                    "colour",
                    shown="common",
                    section="look",
                ),
                SettingsField(
                    "map",
                    "colour_warning",
                    "colour",
                    shown="common",
                    section="look",
                ),
                SettingsField(
                    "map",
                    "colour_negative",
                    "colour",
                    shown="common",
                    section="look",
                ),
                SettingsField(
                    "map",
                    "start_latitude",
                    "text",
                    shown="common",
                    section="view",
                ),
                SettingsField(
                    "map",
                    "start_longitude",
                    "text",
                    shown="common",
                    section="view",
                ),
                SettingsField(
                    "map",
                    "start_zoom",
                    "number",
                    shown="common",
                    section="view",
                ),
                SettingsField(
                    "map",
                    "refresh_seconds",
                    "number",
                    shown="common",
                    section="view",
                ),
                SettingsField(
                    "map",
                    "stop_minutes",
                    "number",
                    shown="common",
                    section="playback",
                ),
                SettingsField(
                    "map",
                    "gap_minutes",
                    "number",
                    shown="common",
                    section="playback",
                ),
                SettingsField(
                    "map",
                    "stop_radius_metres",
                    "number",
                    shown="common",
                    section="playback",
                ),
            ),
            sections=(
                SettingsSection(
                    "background",
                    LocalizedText(word_id("section_background"), "Background"),
                ),
                SettingsSection(
                    "look",
                    LocalizedText(word_id("section_look"), "Layers and colours"),
                ),
                SettingsSection(
                    "view",
                    LocalizedText(word_id("section_view"), "Start and refresh"),
                ),
                SettingsSection(
                    "playback",
                    LocalizedText(word_id("section_playback"), "Day playback"),
                ),
            ),
            search=("map", "tiles", "background", "playback", "colour"),
            read="settings_admin.read",
            manage="settings_admin.manage",
        ),
        SettingsPageSpec(
            code="settings.lists",
            title=LocalizedText(word_id("page_lists"), "Lists and exports"),
            group="lists_exports",
            order=20,
            fields=(
                SettingsField(
                    "lists", "bulk_cap", "number", shown="common", section="limits"
                ),
                SettingsField("lists", "bulk_booking_cap", "number", section="limits"),
                SettingsField("lists", "bulk_each_cap", "number", section="limits"),
                SettingsField(
                    "lists",
                    "bulk_token_ttl_seconds",
                    "number",
                    shown="common",
                    section="limits",
                ),
                SettingsField(
                    "lists",
                    "export_row_limit",
                    "number",
                    shown="common",
                    section="limits",
                ),
                SettingsField(
                    "audit",
                    "bulk_row_limit",
                    "number",
                    shown="common",
                    section="limits",
                ),
                SettingsField(
                    "lists",
                    "change_reason_required",
                    "switch",
                    shown="common",
                    section="actions",
                ),
                SettingsField(
                    "lists",
                    "help_limit_per_minute",
                    "number",
                    shown="common",
                    section="actions",
                ),
                SettingsField(
                    "lists",
                    "request_key_hours",
                    "number",
                    shown="common",
                    section="actions",
                ),
            ),
            sections=(
                SettingsSection(
                    "limits", LocalizedText(word_id("section_limits"), "Limits")
                ),
                SettingsSection(
                    "actions", LocalizedText(word_id("section_actions"), "Actions")
                ),
            ),
            search=("bulk", "export", "rows", "limit", "reason"),
            read="settings_admin.read",
            manage="settings_admin.manage",
        ),
        SettingsPageSpec(
            code="settings.phone",
            title=LocalizedText(word_id("page_phone"), "Phone numbers"),
            group="regional",
            order=30,
            fields=(
                SettingsField(
                    "phone",
                    "country_code",
                    "text",
                    shown="common",
                    section="numbers",
                ),
                SettingsField(
                    "phone",
                    "trunk_prefix",
                    "text",
                    shown="common",
                    section="numbers",
                ),
            ),
            sections=(
                SettingsSection(
                    "numbers", LocalizedText(word_id("section_numbers"), "Numbers")
                ),
            ),
            search=("phone", "country code", "trunk"),
            read="settings_admin.read",
            manage="settings_admin.manage",
        ),
        SettingsPageSpec(
            code="settings.approval",
            title=LocalizedText(word_id("page_policy"), "Approval of changes"),
            group="settings_policy",
            order=10,
            fields=(
                SettingsField(
                    "settings_admin",
                    "maker_checker",
                    "switch",
                    shown="common",
                    section="approval",
                ),
            ),
            sections=(
                SettingsSection(
                    "approval",
                    LocalizedText(word_id("section_approval"), "Second person"),
                ),
            ),
            search=("approve", "second person", "maker", "checker"),
            read="settings_admin.read",
            manage="settings_admin.manage",
        ),
    ),
    settings_groups=(
        SettingsGroup(
            "regional", LocalizedText(word_id("group_regional"), "Regional"), order=30
        ),
        SettingsGroup(
            "settings_policy",
            LocalizedText(word_id("group_policy"), "Approval"),
            order=40,
        ),
        SettingsGroup(
            "lists_exports",
            LocalizedText(word_id("group_lists"), "Lists"),
            order=50,
        ),
    ),
    status_vocabularies=(
        StatusVocabularySpec(
            "settings_admin.import_entry",
            (
                StatusState(
                    "change",
                    LocalizedText("settings_admin.import_entry.change", "Will change"),
                    "info",
                ),
                StatusState(
                    "unchanged",
                    LocalizedText("settings_admin.import_entry.unchanged", "Unchanged"),
                    "neutral",
                ),
                StatusState(
                    "refused",
                    LocalizedText("settings_admin.import_entry.refused", "Refused"),
                    "negative",
                ),
            ),
        ),
    ),
    words=(*WORDS, *_AUDIT_WORDS),
    audit_actions=list(AUDIT_ACTIONS),
    core=False,
)

__all__ = ["module"]
