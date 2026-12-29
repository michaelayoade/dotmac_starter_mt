"""Installable manifest for Network Access."""

from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Locked
from dotmac_kernel.contributions import (
    Ask,
    Contribution,
    ExtensionPoint,
    Follower,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.record_actions import Act, Step, actions_of
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_network_access import settings as _settings  # noqa: F401  the specs
from dotmac_network_access.connection_facts import facts as access_facts
from dotmac_network_access.contracts import OffCause
from dotmac_network_access.health import COUNTING_HEALTH, UNMATCHED_HEALTH
from dotmac_network_access.logins import (
    END_SESSIONS_POINT,
    LOGIN_CHANGED_POINT,
    former_connection,
)
from dotmac_network_access.models import TENANT_TABLES, AccessLogin
from dotmac_network_access.offline import SESSIONS
from dotmac_network_access.pages import RESOURCES
from dotmac_network_access.services_partner import (
    CUSTOMER_NUMBERS_POINT,
    ForServices,
    ended,
    handed_over,
    older_than,
)

_SETTINGS = "network_access.settings.manage"
_TITLE = LocalizedText("network_access.settings.logins", "Logins")

module = module_manifest(
    *RESOURCES,
    code="network_access",
    version="0.1.0a3",
    works_with=("customers", "services"),
    extension_points=(
        ExtensionPoint(
            CUSTOMER_NUMBERS_POINT, Partner, asks=(Ask("target", when="save"),)
        ),
        ExtensionPoint(
            LOGIN_CHANGED_POINT,
            Partner,
        ),
        ExtensionPoint(
            END_SESSIONS_POINT,
            Partner,
            asks=(
                Ask("changed_hands", when="save", writes=True, shown="nothing"),
                # a yes or no, which picks between two fixed words
                Ask("ends_itself", when="save", shown="nothing"),
            ),
        ),
    ),
    contributions=(
        Contribution(
            "services.connection_facts",
            Partner("network_access", access_facts),
            lets_see=LetsSee(
                (
                    "network_access.access_session.last_seen_at",
                    "network_access.access_session.closed_at",
                ),
                "Who checks a service's connection reads when it was last on.",
            ),
        ),
        # where services is composed: a new service gets its login, an ended one
        # loses it, without the application wiring anything
        Contribution("services.logins", Partner("network_access", ForServices())),
        Contribution("services.sessions", Partner("network", SESSIONS)),
    ),
    # also while this module is switched off: a login is taken back, and the old
    # connection is still there
    followers=(
        Follower("services.login_ended", ended, even_off=True),
        Follower("services.login_handed_over", handed_over, even_off=True),
        Follower("services.logins_older", older_than, even_off=True),
        Follower("services.former_connection", former_connection, even_off=True),
    ),
    setting_domains=("network_access",),
    core=False,
    short_code="netaccess",
    migration_prefix="nac",
    migration_branch="network_access",
    tables=TENANT_TABLES,
    requires=(TENANT_SCOPE_CATALOG_V1.name, MODULE_DATABASE_ROLES_V1.name),
    health_sections=(UNMATCHED_HEALTH, COUNTING_HEALTH),
    jobs=(
        JobSpec(
            code="end_silent_sessions",
            handler="dotmac_network_access.jobs:end_silent_sessions",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            permissions=(_SETTINGS,),
            description="End the sessions silent for the days set.",
        ),
    ),
    permissions=(
        PermissionSpec(
            code=_SETTINGS,
            description="See and change the settings of logins.",
            default_roles=("admin",),
        ),
    ),
    # the page's group, declared here too: network_control need not be installed
    settings_groups=(
        SettingsGroup(
            "network",
            LocalizedText("network_access.settings.group", "Network"),
            order=70,
        ),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="network_access.logins",
            title=_TITLE,
            group="network",
            fields=tuple(
                SettingsField("network_access", key, widget, section="logins")
                for key, widget in (
                    ("login.draft", "switch"),
                    ("login.service_kinds", "text"),
                    ("login.name_pattern", "text"),
                    ("sessions.same_start_seconds", "number"),
                    ("sessions.over_after_days", "number"),
                    ("sessions.left_over_after_days", "number"),
                    ("sessions.unmatched_report_days", "number"),
                    ("sessions.counting_gap_minutes", "number"),
                )
            ),
            sections=(SettingsSection("logins", _TITLE),),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
)


def _retired(_locked: object, row: AccessLogin) -> str | None:
    return "Its service ended." if row.retired_at else None


def _off(locked: Locked, row: AccessLogin, value: Act, now: datetime) -> list[Any]:
    row.off_cause, row.off_why = OffCause.staff, value.reason[:255]
    row.off_by = UUID(locked.actor_id)
    return []


def _on(locked: Locked, row: AccessLogin, value: Act, now: datetime) -> list[Any]:
    row.off_cause = row.off_why = row.off_by = None
    return []


actions_of(
    AccessLogin,
    module=module,
    steps={"off": Step(rule=_off), "on": Step(rule=_on, blocked=_retired)},
)

__all__ = ["module"]
