"""`dotmac-staff-workspace`'s `ModuleManifest` (module contract 2).

The one place for the staff side's screens, permissions, settings and audit
actions: the workspace shell, menu, search and Quick View; the only sign-in
(`signin`: the staff facet's pages and the `/auth` JSON API); and access
administration (`access`: users, roles, grants and leaver revoke). The first of
these, the pages, is declared in `pages.py` and can be composed alone.

Its only tables are the staff another application tells of and the switch for
closing on it (`staff_feed`). Menu entries of other
modules are placed in a workspace by the assembly (`install_workspace`), and so is
its own health entry, `staff_workspace.health`.

The `access_admin.*` and `staff_auth.*` codes are stored values (permissions,
audit actions, event type, wording rows) and keep their names.
"""

from __future__ import annotations

from dataclasses import replace

from dotmac_kernel import (
    account_notices,
    one_time_links,
    portal_second_factor,
    second_factor,
    sessions,
    signin_limits,
)
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.models import (
    AuthSession,
    Party,
    PartyPerson,
    PartyRoleGrant,
    Role,
    RoleRight,
    UserCredential,
)
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.open_pages import OpenPage
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.public_probes import ReadinessCheck, columns_readable
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import TEAM_POINT, WORK_POINT, Work, WorkTeam
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    StaticPackage,
    TemplatePackage,
    WebNavItem,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words

from dotmac_staff_workspace import (
    given_up_list,
    page_settings,
    saved_views,
    start_pages,
    still_missing_list,
    work_list,
)
from dotmac_staff_workspace.access import (
    access_lists,
    left_super_list,
    role_rights_list,
    users_list,
    who_holds,
    without_staff_list,
)
from dotmac_staff_workspace.access.account import router as account_router
from dotmac_staff_workspace.access.outside_pages import router as outside_router
from dotmac_staff_workspace.access.people import (
    APPLICATIONS_POINT,
    CONNECTION_KEY_OVERLAP_DAYS,
    KEY_LONGEST_DAYS,
    KEY_OVERLAP_HOURS,
)
from dotmac_staff_workspace.access.provisioning import (
    PROVISIONED_AUDIT_ACTION,
    RECOVERY_EVENT_TYPE,
)
from dotmac_staff_workspace.access.router import router as access_api_router
from dotmac_staff_workspace.access.web import router as access_web_router
from dotmac_staff_workspace.access.web import template_dir as access_template_dir
from dotmac_staff_workspace.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_staff_workspace.health_routes import (
    AUDIT_MARK,
    HEALTH,
    declared_health_words,
)
from dotmac_staff_workspace.health_routes import router as health_router
from dotmac_staff_workspace.list_ops import AUDIT_ACTIONS
from dotmac_staff_workspace.list_words import declared_words
from dotmac_staff_workspace.measured_parts import WORDS as MEASURED_WORDS
from dotmac_staff_workspace.page_words import WORDS as PAGE_TYPE_WORDS
from dotmac_staff_workspace.pages import (
    ACCESS_PERMISSION,
    AUDIT_WORDS,
    MODULE_NAME,
    PAGES_SURFACE,
    WORDS_EXEMPT,
)
from dotmac_staff_workspace.signin import account_links
from dotmac_staff_workspace.signin.api import router as signin_api_router
from dotmac_staff_workspace.signin.service import (
    FAILURE_ACTION,
    SIGNOUT_ACTION,
    SUCCESS_ACTION,
)
from dotmac_staff_workspace.signin.spec import REGISTRATION_POLICY
from dotmac_staff_workspace.signin.web import router as signin_web_router
from dotmac_staff_workspace.signin.web import static_dir as signin_static_dir
from dotmac_staff_workspace.signin.web import template_dir as signin_template_dir
from dotmac_staff_workspace.staff_feed import actions as feed_actions
from dotmac_staff_workspace.staff_feed import closing, differences
from dotmac_staff_workspace.staff_feed.records import StaffClosing, StaffOffer

_SIGNIN_NAME = LocalizedText("staff_auth.module_name", "Sign-in")
_SIGNIN_PAGE = LocalizedText("staff_auth.page.login", "Sign in")
_ACCESS_NAME = LocalizedText("access_admin.module_name", "Users and roles")
_ACCESS_NAV = LocalizedText("access_admin.users.nav", "Users and access")

