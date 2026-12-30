"""Manifest for usage rating."""

from dotmac_customers import (
    EVER_HAD_POINT,
    Named,
)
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
from dotmac_kernel.modules import MoneyTable
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.record_actions import actions_of
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from dotmac_money_flows import CHARGE_PREVIEWS, CHARGE_SOURCES_POINT

from dotmac_usage_rating import record_kinds as _record_kinds
from dotmac_usage_rating.buying import ALLOWANCE_STEPS
from dotmac_usage_rating.charges import (
    BOUGHT_SOURCE,
    CHARGE_SOURCE,
    PREVIEW,
)
from dotmac_usage_rating.definitions import APPROVE, BUY
from dotmac_usage_rating.hand_over import HandOver
from dotmac_usage_rating.models import (
    TENANT_TABLES,
    UsageAllowance,
    UsageCredit,
    UsageTopUp,
)
from dotmac_usage_rating.month_use import USED_SHARE, USED_SHARE_TEXT
from dotmac_usage_rating.pages import RESOURCES
from dotmac_usage_rating.periods import PAYERS_POINT, USE_POINT
from dotmac_usage_rating.unasked import unasked
from dotmac_usage_rating.unreadable import AUDIT_ASSIGNED, AUDIT_SET_ASIDE
from dotmac_usage_rating.unreadable import SECTION as _UNREADABLE

_SETTINGS = "usage_rating.settings.manage"
_TITLE = LocalizedText("usage_rating.settings.title", "Extra data")
_SECTION = LocalizedText("usage_rating.settings.charging", "Charging")

