"""Tenant-only module declaration for managed records."""

from dataclasses import replace

from dotmac_kernel.contributions import (
    Absence,
    Contribution,
    ExtensionPoint,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.keeping_times import register_hold
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    RECORD_REMOVAL_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_RECORD_FILES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

from dotmac_records import comments, company_needs, holds, own_fields
from dotmac_records import details as _details  # noqa: F401
from dotmac_records import record_kinds as _record_kinds
from dotmac_records.bin import (
    AUDIT_ACTIONS,
    RECORD_TYPES,
    REFERENCE_POINT,
    RecordReference,
)
from dotmac_records.fields_web import router as fields_router
from dotmac_records.mentions import MENTIONS
from dotmac_records.mentions import OWN as MENTIONS_OWN
from dotmac_records.models import TABLES, LegalHoldCase
from dotmac_records.needs_web import router as needs_router
from dotmac_records.service import holds_over
from dotmac_records.web import router as web_router
from dotmac_records.web import template_dir

# asked before anything with a keeping time is removed, also while switched off
register_hold(holds_over)

#: What the change history calls this module's entries.
_AUDIT_WORDS = audit_words(
    {
        "records.bin.delete": "Moved to the recycle bin",
        "records.bin.restore": "Restored",
        "records.bin.remove": "Removed for good",
        "records.bin.settings_changed": "Recycle bin settings changed",
        "records.bin": "Recycle bin",
        "records.comment.hidden": "Comment no longer shown outside",
        "records.comment.mark_withdrawn": "Comment withdrawn from a viewer",
        "records.comment": "Comment",
        "records.field.defined": "Field made or changed",
        "records.field.value": "Further field changed",
        "records.list.changed": "Pick list changed",
        "records.need.changed": "Needed field changed",
        "records.need": "Needed field",
        "records.field": "Field",
        "records.list": "Pick list",
    }
)

_COMMENTS_TITLE = LocalizedText("records.settings.comments", "Comments")
_COMMENTS = SettingsPageSpec(
    code="records.comments",
    title=_COMMENTS_TITLE,
    group="record_comments",
    fields=(
        SettingsField("records", "comments_off", "text", section="comments"),
        SettingsField("records", "comment_edit_minutes", "number", section="comments"),
    ),
    sections=(SettingsSection("comments", _COMMENTS_TITLE),),
    read="records.comments.configure",
    manage="records.comments.configure",
)

_FIELDS_TITLE = LocalizedText("records.settings.fields", "Fields and lists")
_FIELDS = SettingsPageSpec(
    code="records.fields",
    title=_FIELDS_TITLE,
    group="record_comments",
    route="fields",
    read=own_fields.CONFIGURE_FIELDS,
    manage=own_fields.CONFIGURE_FIELDS,
)
_NEEDS_TITLE = LocalizedText("records.settings.needs", "Needed fields")
_NEEDS = SettingsPageSpec(
    code="records.needs",
    title=_NEEDS_TITLE,
    group="record_comments",
    route="needs",
    read=company_needs.CONFIGURE_NEEDS,
    manage=company_needs.CONFIGURE_NEEDS,
)
_HOLDS_TITLE = LocalizedText("records.settings.holds", "Legal holds")
_HOLDS = SettingsPageSpec(
    code="records.holds",
    title=_HOLDS_TITLE,
    group="record_comments",
    fields=(SettingsField("records", "hold_review_days", "number", section="holds"),),
    sections=(SettingsSection("holds", _HOLDS_TITLE),),
    read=holds.PLACE,
    manage=holds.PLACE,
)

module = module_manifest(
    resource(
        LegalHoldCase,
        changes=False,
        actions=holds.ACTIONS,
        asks_rights=holds.asked_rights,
        computed=(computed("stops", "Stops", holds.stops_column),),
    ),
    code="records",
    stays_on="deleted records wait in its recycle bin",
    settings_exempt=(SettingsExempt("wording", "records.words", "words_page"),),
    version="0.1.0a2",
    contract_version=2,
    core=False,
    short_code="records",
    migration_prefix="re",
    migration_branch="records",
    tables=TABLES,
    works_with=("staff_workspace",),
    contributions=(Contribution(WORK_POINT, MENTIONS),),
    setting_domains=(str(comments.SETTINGS_DOMAIN),),
    settings_groups=(SettingsGroup("record_comments", _COMMENTS_TITLE, order=58),),
    settings_pages=(_COMMENTS, _FIELDS, _NEEDS, _HOLDS),
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    tenant_requires=(
        TENANT_AUDIT_LOG_V1.name,
        RECORD_REMOVAL_V1.name,
        TENANT_RECORD_FILES_V1.name,
    ),
    extension_points=(
        RECORD_TYPES,
        ExtensionPoint(
            REFERENCE_POINT,
            RecordReference,
            absent=Absence.STILL_ASKED,
            names={"record_type": "record"},
        ),
    ),
    jobs=(
        JobSpec(
            code="bin_remove_due",
            handler="dotmac_records.bin_tasks:remove_due_job",
            plane=ModulePlane.TENANT,
            interval_seconds=86_400,
            description="Remove what has had its days in the recycle bin.",
            # one save per entry: a legal hold goes in between two of them
            mode="own_session",
            # stopped halfway, the next day goes on: a retry would start its
            # limit again
            max_attempts=1,
            pausable=False,
        ),
    ),
    permissions=[
        *_record_kinds.RIGHTS,
        *holds.RIGHTS,
        PermissionSpec(
            MENTIONS_OWN,
            "See where you were named.",
            default_roles=("admin", "staff"),
        ),
        PermissionSpec(
            own_fields.CONFIGURE_FIELDS,
            "Make fields and pick lists.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            company_needs.CONFIGURE_NEEDS,
            "Make fields of records needed.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            own_fields.CHANGE_VALUES,
            "Change the values of pick lists.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "records.comments.configure",
            "Change which records take comments.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "records.bin.delete",
            "Move records to the recycle bin.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "records.bin.read",
            "See the recycle bin.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "records.bin.restore",
            "Restore from the recycle bin.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            "records.bin.remove_now",
            "Remove from the bin for good.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            "records.bin.configure",
            "Change recycle bin settings.",
            default_roles=("admin",),
        ),
    ],
    audit_actions=[
        *AUDIT_ACTIONS,
        comments.HIDDEN_ACTION,
        comments.WITHDRAWN_ACTION,
        *own_fields.AUDIT_ACTIONS,
        *company_needs.AUDIT_ACTIONS,
    ],
    web_surfaces=(
        WebSurfaceContribution(
            code="staff",
            facet="staff_admin",
            routers=(web_router, fields_router, needs_router),
            navigation=(
                WebNavItem(
                    code="records.bin",
                    region="primary",
                    label=None,
                    route_name="list",
                    order=95,
                ),
            ),
            pages=(
                WebPage("list", LocalizedText("records.page.bin", "Recycle bin")),
                WebPage(
                    "fields",
                    LocalizedText("records.page.fields", "Fields and lists"),
                ),
                WebPage("field_kind", LocalizedText("records.page.kind", "Fields")),
                WebPage("field_list", LocalizedText("records.page.values", "List")),
                WebPage("needs", LocalizedText("records.page.needs", "Needed fields")),
                WebPage(
                    "needs_kind",
                    LocalizedText("records.page.needs_kind", "Needed fields of a kind"),
                ),
                WebPage(
                    "remove_form", LocalizedText("records.page.remove", "Remove now")
                ),
                WebPage(
                    "settings",
                    LocalizedText("records.page.settings", "Recycle bin settings"),
                ),
            ),
            templates=TemplatePackage(namespace="records", root=template_dir()),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    words=(
        *_AUDIT_WORDS,
        LocalizedText("records.page.bin", "Recycle bin"),
        LocalizedText("records.page.fields", "Fields and lists"),
        LocalizedText("records.page.kind", "Fields"),
        LocalizedText("records.page.values", "List"),
        LocalizedText("records.page.remove", "Remove now"),
        LocalizedText("records.page.settings", "Recycle bin settings"),
        holds.ABOUT_HELP,
    ),
)

# the holds' own pages join the module's one staff surface
_made, _own = (
    next(s for s in module.web_surfaces if s.code == "staff" and bool(s.templates) is t)
    for t in (False, True)
)
module = replace(
    module,
    web_surfaces=(
        *(s for s in module.web_surfaces if s is not _made and s is not _own),
        replace(
            _own,
            routers=(*_own.routers, *_made.routers),
            pages=(*_own.pages, *_made.pages),
            navigation=(*_own.navigation, *_made.navigation),
        ),
    ),
)

__all__ = ["module"]
