"""Installable declaration for tenant Remote Access."""

from datetime import datetime
from typing import Any
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.module_choice import left_behind, on_switching_off, saved_off
from dotmac_kernel.modules import ModulePlane
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_remote_access.definitions import (
    ASK,
    AUDIT_ASKED,
    AUDIT_BY_HAND,
    AUDIT_ENDED,
    AUDIT_GIVEN,
    AUDIT_REFUSED,
    END,
    GIVE,
    READ,
    RESOURCES,
)
from dotmac_remote_access.models import TENANT_TABLES
from dotmac_remote_access.notices import NOT_CONFIRMED, TEXT
from dotmac_remote_access.service import (
    CARRIER_POINT,
    end_all,
    held_devices,
    sends_through,
)
from dotmac_remote_access.settings import (
    DOMAIN,
    LONGEST_MINUTES,
    TELL_AFTER_MINUTES,
)
from dotmac_remote_access.tasks import AUDIT_EXPIRED

AUDIT_OFF = "remote_access.grant.switched_off"
_AUDIT = {
    AUDIT_OFF: "Remote access ended, module switched off",
    AUDIT_ASKED: "Remote access asked for",
    AUDIT_BY_HAND: "Remote access ended by hand, not confirmed",
    AUDIT_GIVEN: "Remote access given",
    AUDIT_REFUSED: "Remote access refused",
    AUDIT_ENDED: "Remote access ended",
    AUDIT_EXPIRED: "Remote access ran out",
    "remote_access": "Remote access",
}
_TITLE = LocalizedText("remote_access.settings.title", "Remote access")
_GROUP = LocalizedText("remote_access.settings.group", "Remote access")
_SECTION = LocalizedText("remote_access.settings.limits", "Limits")


def _still_open(db: Any, tenant_id: UUID, schemas: frozenset[str]) -> list[str]:
    """Said before a switch-off, and on the Modules page while this one is off."""
    # whose switch-off stops the sending, the carrier says: not named here
    if "mod_remoteaccess" not in schemas and not schemas & sends_through():
        return []
    given, waiting, since = held_devices(db, tenant_id=tenant_id)
    if "mod_remoteaccess" not in schemas:
        # nothing is sent without it: said, never refused
        number = given + waiting
        return (
            [
                f"{number} devices are still open from outside and can't be closed "
                "while this is off. They close by their own end time."
            ]
            if number
            else []
        )
    lines = []
    if given:
        ends = "at the restart" if saved_off() else "with this save"
        lines.append(f"Access to {given} devices is open and ends {ends}")
    if waiting:
        when = f", the oldest since {since:%d %B %H:%M} UTC" if since else ""
        lines.append(f"Closing: {waiting} devices have not confirmed{when}")
    return lines


def _switched_off(
    db: Any, tenant_id: UUID, schemas: frozenset[str], at: datetime, by: str
) -> None:
    """In the press that switches this module off, every grant ends."""
    if "mod_remoteaccess" not in schemas:
        return
    ended = end_all(db, tenant_id=tenant_id, at=at)
    if ended:
        write_audit_event(
            db,
            tenant_id=tenant_id,
            actor_type="user",
            actor_id=by,
            # nobody in the organisation's people: History needs the words
            actor_label="Installation administrator",
            action=AUDIT_OFF,
            entity_type="remote_access",
            entity_id="module",
            details={"ended": ended},
        )


left_behind(_still_open)
on_switching_off(_switched_off)

module = module_manifest(
    *RESOURCES,
    code="remote_access",
    version="0.1.0a1",
    contract_version=2,
    core=False,
    short_code="remoteaccess",
    migration_prefix="ra",
    migration_branch="remote_access",
    tables=TENANT_TABLES,
    platform_tables=(),
    works_with=("template_studio",),
    extension_points=(
        # asked while its giver is off, so that open access is still shut
        # why access cannot be shut is kept on the grant, in fixed words
        ExtensionPoint(
            CARRIER_POINT,
            Partner,
            single=True,
            absent=Absence.STILL_ASKED,
            asks=(
                Ask("running", when="save", shown="nothing"),
                Ask(
                    "wish",
                    when="save",
                    writes=True,
                    refusals=(ValueError,),
                    shown="nothing",
                ),
                Ask("confirmed", when="job", writes=True, shown="nothing"),
                Ask(
                    "why_not_shut",
                    when="job",
                    shown="asker:remote_access.remote_access_grant",
                ),
                Ask("sends_through", when="save", shown="nothing"),
            ),
        ),
    ),
    contributions=(
        Contribution(NOTICE_DECLARATIONS_POINT, NOT_CONFIRMED),
        Contribution(MESSAGE_TEXTS_POINT, TEXT),
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    permissions=(
        PermissionSpec(READ, "See remote access.", default_roles=("admin",)),
        PermissionSpec(ASK, "Ask for remote access.", default_roles=("admin",)),
        PermissionSpec(
            GIVE,
            "Give or refuse remote access.",
            default_roles=("admin",),
            sensitive=True,
        ),
        PermissionSpec(END, "End remote access.", default_roles=("admin",)),
    ),
    audit_actions=tuple(a for a in _AUDIT if "." in a),
    words=(*audit_words(_AUDIT), _TITLE, _GROUP, _SECTION),
    jobs=(
        JobSpec(
            code="remote_access_expiry",
            handler="dotmac_remote_access.tasks:expire_due_job",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            description="End remote access whose time has run out.",
            pausable=False,
            # with the module off it ends every grant and goes on shutting
            even_off=True,
        ),
    ),
    setting_domains=(str(DOMAIN),),
    settings_groups=(SettingsGroup("remote_access", _GROUP, order=60),),
    settings_pages=(
        SettingsPageSpec(
            code="remote_access.limits",
            title=_TITLE,
            group="remote_access",
            fields=(
                SettingsField(
                    str(DOMAIN), LONGEST_MINUTES.key, "number", section="limits"
                ),
                SettingsField(
                    str(DOMAIN), TELL_AFTER_MINUTES.key, "number", section="limits"
                ),
            ),
            sections=(SettingsSection("limits", _SECTION),),
            read=READ,
            manage=GIVE,
        ),
    ),
)

__all__ = ["module"]
