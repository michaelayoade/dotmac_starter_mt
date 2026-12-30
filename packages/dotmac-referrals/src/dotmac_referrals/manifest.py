"""Installable declaration for the tenant referral owner."""

from dotmac_kernel.contributions import ExtensionPoint, Partner
from dotmac_kernel.doctype_resource import module_manifest
from dotmac_kernel.modules import LinkRef, OpenWork
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.settings_pages import SettingsExempt

from dotmac_referrals.definitions import (
    CODE,
    PROGRAMME,
    REFERRAL,
    wire,
)
from dotmac_referrals.models import TABLES
from dotmac_referrals.reward import REWARDS_POINT
from dotmac_referrals.settings import SPECS

module = module_manifest(
    REFERRAL,
    PROGRAMME,
    CODE,
    code="referrals",
    keeps_money=True,
    still_open=(
        OpenWork(
            "referrals",
            "status IN ('waiting', 'qualified') "
            "OR reward_state IN ('waiting', 'approved')",
            "referrals or rewards not finished; ended by rewarding or rejecting",
        ),
    ),
    extension_points=(ExtensionPoint(REWARDS_POINT, Partner),),
    links=(
        # A reward is credit in billing, where it and customers run.
        LinkRef(
            "dotmac_referrals.billing_link:module",
            ("referrals", "billing", "customers", "party"),
        ),
        # a referral code typed on a lead form, where Sales runs
        LinkRef("dotmac_referrals.sales_link:module", ("referrals", "sales")),
    ),
    version="0.1.0a2",
    core=False,
    short_code="referrals",
    migration_prefix="rf",
    migration_branch="referrals",
    tables=TABLES,
    outbox_event_types=("referrals.reward.requested.v1",),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        OUTBOX_RELAY_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    audit_actions=(
        "referrals.referral.qualify",
        "referrals.referral.reject",
        "referrals.referral.reward",
        "referrals.referral.take_back",
    ),
    setting_domains=("referrals",),
    settings_exempt=tuple(
        SettingsExempt("referrals", spec.key, "page_owed") for spec in SPECS
    ),
)
wire(module)

__all__ = ["module"]
