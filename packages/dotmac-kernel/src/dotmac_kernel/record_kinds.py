"""Definitions of kernel records that have no module of their own. Their own
commands write them; this says what each is. An empty part is not said yet."""

from __future__ import annotations

from dotmac_kernel.audit_columns import audited
from dotmac_kernel.booking import BookingOrder
from dotmac_kernel.consent_models import CommunicationSuppression
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Lifecycle,
    day,
    existing,
    flag,
    kept,
    kind,
    moment,
    none,
    removed_only,
    text,
    unlisted,
)
from dotmac_kernel.machine_models import MachineCredential
from dotmac_kernel.models import (
    AccessHold,
    AccessLink,
    CompanyCalendar,
    CompanyDayOff,
    PortalAccess,
    Role,
    StaffSignInConnection,
    TenantDomain,
)

CALENDAR_READ = "company_calendar.read"
CALENDAR_CHANGE = "company_calendar.change"
_SHOWN = Use.LIST | Use.PAGE

# No change history: `work_calendar.save_calendar` writes its own audit line,
# and a recorded table would refuse a caller that names nobody.
audited(record=False)(CompanyCalendar)
existing(
    CompanyCalendar,
    kind(
        "company_calendar",
        "Calendar",
        read=CALENDAR_READ,
        change=CALENDAR_CHANGE,
        lifecycle=none("kept: what uses a calendar names it"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends="retired_on",
    ),
    code=text("Code", 60, uses=_SHOWN | Use.SEARCH),
    name=text("Name", 120, uses=_SHOWN | Use.SEARCH),
    holidays_off=flag("Days off count", True, uses=_SHOWN),
    is_default=flag("Default", False, uses=_SHOWN),
    retired_on=day("Retired on", uses=_SHOWN | Use.FILTER),
)

existing(
    CompanyDayOff,
    kind(
        "company_day_off",
        "Day off",
        plural="Days off",
        read=CALENDAR_READ,
        change=CALENDAR_CHANGE,
        lifecycle=none("there or taken away"),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=removed_only("when a person takes the day off the list"),
    ),
    day=day("Day", uses=_SHOWN | Use.FILTER),
    name=text("Name", 120, uses=_SHOWN | Use.SEARCH),
)

# No change history: no command of the kernel writes this table, and whoever
# sets one up today names nobody.
audited(record=False)(TenantDomain)
existing(
    TenantDomain,
    kind(
        "company_domain",
        "Company domain",
        read="tenant_domains.read",
        change="tenant_domains.change",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="domain",
        ends=kept("No command writes it."),
        made_note=(
            "Only the kernel's old identity history upgrade makes one; "
            "installation sets none."
        ),
    ),
    domain=text("Domain", 253),
)

# Identity: who may get in, and with what. Definitions only: their own commands
# write them and their own pages show them. No change history, as today (the
# commands write their `access.*` lines).
audited(record=False)(Role)
existing(
    Role,
    kind(
        "role",
        "Role",
        read="access_admin.roles.manage",
        change="access_admin.roles.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="name",
        ends=kept("No command removes a role; one nobody holds gives nothing."),
        made_by=(
            "dotmac_kernel.identity_admin:create_tenant_role",
            "dotmac_kernel.identity_admin:ensure_code_role",
            "dotmac_kernel.identity_storage:provision_missing_roles",
            "dotmac_kernel.role_pack:apply",
            "dotmac_kernel.role_rights:_own_role",
        ),
    ),
    name=text("Name", 120),
    slug=text("Short name", 63),
)

existing(
    PortalAccess,
    kind(
        "portal_access",
        "Portal access",
        read="access_admin.users.manage",
        change="access_admin.users.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="audience",
        ends="is_active",
        made_by=("dotmac_kernel.portal_auth:give_access",),
    ),
    audience=text("Portal", 20),
    is_active=flag("Active", True),
)

# A way in for the whole staff. Made when a super administrator first switches
# a connection on (the Outside sign-in page); switched off there, never removed.
existing(
    StaffSignInConnection,
    kind(
        "staff_sign_in_connection",
        "Staff sign-in connection",
        read="access_admin.users.manage",
        change="access_admin.users.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="code",
        ends="is_on",
        made_by=("dotmac_kernel.staff_sign_in:to_switch_on",),
    ),
    code=text("Connection", 80),
    is_on=flag("Staff may use it", False),
)

existing(
    MachineCredential,
    kind(
        "machine_credential",
        "Machine key",
        read="access_admin.users.manage",
        change="access_admin.users.manage",
        lifecycle=Lifecycle(),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="label",
        ends="is_active",
        made_by=("access_admin.api_keys.make_key", "access_admin.api_keys.renew_key"),
    ),
    label=text("Name", 120),
    is_active=flag("Active", True),
)

for _model in (Role, PortalAccess, StaffSignInConnection, MachineCredential):
    unlisted(_model, "identity records")

# What gives somebody in, or keeps them out, and what waits or is blocked. Each
# says how it ends; no list until reviewed. History as it is today.
existing(
    AccessHold,
    kind(
        "access_hold",
        "Access hold",
        read="access_admin.users.manage",
        change="access_admin.users.manage",
        lifecycle=none("It is lifted, or its last day passes."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="reason",
        ends=kept("A hold is lifted, never removed."),
        made_by=("dotmac_kernel.access_holds:place",),
    ),
    reason=text("Reason", 400),
    ends_at=moment("Ends"),
    lifted_at=moment("Lifted"),
)

existing(
    AccessLink,
    kind(
        "access_link",
        "Link for somebody without an account",
        read="access_admin.users.manage",
        change="access_admin.users.manage",
        lifecycle=none("It runs out, or is ended with a reason."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="purpose",
        ends=kept("A link is ended, never removed."),
        made_by=("dotmac_kernel.access_links:make_link",),
    ),
    purpose=text("Purpose", 80),
    ends_at=moment("Ends"),
    ended_at=moment("Ended"),
)

# The consent commands remove a row when the block is lifted.
audited(record=False, private=("address", "raw_address", "note"))(
    CommunicationSuppression
)
existing(
    CommunicationSuppression,
    kind(
        "blocked_address",
        "Blocked address",
        plural="Blocked addresses",
        read="communications.suppression.read",
        change="communications.suppression.change",
        lifecycle=none("It stands until the consent command takes it away."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="channel",
        ends=removed_only("when the consent command lifts the block"),
        made_by=("dotmac_kernel.consent:suppress",),
    ),
    channel=text("Channel", 40),
)

existing(
    BookingOrder,
    kind(
        "booking_order",
        "Kept booking",
        read="booking_orders.read",
        change="booking_orders.change",
        lifecycle=none("It waits until accounting takes it or it is ended."),
        sees=EVERYONE_WITH_THE_RIGHT,
        title="kind",
        ends=kept("A kept booking is ended with a reason, never removed."),
        made_by=("dotmac_kernel.booking:OrderKeeper.book",),
    ),
    kind=text("Kind", 80),
)

for _model in (AccessHold, AccessLink, CommunicationSuppression, BookingOrder):
    unlisted(_model, "access and waiting records")
