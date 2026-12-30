"""Installable module declaration for the stored-file owner."""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.modules import LinkRef, ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    PLATFORM_AUDIT_LOG_V1,
    RECORD_REMOVAL_V1,
    TENANT_AUDIT_LOG_V1,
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
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

from dotmac_files import record_kinds as _record_kinds
from dotmac_files.access import (
    DOWNLOADED_ACTION,
    RECORD_FILES_POINT,
    SHARED_ACTION,
    RecordFiles,
)
from dotmac_files.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_files.cleanup import CLEANUP_JOBS
from dotmac_files.datasets import FILES, READ
from dotmac_files.health import HEALTH_SECTION
from dotmac_files.keeping import TIMES_COLUMNS, TIMES_LIST
from dotmac_files.kept import CHECK_JOBS
from dotmac_files.lists import (
    CHECKED_AGAIN_ACTION,
    EXPORT,
    FILE_KIND,
    FILE_REMOVAL_POINT,
    LOOK_AFTER,
    LOST_ACTION,
    REMOVE,
    SHARE,
    FileRemoval,
)
from dotmac_files.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_files.own import KEPT_FILES, OWN_FILES, RECEIVED_FILES, STAFF_FILES
from dotmac_files.pictures import (
    GIVEN_ACTION,
    PHOTO_USE,
    REMOVE_RIGHT,
    REMOVED_ACTION,
)
from dotmac_files.restored import PUT_BACK_ACTION
from dotmac_files.service import ORIGINAL_RETAINED_ACTION
from dotmac_files.uses import FILE_USES_POINT, FileUse, declare_use_settings
from dotmac_files.web import router as web_router

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "files.file.original_retained": "Original kept",
        "files.file": "File",
        "files.file.checked_again": "Checked again",
        "files.file.lost": "Said lost",
        "files.file.put_back": "Put back",
        "files.file.downloaded": "Downloaded",
        "files.staff_photo.given": "Photo given",
        "files.staff_photo.removed": "Photo removed",
    }
)

_SETTINGS_TITLE = LocalizedText("files.settings.title", "Files")
_SETTINGS_MANAGE = "files.settings.manage"
_STORAGE = SettingsPageSpec(
    code="files.storage",
    title=_SETTINGS_TITLE,
    group="files",
    fields=(
        SettingsField("files", "storage_provider", "text", section="storage"),
        SettingsField("files", "purge_without_use", "switch", section="storage"),
        *(
            SettingsField("files", f"files.kept_report.{name}", widget, section="kept")
            for name, widget in (
                ("extensions", "list_of_values"),
                ("max_bytes", "number"),
                ("per_record", "number"),
                ("per_hour", "number"),
                ("purge", "switch"),
                ("csv_refuse_formulas", "switch"),
                ("csv_encodings", "list_of_values"),
            )
        ),
        *(
            SettingsField("files", f"files.{use}.{name}", widget, section=section)
            for use, section in (
                ("own_record", "own"),
                ("record", "staff"),
                ("received", "received"),
            )
            for name, widget in (
                ("extensions", "list_of_values"),
                ("max_bytes", "number"),
                ("per_record", "number"),
                ("per_hour", "number"),
                ("purge", "switch"),
            )
        ),
        SettingsField("files", "check_stored_files", "switch", section="check"),
        *(
            SettingsField("files", f"check_{name}", "number", section="check")
            for name in (
                "files_a_day",
                "megabytes_a_day",
                "stop_after",
                "round_days",
                "control_files",
            )
        ),
        SettingsField("files", "staff_photos", "switch", section="photos"),
        SettingsField(
            "files", "files.staff_photo.extensions", "list_of_values", section="photos"
        ),
        SettingsField("files", "files.staff_photo.purge", "switch", section="photos"),
        SettingsField(
            "files", "files.staff_photo.max_bytes", "number", section="photos"
        ),
        SettingsField("files", "staff_photo_max_pixels", "number", section="photos"),
    ),
    sections=(
        SettingsSection(
            "photos", LocalizedText("files.settings.photos", "Staff photos")
        ),
        SettingsSection("storage", LocalizedText("files.settings.storage", "Storage")),
        SettingsSection(
            "check",
            LocalizedText("files.settings.check", "Are the files still there"),
        ),
        SettingsSection(
            "own", LocalizedText("files.settings.own", "Files on own records")
        ),
        SettingsSection(
            "staff",
            LocalizedText("files.settings.staff", "Files staff add to records"),
        ),
        SettingsSection(
            "received",
            LocalizedText("files.settings.received", "Files another application sends"),
        ),
        SettingsSection(
            "kept",
            LocalizedText("files.settings.kept", "Reports kept on records"),
        ),
    ),
    read=_SETTINGS_MANAGE,
    manage=_SETTINGS_MANAGE,
)

