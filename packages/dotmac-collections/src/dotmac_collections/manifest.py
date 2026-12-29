"""Installable declaration for the dual-plane Collections owner."""

from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.modules import ModuleManifest, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    APP_RESTORES_V1,
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_collections import record_kinds as _record_kinds
from dotmac_collections import settings as _settings
from dotmac_collections.chasing_models import CHASING_TABLES
from dotmac_collections.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_collections.open_holds import OpenHolds

_READ = "collections.settings.read"
_MANAGE = "collections.settings.manage"
#: Only this module lifts a stop: switched off, a payment would leave it.
_STOPPED = (
    "customer accounts stopped for money. Lift the stops first: switch 'Stop "
    "service for non-payment' off under Settings, Overdue invoices (the next run "
    "lifts them, within a quarter of an hour), or end a case that holds access"
)


def _widget(spec: object) -> str:
    kind = str(getattr(spec, "value_type", ""))
    if kind.endswith("boolean"):
        return "switch"
    if kind.endswith("integer") and spec is _settings.GRACE_DAYS:
        return "number"
    return "choice" if spec is _settings.ON_MISSED else "text"


#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "chasing.on": (),
    "chasing.days_before": (),
    "chasing.on_due_day": (),
    "chasing.days_after": (),
    "chasing.days_between": (),
    "chasing.warning_days": (),
    "chasing.stop_on": (),
    "chasing.stop_working_days_only": (),
    "chasing.stop_when_not_reached": (),
    "chasing.stop_waits_days": (),
    "chasing.slip_waits_days": (),
    "chasing.under_way_days": (),
    "chasing.how_to_pay": (),
    "chasing.hours_after_restore": (),
    "arrangement_grace_days": (),
    "arrangement_on_missed": (),
    "arrangement_pauses_warnings": (),
}

module = ModuleManifest(
    code="collections",
    # a disputed invoice is picked from billing where that is on
    works_with=("billing", "services"),
    contributions=(
        # for services' daily catch-up of holds it did not hear of
        Contribution("services.account_holds", Partner("collections", OpenHolds())),
    ),
    keeps_money=True,
    still_open=(
        OpenWork(
            "collection_cases",
            "lifecycle IN ('active', 'paused')",
            "chasing cases running; ended by resolving or cancelling them",
        ),
        OpenWork(
            "platform_collection_cases",
            "lifecycle IN ('active', 'paused')",
            "chasing cases running; ended by resolving or cancelling them",
        ),
        OpenWork(
            "payment_arrangements",
            "lifecycle IN ('proposed', 'accepted')",
            "payment arrangements open; ended by completing or cancelling them",
        ),
        OpenWork(
            "platform_payment_arrangements",
            "lifecycle IN ('proposed', 'accepted')",
            "payment arrangements open; ended by completing or cancelling them",
        ),
        OpenWork(
            "collection_subject_access",
            "state = 'held'",
            _STOPPED,
            keeps_on=True,
        ),
        OpenWork(
            "platform_collection_subject_access",
            "state = 'held'",
            _STOPPED,
            keeps_on=True,
        ),
        OpenWork(
            "chasing_cases",
            "closed_on IS NULL",
            "overdue invoices being chased; ended by closing the case",
        ),
        OpenWork(
            "invoice_disputes",
            "status = 'open'",
            "disputes not decided; ended by upholding or rejecting",
        ),
    ),
    version="0.1.0a4",
    setting_domains=("collections",),
    settings_pages=(
        SettingsPageSpec(
            code="collections.chasing",
            title=LocalizedText("collections.settings.title", "Overdue invoices"),
            group="collections",
            fields=(
                *(
                    SettingsField(
                        "collections",
                        spec.key,
                        _widget(spec),
                        section="chasing",
                        checks=_SETTING_CHECKS.get(spec.key),
                    )
                    for spec in _settings.SPECS
                ),
                *(
                    SettingsField(
                        "collections",
                        spec.key,
                        _widget(spec),
                        section="arrangements",
                        checks=_SETTING_CHECKS.get(spec.key),
                    )
                    for spec in _settings.ARRANGEMENT_SPECS
                ),
            ),
            sections=(
                SettingsSection(
                    "chasing",
                    LocalizedText("collections.settings.chasing", "Chasing"),
                ),
                SettingsSection(
                    "arrangements",
                    LocalizedText(
                        "collections.settings.arrangements", "Payment arrangements"
                    ),
                ),
            ),
            search=("overdue", "reminder", "stop"),
            read=_READ,
            manage=_MANAGE,
        ),
    ),
    settings_groups=(
        SettingsGroup(
            "collections",
            LocalizedText("collections.settings.group", "Collections"),
            order=87,
        ),
    ),
    permissions=(
        *_record_kinds.RIGHTS,
        # nobody holds these until an administrator gives them
        PermissionSpec(_READ, "Read chasing settings.", held_by_nobody=True),
        PermissionSpec(_MANAGE, "Change chasing settings.", held_by_nobody=True),
        # Said here too: the manifest that owns the tables gives an action's
        # right to admin when the module does not say otherwise.
        *(
            PermissionSpec(code, text, default_roles=(code,), sensitive=True)
            for code, text in (
                ("collections.chasing_case.pause", "Pause and resume chasing."),
                (
                    "collections.chasing_case.check_arrangement",
                    "Record what happened to a bounced arrangement payment.",
                ),
                ("collections.chasing_case.remind", "Send a reminder by hand."),
                ("collections.dispute.resolve", "Resolve invoice disputes."),
            )
        ),
    ),
    core=False,
    short_code="coll",
    migration_prefix="cl",
    migration_branch="collections",
    # chasing is about customers' invoices: organisations only
    tables=(*TENANT_TABLES, *CHASING_TABLES),
    platform_tables=PLATFORM_TABLES,
    requires=(
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        OUTBOX_RELAY_V1.name,
        # chasing asks whether a restore was confirmed a short while ago
        APP_RESTORES_V1.name,
    ),
    outbox_event_types=(
        "collections.case.step_due.v1",
        "collections.action.requested.v1",
        "collections.notice.requested.v1",
        "collections.exposure.due.v1",
        "collections.case.access_hold_due.v1",
        "collections.subject.access_hold.v1",
    ),
    tenant_requires=(TENANT_SCOPE_CATALOG_V1.name,),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
)

__all__ = ["module"]