#: What the change history calls the sign-in and user entries.
_AUDIT_WORDS = audit_words(
    {
        "staff_auth.signin.success": "Signed in",
        "staff_auth.signin.failure": "Sign-in failed",
        "staff_auth.signout": "Signed out",
        "access_admin.credential.provisioned": "Sign-in given",
        "access_admin.user.create": "User added",
        "access_admin.user.deactivate": "User switched off",
        "access_admin.user.reactivate": "User switched on",
        "access_admin.user.leaver_revoke": "Access ended for a leaver",
        "access_admin.staff_offer.link": "Staff record linked to a user",
        "access_admin.staff_offer.unlink": "Staff record link undone",
        "access_admin.staff_offer.not_a_leaver": "Said to be no leaver",
        "access_admin.staff_offer.passed_over": "Staff record passed over",
        "access_admin.staff_closing.switch": "Automatic closing switched",
        "access_admin.role.create": "Role added",
        "access_admin.role.rename": "Role renamed",
        "access_admin.grant.add": "Role given",
        "access_admin.grant.revoke": "Role taken away",
        "staff_workspace.first_administrator.created": "First administrator made",
        "access_admin.user.invite": "Invitation sent",
        "access_admin.user.password_link": "Password link sent",
        "access_admin.user.address_changed": "Sign-in address changed",
        "access_admin.password.change": "Password changed",
        "access_admin.role.session_limits": "Session limits changed",
        "access_admin.role.second_step": "Second step for a role changed",
        "access_admin.api_key.create": "API key made",
        "access_admin.api_key.revoke": "API key withdrawn",
        "access_admin.api_key.renew": "API key renewed",
        "access_admin.role.retire": "Role retired",
        "access_admin.role.restore": "Role in use again",
        "access.role_right_given": "Right given to a role",
        "access.role_right_taken": "Right taken from a role",
        "access.super_administrator_named": "Super administrator named",
        "access.staff_given": "Staff role given",
        "access.staff_taken": "Staff roles ended",
        "access.role_pack_applied": "Role pack applied",
        "machine_credential": "API key",
        "staff_session": "Sign-in",
        "credential": "Sign-in details",
        "role": "Role",
        "staff_workspace.event.tried_again": "Given-up event tried again",
        "staff_workspace.event.left": "Given-up event left",
        "outbox_event": "Event",
    }
)

#: The workspace's pages with the health page on them.
_HEALTH_SURFACE = replace(
    PAGES_SURFACE,
    routers=(*PAGES_SURFACE.routers, health_router, work_list.router),
    pages=(
        *PAGES_SURFACE.pages,
        WebPage("app_health", LocalizedText("staff_workspace.app_health", "Health")),
        work_list.PAGE,
        still_missing_list.PAGE,
        given_up_list.PAGE,
    ),
    navigation=(
        *PAGES_SURFACE.navigation,
        WebNavItem(
            code=HEALTH,
            region="primary",
            label=None,
            route_name="app_health",
            order=95,
            required_any_permissions=(HEALTH,),
        ),
        WebNavItem(
            code=work_list.CODE,
            region="primary",
            label=None,
            route_name=work_list.ROUTE,
            order=5,
            required_any_permissions=(work_list.READ,),
        ),
    ),
)
_ACCOUNT_NAV = LocalizedText("access_admin.account", "My devices")
_ROLES_NAV = LocalizedText("access_admin.roles.nav", "Roles")
_KEYS_NAV = LocalizedText("access_admin.keys", "API keys")
_PORTAL_NAV = LocalizedText("access_admin.portal", "Portal sign-ins")

