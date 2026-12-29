"""Optional-module declaration for document rendering."""

from dataclasses import replace

from dotmac_kernel.contributions import Ask, Contribution, ExtensionPoint, Partner
from dotmac_kernel.history_rights import history_word
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)

from dotmac_document_rendering import record_kinds as _record_kinds
from dotmac_document_rendering import settings as _settings
from dotmac_document_rendering.keeping import KEEPING_POINT, Disposal
from dotmac_document_rendering.models import TENANT_TABLES
from dotmac_document_rendering.past_time import (
    PAST_LIST,
    RELEASE,
    RELEASED,
    TIMES_COLUMNS,
    TIMES_LIST,
)
from dotmac_document_rendering.screens import (
    ACCESS_POINT,
    DOWNLOADED,
    ISSUED_CATALOGUE,
    ISSUED_LIST,
    LETTER_ACCESS,
    READ,
    WRITE_LETTERS,
    IssuedAccess,
    router,
)
from dotmac_document_rendering.wanted import WANTED_POINT, hand_out

_AREA = _settings.DOCUMENT_RENDERING_DOMAIN.value
_READ = "document_rendering.settings.read"
_MANAGE = "document_rendering.settings.manage"


def _words(key: str, text: str) -> LocalizedText:
    return LocalizedText(f"document_rendering.{key}", text)


_WORDS = (
    _words("module_name", "Documents"),
    LocalizedText(DOWNLOADED, "Issued document downloaded"),
    _words("page_pdf", "PDF documents"),
    _words("section_limits", "Limits"),
    _words("page_past_time", "Papers past their keeping time"),
    LocalizedText(RELEASED, "Kept file of an issued document removed"),
    _words("group_documents", "Documents"),
    *(
        _words(f"field_{_AREA}_{spec.key}", spec.label or spec.key)
        for spec in _settings.SPECS
    ),
)

module = ModuleManifest(
    code="document_rendering",
    version="0.1.0a2",
    core=False,
    # The issued-document register only; rendering itself keeps no state.
    short_code="docrender",
    migration_prefix="dr",
    migration_branch="document_rendering",
    tables=TENANT_TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    permissions=(
        *_record_kinds.RIGHTS,
        PermissionSpec(_READ, "Read document settings"),
        PermissionSpec(_MANAGE, "Change document settings"),
        PermissionSpec(READ, "See the list of issued documents"),
        PermissionSpec(WRITE_LETTERS, "Write and see letters", opens=(READ,)),
        PermissionSpec(
            RELEASE,
            "Remove the files of papers past their keeping time",
            default_roles=("admin",),
            sensitive=True,
        ),
    ),
    audit_actions=(DOWNLOADED, RELEASED),
    links=(
        LinkRef(
            "dotmac_document_rendering.files_link:module",
            ("document_rendering", "files"),
        ),
        LinkRef(
            "dotmac_document_rendering.keeping_link:module",
            ("document_rendering", "records", "files"),
        ),
    ),
    extension_points=(
        ExtensionPoint(
            ACCESS_POINT,
            IssuedAccess,
            asks=(Ask("visible", when="page", shown="own_right"),),
            names={"right": "right"},
        ),
        # each module is handed the store once, at start; nothing is shown
        ExtensionPoint(
            WANTED_POINT, Partner, on_install=hand_out, asks=(), shown="nothing"
        ),
        ExtensionPoint(
            KEEPING_POINT,
            Disposal,
            asks=(
                Ask("ready", when="save", shown="nothing"),
                # what became of a paper of this list, under the list's right
                Ask(
                    "released",
                    when="save",
                    shown="asker:document_rendering.issued_document",
                ),
                Ask("held", when="save", shown="nothing"),
                Ask("release", when="save", writes=True, shown="nothing"),
            ),
        ),
    ),
    contributions=(Contribution(ACCESS_POINT, LETTER_ACCESS),),
    lists=(ISSUED_LIST, PAST_LIST, TIMES_LIST),
    column_catalogues=(ISSUED_CATALOGUE, TIMES_COLUMNS),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(router,),
            navigation=(
                WebNavItem(
                    code="document_rendering.issued",
                    region="primary",
                    label=None,
                    route_name="issued_documents",
                    order=70,
                ),
                WebNavItem(
                    code="document_rendering.past_time",
                    region="primary",
                    label=None,
                    route_name="papers_past_time",
                    order=71,
                ),
                WebNavItem(
                    code="document_rendering.keeping_times",
                    region="primary",
                    label=None,
                    route_name="paper_keeping_times",
                    order=72,
                ),
            ),
            pages=(
                WebPage(
                    "issued_documents",
                    _words("page_issued", "Issued documents"),
                ),
                WebPage(
                    "papers_past_time",
                    _words("page_past_time", "Papers past their keeping time"),
                ),
                WebPage("paper_keeping_times", TIMES_LIST.title),
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    setting_domains=(_AREA,),
    settings_pages=(
        SettingsPageSpec(
            code="document_rendering.pdf",
            title=_words("page_pdf", "PDF documents"),
            group="documents",
            order=10,
            fields=tuple(
                SettingsField(_AREA, spec.key, "number", section="limits")
                for spec in _settings.SPECS
            ),
            sections=(SettingsSection("limits", _words("section_limits", "Limits")),),
            search=("pdf", "document", "logo"),
            read=_READ,
            manage=_MANAGE,
        ),
    ),
    settings_groups=(
        SettingsGroup("documents", _words("group_documents", "Documents"), order=85),
    ),
    words=_WORDS,
)

#: For a process that serves no pages.
module_without_screens = replace(
    module, web_surfaces=(), lists=(), column_catalogues=()
)

__all__ = ["module", "module_without_screens"]

# the words this module's history lines are written under, and their records
history_word("document_rendering.issued_document", "issued_document")
