"""Installable declaration for the tenant Forms owner."""

from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.record_actions import carried_by
from dotmac_kernel.retiring import retiring
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText as T
from dotmac_kernel.wording import audit_words

from dotmac_forms import making
from dotmac_forms import record_kinds as _record_kinds
from dotmac_forms.landings import open_pages
from dotmac_forms.limits import ALLOWED, OWN_HOSTS, PER_ADDRESS, PER_FORM
from dotmac_forms.models import TENANT_TABLES, Form
from dotmac_forms.openings import (
    HAND_IN_POINT,
    OPEN_RIGHT,
    OPENINGS,
    PublicHandIn,
    close,
)
from dotmac_forms.public import router as public_router
from dotmac_forms.web import FILL, SURFACE, WORDS

_TITLE = T("forms.settings.title", "Public forms")

module = module_manifest(
    resource(
        Form,
        create=making.create,
        change=making.change,
        refusals=making.REFUSALS,
        actions=(*retiring(Form), *making.ACTIONS),
        computed=making.COMPUTED,
    ),
    OPENINGS,
    code="forms",
    version="0.2.0a1",
    core=False,
    short_code="forms",
    migration_prefix="fm",
    migration_branch="forms",
    tables=TENANT_TABLES,
    platform_tables=(),
    contract_version=2,
    permissions=[
        *_record_kinds.RIGHTS,
        PermissionSpec(FILL, "Fill in questionnaires.", default_roles=("admin",)),
        PermissionSpec(
            OPEN_RIGHT,
            "Open a form to people without an account.",
            default_roles=("admin",),
        ),
    ],
    open_pages=(
        OpenPage(
            "GET",
            "/public-form/{opening_id}",
            "A form somebody opened to the public",
            per_address=(300, 900),
        ),
        OpenPage(
            "POST",
            "/public-form/{opening_id}",
            "A form somebody opened to the public",
            per_address=(120, 900),
            per_visitor=(60, 900),
            max_bytes=262144,
            form="csrf",
        ),
        OpenPage(
            "POST",
            "/public-form/{opening_id}/more",
            "The button under the answer of a public form",
            per_address=(60, 900),
            per_visitor=(30, 900),
            max_bytes=4096,
            form="csrf",
        ),
    ),
    works_with=("campaigns",),
    contributions=(
        Contribution(
            "campaigns.landings",
            Partner("forms", open_pages),
            lets_see=LetsSee(
                ("forms.intake_form.name",),
                "Who makes a link chooses which open form it leads to.",
            ),
        ),
    ),
    api_routers=(public_router,),
    extension_points=(
        ExtensionPoint(
            HAND_IN_POINT,
            PublicHandIn,
            key="code",
            asks=(
                Ask("asks", when="page"),
                Ask("asks_point", when="page"),
                Ask("ready", when="page"),
                Ask("answers_a_day", when="save"),
                Ask("take", when="save", writes=True),
                Ask("answered", when="save", writes=True),
                Ask("more", when="save", writes=True),
            ),
        ),
    ),
    setting_domains=("forms",),
    settings_groups=(SettingsGroup("forms", _TITLE, order=60),),
    settings_pages=(
        SettingsPageSpec(
            code="forms.public",
            title=_TITLE,
            group="forms",
            fields=(
                SettingsField("forms", ALLOWED.key, "switch", section="limits"),
                SettingsField("forms", PER_ADDRESS.key, "number", section="limits"),
                SettingsField("forms", PER_FORM.key, "number", section="limits"),
                SettingsField("forms", OWN_HOSTS.key, "text", section="limits"),
            ),
            sections=(SettingsSection("limits", T("forms.settings.limits", "Limits")),),
            read=OPEN_RIGHT,
            manage=OPEN_RIGHT,
        ),
    ),
    web_surfaces=(SURFACE,),
    words=(
        *WORDS,
        *audit_words({"forms.public.received": "Filled in from a public form"}),
    ),
    audit_actions=("forms.public.received",),
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
)

carried_by(OPENINGS.model, "close", close, moves_value=False, inside=True)

__all__ = ["module"]