_ALLOWANCE_COMMANDS = tuple(
    f"usage_rating.usage_allowance.{code}"
    for code in ("buy_data", "differ", "end_allowance", "rejoin_plan")
)
module = module_manifest(
    *RESOURCES,
    code="usage_rating",
    works_with=("services", "template_studio", "subscriptions"),
    version="0.1.0a3",
    core=False,
    short_code="usage_rate",
    migration_prefix="ur",
    migration_branch="usage_rating",
    dependencies=("billing", "customers", "money_flows"),
    extension_points=(
        ExtensionPoint(
            USE_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("used_bytes", when="save"),
                Ask(
                    "unclear_bytes",
                    when="page",
                    shown="asker:usage_rating.usage_allowance",
                ),
                Ask("unread_days", when="page", shown="asker:usage_rating.usage_month"),
                Ask("others_days", when="save"),
                Ask("countable_from", when="save"),
                Ask("first_read", when="save"),
                Ask("read_up_to", when="save"),
                Ask("services", when="job"),
            ),
        ),
        ExtensionPoint(
            PAYERS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("payer", when="save"),
                Ask("elsewhere", when="save"),
                Ask("plan_id", when="save"),
                Ask("planned", when="job"),
            ),
        ),
    ),
    tables=TENANT_TABLES,
    platform_tables=(),
    commands=_ALLOWANCE_COMMANDS,
    audit_actions=(*_ALLOWANCE_COMMANDS, AUDIT_ASSIGNED, AUDIT_SET_ASIDE),
    health_sections=(_UNREADABLE,),
    words=(
        _TITLE,
        _SECTION,
        *audit_words(
            {
                "usage_rating.usage_allowance.buy_data": "Buy data: Data allowance",
                "usage_rating.usage_allowance.differ": (
                    "Give this service its own allowance: Data allowance"
                ),
                "usage_rating.usage_allowance.rejoin_plan": (
                    "Back to the plan: Data allowance"
                ),
                AUDIT_ASSIGNED: "It is this service: Rated usage",
                AUDIT_SET_ASIDE: "Do not charge: Rated usage",
            }
        ),
    ),
    lock_order=("usage_allowances", "usage_top_ups"),
    money_tables=(
        *(
            MoneyTable(name, "open", writers=("dotmac_usage_rating",), kind=kind)
            for name, kind in (
                ("rated_usage_obligations", "money"),
                ("usage_top_ups", "money"),
                ("usage_credits", "money"),
                ("usage_allowances", "quantity"),
                ("plan_allowances", "quantity"),
            )
        ),
        MoneyTable(
            "usage_months",
            "open",
            writers=("dotmac_usage_rating",),
            kind="quantity",
        ),
        MoneyTable(
            "rating_rules",
            "open",
            writers=("dotmac_usage_rating",),
            kind="money",
        ),
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
    setting_domains=("usage_rating",),
    settings_pages=(
        SettingsPageSpec(
            code="usage_rating.charging",
            title=_TITLE,
            group="billing",
            fields=(
                SettingsField(
                    "usage_rating",
                    "warn.at_percent",
                    "text",
                    section="charging",
                    checks=(),
                ),
                SettingsField(
                    "usage_rating",
                    "charge.on",
                    "switch",
                    section="charging",
                    checks=(),
                ),
                SettingsField(
                    "usage_rating",
                    "charge.from_day",
                    "text",
                    section="charging",
                    checks=(),
                ),
                SettingsField(
                    "usage_rating",
                    "period.grace_days",
                    "number",
                    section="charging",
                    checks=(),
                ),
                SettingsField(
                    "usage_rating",
                    "period.months_back",
                    "number",
                    section="charging",
                    checks=(),
                ),
                SettingsField(
                    "usage_rating",
                    "price.backdated",
                    "switch",
                    section="charging",
                    checks=(("usage_rating.price.write",),),
                    guards=True,
                ),
            ),
            sections=(SettingsSection("charging", _SECTION),),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    contributions=(
        Contribution(
            EVER_HAD_POINT,
            Partner(
                "usage_rating.allowances",
                Named(
                    "Usage allowances",
                    UsageAllowance.customer_id,
                    UsageTopUp.customer_id,
                    UsageCredit.customer_id,
                ),
            ),
        ),
        Contribution(CHARGE_SOURCES_POINT, CHARGE_SOURCE),
        Contribution("services.hand_over", Partner("usage_rating", HandOver())),
        Contribution(CHARGE_SOURCES_POINT, BOUGHT_SOURCE),
        Contribution(
            CHARGE_PREVIEWS, Partner("usage_rating", PREVIEW, part="usage charges")
        ),
        Contribution("subscriptions.unasked_use", Partner("usage_rating", unasked)),
        Contribution(NOTICE_DECLARATIONS_POINT, USED_SHARE),
        Contribution(MESSAGE_TEXTS_POINT, USED_SHARE_TEXT),
    ),
    permissions=(
        *_record_kinds.RIGHTS,
        PermissionSpec(
            code=_SETTINGS,
            description="See and change the settings of extra data.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=BUY,
            description="Buy extra data for a customer's service.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=APPROVE,
            description="Say yes to money given back or charged for a recount.",
            default_roles=("admin",),
        ),
    ),
    jobs=(
        JobSpec(
            code="warn_usage",
            handler="dotmac_usage_rating.month_use:warn_usage",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            description="Tell customers who passed a share of their data.",
        ),
        JobSpec(
            code="rate_usage",
            handler="dotmac_usage_rating.jobs:rate_periods",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            # asking a charge: money on the account pays it at once
            # funding.use and funding.release aren't reached today
            permissions=(
                "billing.invoice.issue",
                "billing.payment.spread",
                "billing.funding.hold",
                "billing.funding.use",
                "billing.funding.release",
                "billing.tax.record",
            ),
            description="Work out extra use of closed months.",
        ),
        JobSpec(
            code="settle_orders",
            handler="dotmac_usage_rating.jobs:settle_orders",
            plane=ModulePlane.TENANT,
            interval_seconds=60,
            mode="own_session",
            # asking a charge: money on the account pays it at once
            # funding.use and funding.release aren't reached today
            permissions=(
                "billing.invoice.issue",
                "billing.payment.spread",
                "billing.funding.hold",
                "billing.funding.use",
                "billing.funding.release",
                "billing.tax.record",
            ),
            description="Ask for bought data.",
        ),
    ),
)

actions_of(UsageAllowance, module=module, steps=ALLOWANCE_STEPS)

__all__ = ["module"]