_SETTINGS_TITLE = LocalizedText("staff_auth.settings.title", "Sign-in and sessions")
_SETTINGS_GROUP = LocalizedText("staff_auth.settings.group", "Sign-in")
#: Who may make their own account (`POST /auth/register`).
_REGISTRATION_WORDS = tuple(
    LocalizedText(f"staff_workspace.{word}", default)
    for word, default in (
        ("field_auth_registration_policy", "Who may register"),
        ("option_auth_registration_policy_open", "Anyone"),
        ("option_auth_registration_policy_closed", "Invited people only"),
    )
)
_SECTIONS = (
    (
        "registration",
        LocalizedText("staff_auth.settings.registration", "Registration"),
        (REGISTRATION_POLICY,),
    ),
    (
        "sessions",
        LocalizedText("staff_auth.settings.sessions", "Sessions"),
        (sessions.IDLE_MINUTES, sessions.LONGEST_MINUTES, sessions.GRACE_SECONDS),
    ),
    (
        "second_step",
        LocalizedText("staff_auth.settings.second_step", "Second sign-in step"),
        (
            second_factor.ATTEMPTS,
            second_factor.LOCK_MINUTES,
            second_factor.DEVICE_DAYS,
            second_factor.CODE_MINUTES,
        ),
    ),
    (
        "portals",
        LocalizedText("staff_auth.settings.portals", "Portals"),
        tuple(portal_second_factor.REQUIRED.values()),
    ),
    (
        "messages",
        LocalizedText("staff_auth.settings.messages", "Sign-in messages"),
        (
            account_notices.SETTLE_HOURS,
            account_notices.NOTICE_DAYS,
            account_notices.HELP_CONTACT,
        ),
    ),
    (
        "links",
        LocalizedText("staff_auth.settings.links", "One-time links"),
        (one_time_links.RESET_MINUTES, one_time_links.INVITATION_HOURS),
    ),
    (
        "passwords",
        LocalizedText("staff_auth.settings.passwords", "Passwords"),
        (signin_limits.TRIES, signin_limits.WAIT_MINUTES),
    ),
    (
        "api_keys",
        LocalizedText("staff_auth.settings.api_keys", "API keys"),
        (KEY_LONGEST_DAYS, KEY_OVERLAP_HOURS, CONNECTION_KEY_OVERLAP_DAYS),
    ),
)
_SETTINGS_PAGE = SettingsPageSpec(
    code="staff_auth.sessions",
    title=_SETTINGS_TITLE,
    group="sign_in",
    fields=tuple(
        SettingsField(
            str(spec.domain),
            spec.key,
            "choice"
            if spec.key == REGISTRATION_POLICY.key
            else "switch"
            if spec.key.endswith("_second_step_required")
            else "text"
            if spec.key == account_notices.HELP_CONTACT.key
            else "number",
            shown="common" if spec is REGISTRATION_POLICY else "advanced",
            section=code,
        )
        for code, _title, specs in _SECTIONS
        for spec in specs
    ),
    sections=tuple(SettingsSection(code, title) for code, title, _ in _SECTIONS),
    search=("session", "second step", "password", "register", "sign up"),
    read="access_admin.roles.read",
    manage="access_admin.roles.manage",
)

_FEED_PAGE = SettingsPageSpec(
    code="staff_workspace.staff_feed",
    title=LocalizedText(
        "staff_auth.settings.staff_feed", "Leavers told by another app"
    ),
    group="sign_in",
    fields=(
        SettingsField(
            str(closing.STOP.domain), closing.STOP.key, "number", section="stop"
        ),
        SettingsField(
            str(closing.WINDOW.domain), closing.WINDOW.key, "number", section="stop"
        ),
        SettingsField(
            str(closing.REMIND.domain), closing.REMIND.key, "number", section="stop"
        ),
    ),
    sections=(
        SettingsSection("stop", LocalizedText("staff_auth.settings.stop", "The stop")),
    ),
    read="access_admin.roles.read",
    manage="access_admin.roles.manage",
)

