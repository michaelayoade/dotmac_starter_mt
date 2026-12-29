"""Manifest for effective FX observation and selection policy."""

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.modules import JobSpec, PermissionSpec
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.retiring import retiring
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_fx_policy import record_kinds as _record_kinds
from dotmac_fx_policy.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_fx_policy.models import TENANT_TABLES, FXRateType, FXSelectionPolicy
from dotmac_fx_policy.records import (
    CHANGE,
    RATE,
    RATE_SOURCE,
    READ,
    SOURCE_CHANGE,
    SOURCE_READ,
)
from dotmac_fx_policy.settings import DOMAIN, RATE_FEED

_SETTINGS = "fx_policy.settings.manage"
_TITLE = LocalizedText("fx_policy.settings_title", "Exchange rates")


def _right(code: str, description: str, *opens: str) -> PermissionSpec:
    """Administrator only by default: these pages are new."""
    return PermissionSpec(
        code=code, description=description, default_roles=("admin",), opens=opens
    )


module = module_manifest(
    resource(FXRateType, changes=False, actions=retiring(FXRateType)),
    resource(
        FXSelectionPolicy, changes=False, actions=retiring(FXSelectionPolicy, "active")
    ),
    RATE_SOURCE,
    RATE,
    code="fx_policy",
    works_with=("party", "integration"),
    contributions=(
        Contribution(
            "integration.capability_contracts", Partner("fx_policy", (_ASKED_FOR, {}))
        ),
    ),
    version="0.1.0a1",
    core=False,
    short_code="fx_policy",
    migration_prefix="fx",
    migration_branch="fx_policy",
    tables=TENANT_TABLES,
    platform_tables=(),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
    ),
    permissions=(
        *_record_kinds.RIGHTS,
        _right(SOURCE_READ, "See where rates come from."),
        _right(SOURCE_CHANGE, "Change rate sources."),
        _right(READ, "See exchange rates."),
        _right(CHANGE, "Enter and import exchange rates.", READ, SOURCE_READ),
        _right(_SETTINGS, "See and change exchange rate settings."),
    ),
    # Information only: without a source a person enters the rates.
    extension_points=(
        # an outside source's figures, kept as rates and nothing else
        ExtensionPoint(
            RATE_FEED,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("target", when="job", shown="asker:fx_policy.rate"),),
        ),
    ),
    jobs=(
        JobSpec(
            code="fx_policy.fetch_rates",
            handler="dotmac_fx_policy.rates:fetch_job",
            plane="tenant",
            interval_seconds=21600,
            description="Fetch the day's rates, where a source is connected.",
            permissions=(CHANGE,),
        ),
    ),
    setting_domains=(str(DOMAIN),),
    settings_groups=(SettingsGroup("fx_policy", _TITLE, order=59),),
    settings_pages=(
        SettingsPageSpec(
            code="fx_policy.rates",
            title=_TITLE,
            group="fx_policy",
            fields=(
                SettingsField(
                    str(DOMAIN),
                    "max_rate_age_days",
                    "number",
                    section="rates",
                    checks=(("accounting.revaluation.run",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN), "fetch_currencies", "text", section="rates", checks=()
                ),
                SettingsField(
                    str(DOMAIN),
                    "books_source",
                    "choice",
                    section="rates",
                    checks=(("fx_policy.rate.change",),),
                ),
            ),
            sections=(
                SettingsSection("rates", LocalizedText("fx_policy.rates", "Rates")),
            ),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
)

__all__ = ["module"]
