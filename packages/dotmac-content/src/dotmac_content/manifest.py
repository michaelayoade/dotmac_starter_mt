"""Tenant-only module declaration for the editorial content owner."""

from dotmac_kernel.contributions import Absence, Ask, ExtensionPoint, Partner
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.records import RecordButton, RelationSpec
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import audit_words

from dotmac_content.approval import APPROVAL_POINT
from dotmac_content.calendar import SURFACE
from dotmac_content.models import TENANT_TABLES
from dotmac_content.screens import (
    CHANGE,
    PLAN,
    PLAN_CHANGE,
    PLAN_READ,
    POST,
    POST_TEXT,
    READ,
)
from dotmac_content.settings import POST_APPROVAL
from dotmac_content.wiring import wire

_TITLE = T("content.settings", "Posts")
_POSTS = POST.kind.declared.spec.code  # type: ignore[attr-defined]
_TEXTS = POST_TEXT.kind.declared.spec.code  # type: ignore[attr-defined]

module = module_manifest(
    POST,
    POST_TEXT,
    PLAN,
    code="content",
    version="0.1.0a1",
    core=False,
    short_code="content",
    migration_prefix="ct",
    migration_branch="content",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
    ),
    works_with=("campaigns", "publishing"),
    # the "ask for approval" button (wiring)
    audit_actions=("content.post.ask_approval",),
    words=audit_words({"content.post.ask_approval": "Approval asked for a post"}),
    links=(
        LinkRef("dotmac_content.approval_link:module", ("content", "approvals")),
        LinkRef("dotmac_content.publishing_link:module", ("content", "publishing")),
    ),
    extension_points=(
        # who asks and checks an approval; with the setting on and nobody, refused
        ExtensionPoint(
            APPROVAL_POINT,
            Partner,
            single=True,
            absent=Absence.REFUSED,
            asks=(
                Ask("ask", when="save", writes=True, shown="nothing"),
                # uses the approval: it is spent in the asker's save
                Ask("clear", when="save", writes=True, shown="nothing"),
            ),
        ),
    ),
    setting_domains=("content",),
    settings_groups=(SettingsGroup("content", _TITLE, order=61),),
    settings_pages=(
        SettingsPageSpec(
            code="content.approval",
            title=_TITLE,
            group="content",
            fields=(
                SettingsField(
                    "content",
                    POST_APPROVAL.key,
                    "switch",
                    section="approval",
                    manage="content.approval.configure",
                ),
            ),
            sections=(SettingsSection("approval", _TITLE),),
            read=CHANGE,
            manage=CHANGE,
        ),
    ),
    web_surfaces=(SURFACE,),
    relations=(
        RelationSpec(
            key="posts",
            label=T("content.relation.posts", "Posts"),
            of="marketing_campaign",
            list_code=_POSTS,
            filter="campaign_id",
        ),
        RelationSpec(
            key="post_texts",
            label=T("content.relation.texts", "Channel texts"),
            of="post",
            list_code=_TEXTS,
            filter="content_item_id",
        ),
    ),
    record_buttons=(
        RecordButton(
            "campaign_post",
            T("content.add_post", "New post"),
            of="marketing_campaign",
            list_code=_POSTS,
            action="create",
            filter="campaign_id",
        ),
        RecordButton(
            "post_text",
            T("content.add_text", "Add text for a channel"),
            of="post",
            list_code=_TEXTS,
            action="create",
            filter="content_item_id",
        ),
    ),
    permissions=(
        # apart from writing posts: who writes one must not switch off the
        # approval of their own
        PermissionSpec(
            "content.approval.configure",
            "Say whether posts wait for approval.",
            default_roles=("admin",),
        ),
        PermissionSpec(READ, "See posts.", default_roles=("admin", "supervisor")),
        PermissionSpec(
            CHANGE, "Write and plan posts.", default_roles=("admin",), opens=(READ,)
        ),
        # until the commercial manager role exists, who may take lists out and
        # load them is the administrator
        PermissionSpec(
            PLAN_READ, "See content plans.", default_roles=("admin", "supervisor")
        ),
        PermissionSpec(
            PLAN_CHANGE,
            "Make and steer content plans.",
            default_roles=("admin",),
            opens=(PLAN_READ,),
        ),
        PermissionSpec(
            "content.content_plan.export",
            "Export content plans.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            "content.content_plan.import",
            "Import content plans.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            "content.post.export",
            "Export posts.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(
            "content.post.import",
            "Import posts.",
            default_roles=("admin",),
            sensitive=True,
        ),
    ),
)
wire(module)

__all__ = ["module"]