module = module_manifest(
    resource(
        StaffOffer,
        changes=False,
        actions=feed_actions.ACTIONS,
        computed=(feed_actions.CLOSES, feed_actions.SINCE),
    ),
    resource(
        StaffClosing,
        create=feed_actions.make_switch,
        changes=False,
        actions=feed_actions.SWITCH_ACTIONS,
    ),
    # the two kinds' own pages come as a surface beside the staff pages
    resource_surface="staff_feed",
    code="staff_workspace",
    short_code="staffws",
    migration_prefix="sw",
    migration_branch="staff_workspace",
    platform_tables=(),
    works_with=("integration", "template_studio"),
    contributions=(
        Contribution(WORK_POINT, access_lists.KEYS_TO_RENEW),
        Contribution(WORK_POINT, feed_actions.UNLINKED),
        *(Contribution(NOTICE_DECLARATIONS_POINT, n) for n in closing.NOTICES),
        *(Contribution(MESSAGE_TEXTS_POINT, t) for t in closing.TEXTS),
        Contribution(
            "integration.capability_contracts",
            Partner("staff_workspace", (_ASKED_FOR, {})),
        ),
    ),
    stays_on="people, roles and sign-in",
    # "ready" is false while sign-in cannot read what it needs.
    readiness_checks=(
        ReadinessCheck(
            "staff_workspace.sign_in",
            columns_readable(
                Party,
                PartyPerson,
                UserCredential,
                AuthSession,
                Role,
                RoleRight,
                PartyRoleGrant,
            ),
        ),
    ),
    settings_exempt=(
        WORDS_EXEMPT,
        SettingsExempt("wording", "access_admin.words", "words_page"),
        SettingsExempt("wording", "staff_auth.words", "words_page"),
    ),
    version="0.1.0a1",
    open_pages=(
        OpenPage(
            "POST",
            "/auth/login",
            "A program signs in",
            per_address=(60, 900),
            max_bytes=16384,
            form="credentials",
            uncounted="sign_in",
        ),
        OpenPage(
            "POST",
            "/auth/register",
            "Closed unless a company opens registration",
            per_address=(60, 900),
            max_bytes=16384,
            form="credentials",
            uncounted="sign_in",
        ),
    ),
    api_routers=(signin_api_router, access_api_router),
    # `auth.registration_policy` gates `POST /auth/register`.
    setting_domains=("auth", "pages"),
    settings_pages=(_SETTINGS_PAGE, page_settings.SETTINGS_PAGE, _FEED_PAGE),
    settings_groups=(
        SettingsGroup("sign_in", _SETTINGS_GROUP, order=55),
        page_settings.SETTINGS_GROUP,
    ),
    jobs=(
        *page_settings.JOBS,
        JobSpec(
            code="staff_closing",
            handler="dotmac_staff_workspace.staff_feed.closing:job",
            plane="tenant",
            interval_seconds=3600,
            description="Act on leavings another application told of, when "
            "automatic closing is on.",
            pausable=False,
        ),
    ),
    datasets=(who_holds.DATASET,),
    lists=(
        work_list.LIST,
        still_missing_list.LIST,
        given_up_list.LIST,
        *role_rights_list.LISTS,
        *users_list.LISTS,
        *access_lists.LISTS,
        without_staff_list.LIST_SPEC,
        left_super_list.LIST_SPEC,
        differences.LIST_SPEC,
    ),
    column_catalogues=(
        work_list.CATALOGUE,
        still_missing_list.CATALOGUE,
        given_up_list.CATALOGUE,
        *start_pages.CATALOGUES,
        role_rights_list.CATALOGUE,
        *users_list.CATALOGUES,
        *access_lists.CATALOGUES,
        without_staff_list.CATALOGUE,
        left_super_list.CATALOGUE,
        differences.CATALOGUE,
    ),
    # each module says its part of "what waits for me"
    extension_points=(
        ExtensionPoint(
            WORK_POINT,
            Work,
            asks=(Ask("rows", when="page", shown="own_right"),),
            names={"right": "right"},
        ),
        ExtensionPoint(
            TEAM_POINT,
            WorkTeam,
            asks=(
                Ask("teams", when="page"),
                Ask("people", when="page"),
                Ask("leads", when="page"),
                Ask("leads_teams", when="page"),
            ),
        ),
        # The applications this one is connected to, which a key may be for.
        ExtensionPoint(
            APPLICATIONS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="save", shown="own_right"),),
        ),
        # The supplier of map backgrounds, where one is connected.
        ExtensionPoint(
            "staff_workspace.tile_source",
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="page"),),
        ),
    ),
    web_surfaces=(
        who_holds.SURFACE,
        WebSurfaceContribution(
            code="signin",
            facet="staff_admin",
            routers=(signin_web_router,),
            pages=(WebPage("login_page", _SIGNIN_PAGE),),
            templates=TemplatePackage(
                namespace="staff_auth", root=signin_template_dir()
            ),
            static_assets=StaticPackage(
                namespace="staff_auth", root=signin_static_dir()
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
        _HEALTH_SURFACE,
        WebSurfaceContribution(
            code="access",
            facet="staff_admin",
            routers=(account_router, outside_router, access_web_router),
            navigation=(
                WebNavItem(
                    code="access_admin.account",
                    region="primary",
                    label=_ACCOUNT_NAV,
                    route_name="account",
                    order=90,
                ),
                WebNavItem(
                    code="access_admin.keys",
                    region="primary",
                    label=None,
                    route_name="keys",
                    order=21,
                    required_any_permissions=("access_admin.users.manage",),
                ),
                WebNavItem(
                    code="access_admin.portal",
                    region="primary",
                    label=None,
                    route_name="portal",
                    order=22,
                    required_any_permissions=("access_admin.users.manage",),
                ),
                WebNavItem(
                    code="access_admin.users",
                    region="primary",
                    label=None,
                    route_name="list",
                    order=20,
                ),
                WebNavItem(
                    code="access_admin.roles",
                    region="primary",
                    label=_ROLES_NAV,
                    route_name="roles",
                    order=23,
                ),
                *(
                    WebNavItem(
                        code=f"access_admin.{route}",
                        region="primary",
                        label=None,
                        route_name=route,
                        order=order,
                        required_any_permissions=(right,),
                    )
                    for route, order, right in (
                        (role_rights_list.ROUTE, 24, role_rights_list.READ),
                        ("role_pack", 25, "access_admin.roles.read"),
                        (without_staff_list.ROUTE, 26, without_staff_list.READ),
                        (access_lists.STEP_ROUTE, 27, access_lists.ROLES_READ),
                        (differences.ROUTE, 28, differences.READ),
                    )
                ),
            ),
            pages=(
                WebPage("list", _ACCESS_NAV),
                WebPage("detail", LocalizedText("access_admin.page.user", "User")),
                WebPage(
                    "roles_held",
                    LocalizedText("access_admin.page.roles_held", "Roles held"),
                ),
                WebPage(
                    "role_rights",
                    LocalizedText("access_admin.page.role_rights", "Rights of roles"),
                ),
                WebPage(
                    "left_super",
                    LocalizedText(
                        "access_admin.page.left_super",
                        "Super administrators whose sign-in is off",
                    ),
                ),
                WebPage(
                    "without_staff",
                    LocalizedText(
                        "access_admin.page.without_staff", "Sign-ins without Staff"
                    ),
                ),
                WebPage(
                    "staff_differences",
                    LocalizedText(
                        "access_admin.page.staff_differences", "Staff differences"
                    ),
                ),
                WebPage("keys", _KEYS_NAV),
                WebPage("portal", _PORTAL_NAV),
                WebPage(
                    "second_step",
                    LocalizedText("access_admin.page.second_step", "Second sign-in"),
                ),
                WebPage(
                    "role_pack",
                    LocalizedText("access_admin.page.role_pack", "Role pack"),
                ),
            ),
            templates=TemplatePackage(
                namespace="access_admin", root=access_template_dir()
            ),
            supported_ui_contract_versions=frozenset({1}),
        ),
    ),
    permissions=[
        ACCESS_PERMISSION,
        page_settings.PERMISSION,
        PermissionSpec(
            code=saved_views.MANAGE,
            description="Share saved views of lists with a role.",
            default_roles=("admin",),
        ),
        *start_pages.PERMISSIONS,
        PermissionSpec(
            code=work_list.READ,
            description="See the list of what waits for me.",
            default_roles=("admin", "staff"),
        ),
        PermissionSpec(
            code=work_list.TEAM_READ,
            description="See what waits for my teams.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=given_up_list.MANAGE,
            description=(
                "See what the app gave up on, with its error, and try it again "
                "or leave it."
            ),
            sensitive=True,
        ),
        PermissionSpec(
            code="access_admin.users.read",
            description="List and read the tenant's users and their roles.",
        ),
        PermissionSpec(
            code="access_admin.connection_keys.manage",
            description="Make a key for a connection between apps, which outlives "
            "whoever made it.",
            sensitive=True,
        ),
        PermissionSpec(
            code="access_admin.users.manage",
            description="Create, deactivate and reactivate users.",
            sensitive=True,
        ),
        PermissionSpec(
            code="access_admin.users.revoke",
            description=(
                "Leaver revoke: remove every grant and every session of a user "
                "in one transaction."
            ),
            sensitive=True,
        ),
        PermissionSpec(
            code="access_admin.roles.read",
            description="List roles, including assembly-declared read-only roles.",
        ),
        PermissionSpec(
            code="access_admin.roles.manage",
            description="Create and rename tenant roles.",
            sensitive=True,
        ),
        PermissionSpec(
            code="access_admin.grants.manage",
            description="Grant a role to a user or revoke it.",
            sensitive=True,
        ),
        PermissionSpec(
            code=HEALTH,
            description="See the app's health and mark its lines as checked.",
            default_roles=("admin",),
        ),
    ],
    words=(
        *_AUDIT_WORDS,
        *AUDIT_WORDS,
        *start_pages.WORDS,
        MODULE_NAME,
        *declared_words(),
        *PAGE_TYPE_WORDS.values(),
        *MEASURED_WORDS,
        *page_settings.SETTINGS_WORDS,
        _SETTINGS_TITLE,
        _SETTINGS_GROUP,
        *(title for _, title, _ in _SECTIONS),
        *_REGISTRATION_WORDS,
        *declared_health_words(),
        _ACCOUNT_NAV,
        _KEYS_NAV,
        _PORTAL_NAV,
        *account_links.SUBJECTS.values(),
    ),
    # The names a tenant saved stay under `staff_auth.words` and
    # `access_admin.words`.
    word_sets=(
        ("staff_auth", (_SIGNIN_NAME, _SIGNIN_PAGE)),
        ("access_admin", (_ACCESS_NAME, _ACCESS_NAV, _ROLES_NAV)),
    ),
    audit_actions=[
        SUCCESS_ACTION,
        FAILURE_ACTION,
        SIGNOUT_ACTION,
        PROVISIONED_AUDIT_ACTION,
        "access_admin.user.create",
        "access_admin.user.deactivate",
        "access_admin.user.reactivate",
        "access_admin.user.leaver_revoke",
        "access_admin.staff_offer.link",
        "access_admin.staff_offer.unlink",
        "access_admin.staff_offer.not_a_leaver",
        "access_admin.staff_offer.passed_over",
        "access_admin.staff_closing.switch",
        "access_admin.role.create",
        "access_admin.role.rename",
        "access_admin.grant.add",
        "access_admin.grant.revoke",
        "staff_workspace.first_administrator.created",
        "access_admin.user.invite",
        "access_admin.user.password_link",
        "access_admin.user.address_changed",
        "access_admin.password.change",
        "access_admin.sign_in.linked",
        "access_admin.sign_in.unlinked",
        "access_admin.sign_in.connection_on",
        "access_admin.sign_in.connection_off",
        "access_admin.role.session_limits",
        "access_admin.role.second_step",
        "access_admin.api_key.create",
        "access_admin.api_key.revoke",
        "access_admin.api_key.renew",
        "access_admin.role.retire",
        "access_admin.role.restore",
        *AUDIT_ACTIONS,
        AUDIT_MARK,
        given_up_list.TRIED,
        given_up_list.LEFT,
    ],
    outbox_event_types=[RECOVERY_EVENT_TYPE],
    # What a stateless module CALLS and no migration of its own could verify:
    # the pages' needs, and the identity commands and outbox of the rest.
    requires=(
        "tenant_scope_catalog.v1",
        "module_database_roles.v1",
        "idempotency_ledger.v1",
        "tenant_audit_log.v1",
        "tenant_settings.v1",
        "identity_admin.v1",
        "role_rights.v1",
        "role_grant_history.v1",
        "outbox_relay.v1",
    ),
    core=False,
)

__all__ = ["module"]