module = ModuleManifest(
    links=(
        LinkRef("dotmac_files.connected_link:module", ("files", "integration")),
        LinkRef("dotmac_files.bin:module", ("files", "records")),
    ),
    health_sections=(HEALTH_SECTION,),
    code="files",
    works_with=("integration",),
    stays_on="uploads, exports and the brand are read from it",
    version="0.1.0a8",
    core=False,
    short_code="files",
    migration_prefix="fi",
    migration_branch="files",
    tables=TENANT_TABLES,
    platform_tables=PLATFORM_TABLES,
    # Stored bytes need a tenant to hang a foreign key on and roles to grant to
    # — not an identity estate. Naming the effects instead of kernel revision
    # `0001` is what lets this module install into an assembly that supplies
    # them from its own lineage.
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    # The released fi_0001 root needs the tenant catalogue for every
    # installation, so PLATFORM alone is not a truthful promise. ERP and
    # Academy are named TENANT candidates for the deferred cohort; neither is
    # yet a consumer. The full set preserves a2's atomic catalogue. fi_0002
    # consumes this selection and removes an empty,
    # unselected platform table without rewriting the released root.
    # Declared file uses are tenant settings an administrator changes.
    # A purge that leaves a taken-over original in place is audited.
    tenant_requires=(
        TENANT_SETTINGS_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        RECORD_REMOVAL_V1.name,
    ),
    platform_requires=(PLATFORM_AUDIT_LOG_V1.name,),
    words=_AUDIT_WORDS,
    settings_exempt=(SettingsExempt("wording", "files.words", "words_page"),),
    audit_actions=(
        ORIGINAL_RETAINED_ACTION,
        DOWNLOADED_ACTION,
        SHARED_ACTION,
        GIVEN_ACTION,
        REMOVED_ACTION,
        CHECKED_AGAIN_ACTION,
        LOST_ACTION,
        PUT_BACK_ACTION,
    ),
    contributions=(
        Contribution(
            "integration.capability_contracts", Partner("files", (_ASKED_FOR, {}))
        ),
        Contribution(FILE_USES_POINT, OWN_FILES.use),
        Contribution(FILE_USES_POINT, STAFF_FILES.use),
        Contribution(FILE_USES_POINT, KEPT_FILES.use),
        Contribution(FILE_USES_POINT, RECEIVED_FILES.use),
        Contribution(FILE_USES_POINT, PHOTO_USE),
    ),
    extension_points=(
        ExtensionPoint(
            FILE_USES_POINT,
            FileUse,
            on_install=declare_use_settings,
            installed_too=True,  # a switched-off module's page names them
            asks=(Ask("download_check", when="save", shown="nothing"),),
            names={"download_permission": "right"},
        ),
        ExtensionPoint(
            RECORD_FILES_POINT,
            RecordFiles,
            key="record_type",
            absent=Absence.STILL_ASKED,
            asks=(Ask("may_see", when="save", shown="nothing"),),
            names={"record_type": "files"},
        ),
        ExtensionPoint(
            FILE_REMOVAL_POINT,
            FileRemoval,
            asks=(Ask("run", when="save", shown="nothing", writes=True),),
        ),
    ),
    setting_domains=("files",),
    settings_groups=(SettingsGroup("files", _SETTINGS_TITLE, order=57),),
    settings_pages=(_STORAGE,),
    datasets=(FILES, FILE_KIND.data),
    lists=(FILE_KIND.declared.spec, TIMES_LIST),
    column_catalogues=(FILE_KIND.declared.catalogue, TIMES_COLUMNS),
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(web_router,),
            navigation=(
                WebNavItem(
                    code="files.files",
                    region="primary",
                    label=None,
                    route_name=FILE_KIND.declared.spec.route,
                    order=80,
                ),
                WebNavItem(
                    code=TIMES_LIST.code,
                    region="primary",
                    label=None,
                    route_name=TIMES_LIST.route,
                    order=81,
                ),
            ),
            pages=(
                WebPage(
                    FILE_KIND.declared.spec.route,
                    LocalizedText("files.page.list", "Files"),
                ),
                WebPage(TIMES_LIST.route, TIMES_LIST.title),
                WebPage(
                    "download",
                    LocalizedText("files.page.download", "Download file"),
                ),
                WebPage(
                    "staff_photo", LocalizedText("files.page.photo", "Staff photo")
                ),
                WebPage(
                    "my_staff_photo", LocalizedText("files.page.my_photo", "My photo")
                ),
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    permissions=(
        *_record_kinds.RIGHTS,
        PermissionSpec(
            REMOVE_RIGHT,
            "Take away a staff member's photo.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            _SETTINGS_MANAGE,
            "Choose where new files are stored and whether bytes are deleted.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            READ, "List and export what files are stored", default_roles=("admin",)
        ),
        PermissionSpec(
            EXPORT, "Take the list of files out in a file.", default_roles=("admin",)
        ),
        PermissionSpec(
            REMOVE,
            "Move stored files to the recycle bin.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            LOOK_AFTER,
            "Check stored files again, put one back, or say it is lost.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            SHARE,
            "Let customers or resellers see a record's file.",
            default_roles=("admin",),
        ),
    ),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
    jobs=(*CLEANUP_JOBS, *CHECK_JOBS),
)

__all__ = ["module"]
