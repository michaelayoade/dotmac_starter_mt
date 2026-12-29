"""The reference assembly shadows today's authorization without changing it."""

from __future__ import annotations

from dotmac_kernel import PermissionPlan, RoleDefinition, RoleGrant
from dotmac_kernel.doctype import kind_permissions

from app.assembly import assembly

EXPECTED_STARTER_ADMIN_PERMISSIONS = frozenset(
    {
        "access_admin.grants.manage",
        "access_admin.roles.manage",
        "access_admin.roles.read",
        "access_admin.users.manage",
        "access_admin.users.read",
        "access_admin.users.revoke",
        "audit_history.export",
        "audit_history.read",
        "audit_history.read_record",
        "brand_profiles.manage",
        "brand_profiles.read",
        "records.bin.configure",
        "records.bin.delete",
        "records.bin.read",
        "records.bin.remove_now",
        "records.bin.restore",
        "web.portal.staff.access",
        "brand_profiles.publish",
        "staff_workspace.given_up",
        "staff_workspace.work.read",
        "staff_workspace.work.team",
        "template_studio.templates.read",
        "template_studio.templates.manage",
        "template_studio.templates.publish",
        "template_studio.templates.render",
        "comms_operations.receipts.read",
        "communications.suppression.change",
        "communications.suppression.read",
        "custom_fields.manage",
        "customers.account.signin",
        "customers.export",
        "customers.legal",
        "customers.manage",
        "customers.portal_role.give",
        "customers.portal_role.read",
        "customers.read",
        "customers.settings.manage",
        "customers.settings.read",
        "durable_timers.jobs.manage",
        "durable_timers.jobs.read",
        "durable_timers.jobs.run",
        "durable_timers.jobs.schedule",
        "files.files.export",
        "files.files.look_after",
        "files.files.read",
        "files.files.remove",
        "files.files.share",
        "files.settings.manage",
        "licensing.manage",
        "numbering.series.advance",
        "numbering.series.format",
        "numbering.series.read",
        "parties.party.change",
        "parties.party.delete",
        "party.company_contact.change",
        "party.company_contact.read",
        "party.contact_point.change",
        "party.contact_point.read",
        "party.identity.change",
        "party.identity.read",
        "party.merge",
        "party.party.change",
        "party.party.read",
        "party.retire",
        "party.see_all",
        "party.settings.manage",
        "party.settings.read",
        "place.change",
        "place.read",
        "records.comments.configure",
        "records.fields.configure",
        "records.lists.change",
        "records.needs.configure",
        "region.read",
        "region:write",
        "settings_admin.approve",
        "settings_admin.manage",
        "settings_admin.read",
        "staff_workspace.access",
        "staff_workspace.health",
        "staff_workspace.lists.manage",
        "staff_workspace.settings.manage",
        "staff_workspace.start_finance",
        "staff_workspace.start_planners",
        "staff_workspace.start_sales",
        "staff_workspace.start_support",
        "template_studio.notices.manage",
        "template_studio.notices.preferences",
        "ticketing.administer",
        "ticketing.export",
        "ticketing.read",
        "ticketing.read_internal",
        "ticketing.work",
        "ticketing.regulator",
    }
)

# The other roles the modules name as starts; their grants are exactly those.
EXPECTED_OTHER_ROLE_GRANTS = frozenset(
    {
        RoleGrant("agent", "customers.read"),
        RoleGrant("agent", "party.contact_point.read"),
        RoleGrant("agent", "party.party.read"),
        RoleGrant("agent", "staff_workspace.access"),
        RoleGrant("agent", "ticketing.read"),
        RoleGrant("agent", "ticketing.read_internal"),
        RoleGrant("agent", "ticketing.work"),
        RoleGrant("identity_officer", "customers.identity"),
        RoleGrant("staff", "place.read"),
        RoleGrant("staff", "region.read"),
        RoleGrant("staff", "staff_workspace.access"),
        RoleGrant("staff", "web.portal.staff.access"),
        RoleGrant("supervisor", "customers.export"),
        RoleGrant("supervisor", "customers.manage"),
        RoleGrant("supervisor", "customers.read"),
        RoleGrant("supervisor", "party.contact_point.read"),
        RoleGrant("supervisor", "party.party.read"),
        RoleGrant("supervisor", "staff_workspace.access"),
        RoleGrant("supervisor", "ticketing.administer"),
        RoleGrant("supervisor", "ticketing.export"),
        RoleGrant("supervisor", "ticketing.read"),
        RoleGrant("supervisor", "ticketing.read_internal"),
        RoleGrant("supervisor", "ticketing.work"),
    }
)


def test_starter_admin_profile_is_explicit_exact_and_non_vacuous() -> None:
    assert EXPECTED_STARTER_ADMIN_PERMISSIONS
    assert len(assembly.role_grant_profiles) == 1
    assert assembly.role_definitions == tuple(
        RoleDefinition(code)
        for code in ("admin", "agent", "identity_officer", "staff", "supervisor")
    )

    profile = assembly.role_grant_profiles[0]
    assert profile.code == "starter.admin"
    assert profile.version == 1
    assert (
        set(profile.grants)
        == {
            RoleGrant("admin", permission)
            for permission in EXPECTED_STARTER_ADMIN_PERMISSIONS
        }
        | EXPECTED_OTHER_ROLE_GRANTS
    )


def test_starter_profile_exactly_shadows_current_default_role_authorization() -> None:
    of_modules = {p.code for m in assembly.modules for p in m.permissions}
    kernel = tuple(p for p in kind_permissions() if p.code not in of_modules)
    plan = PermissionPlan.from_manifests(
        assembly.modules,
        assembly.role_grant_profiles,
        assembly.role_definitions,
        kernel=kernel,
    )
    declared = (*kernel, *(p for m in assembly.modules for p in m.permissions))
    legacy_grants = {
        RoleGrant(role, permission.code)
        for permission in declared
        for role in permission.default_roles
        if role != permission.code  # held by nobody: no role starts with it
    }

    assert legacy_grants
    assert set(plan.grants) == legacy_grants
    assert {grant.permission_code for grant in plan.grants} == (
        EXPECTED_STARTER_ADMIN_PERMISSIONS
        | {grant.permission_code for grant in EXPECTED_OTHER_ROLE_GRANTS}
    )
