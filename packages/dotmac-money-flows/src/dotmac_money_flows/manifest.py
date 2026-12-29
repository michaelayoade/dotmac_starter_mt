"""Installable declaration for the tenant-plane money-flows composition."""

from typing import Any, Final

from dotmac_billing import SETUP_CHANGE, DocumentsRefused
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    EventHandlerSpec,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec, RunFailed, TaskSpec
from dotmac_kernel.lists import figure
from dotmac_kernel.modules import LinkRef, MoneyTable, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    APP_RESTORES_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    ROLE_RIGHTS_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.record_actions import Step, actions_of
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_payments import PURPOSES_POINT

from dotmac_money_flows import money_checks as _money_checks
from dotmac_money_flows import restored as _restored  # noqa: F401  (D-1555)
from dotmac_money_flows.account_holds import HOLDS
from dotmac_money_flows.arrangement_records import CUSTOMER_NAMES_POINT
from dotmac_money_flows.bank import BANK
from dotmac_money_flows.charging import (
    CHARGE_SOURCES_POINT,
    IN_USE_FROM,
    USED_DAYS_SOURCE,
    ChargeSource,
    bind_charge_documents,
)
from dotmac_money_flows.charging_switch import (
    CHARGE_BLOCKERS,
    CHARGE_PREVIEWS,
    DETAILS_IN_USE,
    WHY_NOTHING,
    ChargingSwitch,
    only_one,
)
from dotmac_money_flows.charging_switch import READ as CHARGING_READ
from dotmac_money_flows.charging_switch import STOP as CHARGING_STOP
from dotmac_money_flows.charging_switch import SWITCH as CHARGING_SWITCH
from dotmac_money_flows.continuations import (
    AfterCreditArgs,
    AfterSettlementArgs,
    AfterTermsArgs,
)
from dotmac_money_flows.contracts import FundedChargeRefused
from dotmac_money_flows.documents import (
    BANK_ENTRIES_POINT,
    ROAD_POINT,
    StandardDocuments,
)
from dotmac_money_flows.events import (
    EVENT_TYPES,
    FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE,
    FUNDED_CHARGE_REEVALUATE_EVENT_TYPE,
    FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE,
)
from dotmac_money_flows.health import (
    UNPRICED,
    UNPRICED_URGENT_DAYS,
)
from dotmac_money_flows.invoice_setup import (
    WAITING_READ,
    WAITING_RETRY,
    WAITING_STOP,
    WAITING_SYSTEM,
    WaitingCharge,
)
from dotmac_money_flows.jobs import BALANCE_AFTER, BalanceArgs, SettleArgs, SettledArgs
from dotmac_money_flows.ledger_compare import PARTNER as PROVIDER_BALANCES
from dotmac_money_flows.models import TENANT_TABLES
from dotmac_money_flows.order_funds import ReleaseOrderMoneyArgs
from dotmac_money_flows.order_port import TellOrderArgs
from dotmac_money_flows.period_port import PERIOD_POINT
from dotmac_money_flows.service_stops import NOTHING_STOPS
from dotmac_money_flows.settle import PURPOSES, RECEIVED_MONEY_PAYS
from dotmac_money_flows.stop_press import STOP_PRESS_POINT, STOP_WARNING_POINT
from dotmac_money_flows.stop_presses import STOPS_OFF, STOPS_ON
from dotmac_money_flows.stop_told import STOP_TOLD_POINT
from dotmac_money_flows.waiting import RetryArgs, StepArgs, wire

#: Every table this package may own. One table per flow; additive migrations
#: only. A table holds the common instance columns plus declared opaque
#: references matching ``^[a-z_]+_(id|ref)$`` and nothing else.
INSTANCE_TABLE_ALLOWLIST = frozenset({"settle_instances", "funded_charge_instances"})
#: One command for each declared action of this module's records.
_COMMANDS: Final = (
    "money_flows.charging_switch.switch_on",
    "money_flows.charging_switch.switch_off",
    "money_flows.money_waiting.stop_asking",
    *(
        f"money_flows.waiting_charge.{action}"
        for action in (
            "try_again",
            "bill_it",
            "stop",
            "charged",
            "withdraw",
            "lapse",
            "wait_again",
        )
    ),
)
#: The list of the charges that wait. No money is kept in it.
INVOICE_TABLES = frozenset({"waiting_charges"})
#: Whether the company charges by itself.
SWITCH_TABLES = frozenset({"charging_switches"})

#: What paying a waiting charge asks of billing.
_PAYS_WAITING: Final = (
    "billing.invoice.issue",
    "billing.payment.spread",
    "billing.funding.hold",
    "billing.funding.use",
    "billing.funding.release",
    "billing.tax.record",
    "billing.earmark.pass_on",  # an order's own money pays its charges
    "billing.goodwill.use",  # goodwill before the customer's own money
    "billing.goodwill.set_aside",
    "billing.goodwill.use_set_aside",
    "billing.goodwill.release_set_aside",
)

#: The records and everything else of the module, so that the variant with
#: billing accounts is built from the same and adds to it.
RESOURCES: Final = (
    resource(
        WaitingCharge,
        changes=False,
        cards=(
            figure(
                label=LocalizedText(
                    "money_flows.waiting.held", "Money held, invoice waiting"
                ),
                total="held",
            ),
        ),
    ),
    resource(
        ChargingSwitch,
        changes=False,
        computed=(WHY_NOTHING,),
        actions=(STOPS_ON, STOPS_OFF),
    ),
)
#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "received_money_pays_invoices": (),
    "unpriced_urgent_days": (),
}

DECLARED: Final[dict[str, Any]] = dict(  # noqa: C408 - read as the manifest
    code="money_flows",
    signals=(
        "money_flows.service_unpaid",
        "money_flows.service_paid",
        "money_flows.stop_planned",
        "money_flows.stops_resuming",
    ),
    keeps_money=True,
    still_open=(
        OpenWork(
            "settle_instances",
            "state IN ('refused', 'unapplied')",
            "payments received and not applied; ended by resolving them",
        ),
        OpenWork(
            "funded_charge_instances",
            "state IN ('pending', 'attention_required')",
            "charges due and not paid from the balance",
        ),
        OpenWork(
            "waiting_charges",
            "status IN ('waiting', 'never')",
            "charges with no invoice yet; ended by stopping them",
        ),
        OpenWork(
            "money_waiting",
            "status IN ('waiting', 'stopping')",
            "money waited for from a customer",
        ),
        OpenWork(
            "credit_pay_backs",
            "cancelled_at IS NULL AND (sent_on IS NULL OR bounced_at IS NOT NULL)",
            "credit to be paid back; ended by sending or cancelling it",
        ),
    ),
    version="0.1.0a5",
    core=False,
    setting_domains=("money_flows",),
    health_sections=(UNPRICED,),
    # it keeps the company's invoice details from being emptied while charging
    # the line under "What waits for me" where stops can give no notice
    works_with=("banking", "brand_profiles", "staff_workspace"),
    links=(
        LinkRef("dotmac_money_flows.banking_link:module", ("money_flows", "banking")),
        LinkRef(
            "dotmac_money_flows.customers_link:module", ("money_flows", "customers")
        ),
        LinkRef(
            "dotmac_money_flows.service_stops_link:module",
            ("money_flows", "services"),
        ),
    ),
    settings_pages=(
        SettingsPageSpec(
            code="money_flows.invoices",
            title=LocalizedText("money_flows.invoices.title", "Invoices from charges"),
            group="billing",
            fields=tuple(
                SettingsField(
                    "money_flows",
                    key,
                    widget,
                    section="money",
                    checks=_SETTING_CHECKS.get(key),
                )
                for key, widget in (
                    (RECEIVED_MONEY_PAYS.key, "switch"),
                    (UNPRICED_URGENT_DAYS.key, "text"),
                )
            ),
            sections=(
                SettingsSection(
                    "money",
                    LocalizedText("money_flows.invoices.section", "Invoices"),
                ),
            ),
            read=SETUP_CHANGE,
            manage=SETUP_CHANGE,
        ),
    ),
    # a role of its own name: nobody holds these until given them
    permissions=(
        PermissionSpec(
            CHARGING_SWITCH,
            "Switch charging on, and the prepaid stops. Whoever is given this is "
            "given Switch charging off too.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            CHARGING_STOP,
            "Switch charging off, and the prepaid stops.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            CHARGING_READ, "See whether charging is on.", default_roles=("admin",)
        ),
        PermissionSpec(
            _money_checks.RETRY,
            "Settle a payment again.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            WAITING_STOP,
            "Stop a waiting charge for good.",
            held_by_nobody=True,
        ),
        # who may stop a charge sees it: said here, as a sensitive right opens none
        PermissionSpec(
            WAITING_READ,
            "See charges waiting.",
            default_roles=("admin", WAITING_STOP),
        ),
        PermissionSpec(
            WAITING_SYSTEM,
            "Held by nobody: what the charge run notes on a waiting charge.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            WAITING_RETRY,
            "Try a waiting charge again.",
            default_roles=("admin",),
            opens=(WAITING_READ,),
        ),
    ),
    dependencies=(
        "billing",
        "durable_timers",
        "payments",
    ),
    short_code="mflows",
    migration_prefix="mf",
    migration_branch="money_flows",
    tables=(
        *TENANT_TABLES,
        "waiting_charges",
        "money_waiting",
        "credit_pay_backs",
        "credit_pay_back_lines",
        "credit_pay_back_sends",
        "charging_switches",
        "service_stop_marks",
    ),
    platform_tables=(),
    # "open", not "road": billing tells `hold_let_go` inside its own command
    money_tables=(
        MoneyTable(
            "funded_charge_instances",
            "open",
            writers=("dotmac_money_flows", "hold_let_go"),
            kind="money",
        ),
        MoneyTable(
            "settle_instances", "open", writers=("dotmac_money_flows",), kind="money"
        ),
        # the kernel asks a status for every table once one is stated
        MoneyTable(
            "waiting_charges",
            "open",
            writers=("dotmac_money_flows", "hold_let_go"),
            kind="money",
        ),
        *(
            MoneyTable(name, "open", writers=("dotmac_money_flows",), kind="money")
            for name in (
                "money_waiting",
                "charging_switches",
                "service_stop_marks",
                "credit_pay_back_sends",
            )
        ),
        # billing tells `_withdrawn` inside its bounce (D-2156)
        *(
            MoneyTable(
                name,
                "open",
                writers=("dotmac_money_flows", "pay_back_withdrawn"),
                kind="money",
            )
            for name in ("credit_pay_backs", "credit_pay_back_lines")
        ),
    ),
    # a module that states money tables lists its commands and what they record
    commands=_COMMANDS,
    audit_actions=_COMMANDS,
    lock_order=("waiting_charges", "money_waiting", "charging_switches"),
    requires=(
        MODULE_DATABASE_ROLES_V1.name,
        OUTBOX_RELAY_V1.name,
        # the switch is bound to the database's mark (mf_0018)
        APP_KEY_GUARD_V1.name,
        # the press names the roles that may switch charging on
        ROLE_RIGHTS_V1.name,
        # the press writes the stop switch (mf_0018)
        TENANT_SETTINGS_V1.name,
        # a charge asks whether the database was restored (mf_0021)
        APP_RESTORES_V1.name,
    ),
    outbox_event_types=EVENT_TYPES,
    tenant_requires=(TENANT_SCOPE_CATALOG_V1.name,),
    supported_plane_sets=((ModulePlane.TENANT,),),
    contributions=(
        Contribution(WORK_POINT, NOTHING_STOPS),
        Contribution(CHARGE_SOURCES_POINT, USED_DAYS_SOURCE),
        Contribution("billing.account_holds", Partner("money_flows", HOLDS)),
        Contribution("banking.compared_balances", PROVIDER_BALANCES),
        *(Contribution(PURPOSES_POINT, purpose) for purpose in PURPOSES),
        Contribution(
            "billing.service_in_use_from", Partner("money_flows", IN_USE_FROM)
        ),
        Contribution(
            "brand_profiles.details_in_use", Partner("money_flows", DETAILS_IN_USE)
        ),
        Contribution("billing.money_due", Partner("money_flows", BALANCE_AFTER)),
    ),
    # billing's commands this module runs, each asking its own right
    asks=(
        "billing.invoice.issue",
        "billing.invoice.credit",
        "billing.payment.receive",
        "billing.payment.spread",
        "billing.goodwill.use",
        "billing.funding.hold",
        "billing.goodwill.set_aside",
        "billing.funding.use",
        "billing.goodwill.use_set_aside",
        "billing.funding.release",
        "billing.goodwill.release_set_aside",
        "billing.earmark.hold",
        "billing.earmark.use",
        "billing.earmark.pass_on",
        "billing.tax.record",
        "billing.payout.book",
        "billing.payout.unbook",
    ),
    contract_version=2,
    # a pass over many waiting charges goes on where it stopped; the five-minute
    # run covers what is missed while the module is off
    event_handlers=tuple(
        EventHandlerSpec(
            event_type=event,
            name=f"money_flows.{task}",
            task=f"money_flows:{task}",
            after_absence="waiting_charges",
        )
        for event, task in (
            (FUNDED_CHARGE_REEVALUATE_EVENT_TYPE, "after_settlement"),
            (FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE, "after_terms"),
            (FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE, "after_credit"),
        )
    ),
    jobs=(
        JobSpec(
            code="waiting_charges",
            pausable=False,  # moves money: its time is fixed until it names hours
            handler="dotmac_money_flows.jobs:waiting_charges",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            hard_limit_seconds=3000,
            permissions=(
                "billing.invoice.issue",
                "billing.goodwill.use",
                "billing.payment.spread",
                "billing.funding.hold",
                "billing.goodwill.set_aside",
                "billing.funding.use",
                "billing.goodwill.use_set_aside",
                "billing.funding.release",
                "billing.goodwill.release_set_aside",
                "billing.tax.record",
                "billing.earmark.pass_on",
            ),
            description="Pay the charges that wait and ask for used days.",
        ),
    ),
    tasks=(
        TaskSpec(
            code="retry_charge",
            handler="dotmac_money_flows.waiting:retry_charge",
            args_model=RetryArgs,
            safe_to_repeat=True,  # a charge is taken once
            permissions=(
                "billing.invoice.issue",
                "billing.goodwill.use",
                "billing.payment.spread",
                "billing.funding.hold",
                "billing.goodwill.set_aside",
                "billing.funding.use",
                "billing.goodwill.use_set_aside",
                "billing.funding.release",
                "billing.goodwill.release_set_aside",
                "billing.tax.record",
                "billing.earmark.pass_on",
            ),
            description="Try one waiting charge again.",
        ),
        TaskSpec(
            code="waiting_step",
            handler="dotmac_money_flows.waiting:take_step",
            args_model=StepArgs,
            safe_to_repeat=True,  # a step already taken is skipped
            permissions=(WAITING_SYSTEM,),
            description="Note on a waiting charge what became of it.",
        ),
        TaskSpec(
            code="settled",
            handler="dotmac_money_flows.jobs:settled_funds",
            args_model=SettledArgs,
            safe_to_repeat=True,  # a charge is taken once
            permissions=_PAYS_WAITING,
            description="Pay the charges that wait, with money just settled.",
        ),
        TaskSpec(
            code="after_settlement",
            handler="dotmac_money_flows.continuations:after_settlement",
            args_model=AfterSettlementArgs,
            safe_to_repeat=True,  # a charge is taken once
            permissions=_PAYS_WAITING,
            description="Go on trying waiting charges with a payment's money.",
        ),
        TaskSpec(
            code="after_terms",
            handler="dotmac_money_flows.continuations:after_terms",
            args_model=AfterTermsArgs,
            safe_to_repeat=True,  # a charge is taken once
            permissions=_PAYS_WAITING,
            description="Go on checking waiting charges against changed terms.",
        ),
        TaskSpec(
            code="after_credit",
            handler="dotmac_money_flows.continuations:after_credit",
            args_model=AfterCreditArgs,
            safe_to_repeat=True,  # a charge is taken once
            permissions=_PAYS_WAITING,
            description="Go on trying waiting charges with the account's money.",
        ),
        TaskSpec(
            code="release_order_money",
            handler="dotmac_money_flows.order_funds:release_order_money",
            args_model=ReleaseOrderMoneyArgs,
            safe_to_repeat=True,  # freed money is not held any more
            permissions=("billing.earmark.pass_on",),
            description="Free what an order no longer needs of its money.",
        ),
        TaskSpec(
            code="balance",
            handler="dotmac_money_flows.jobs:balance",
            args_model=BalanceArgs,
            safe_to_repeat=True,  # a paid invoice is not paid again
            permissions=("billing.payment.spread", "billing.goodwill.use"),
            description="Pay open invoices from what lies on the account.",
        ),
        TaskSpec(
            code="settle",
            handler="dotmac_money_flows.jobs:settle",
            args_model=SettleArgs,
            safe_to_repeat=True,  # one settlement for one confirmation
            on_failed="settle_failed",
            permissions=(
                "billing.payment.receive",
                "billing.earmark.hold",  # money for an order is its deposit
                "billing.earmark.pass_on",
                "billing.goodwill.use",
                "billing.payment.spread",
                "billing.funding.hold",
                "billing.goodwill.set_aside",
                "billing.funding.use",
                "billing.goodwill.use_set_aside",
                "billing.funding.release",
                "billing.goodwill.release_set_aside",
                "billing.tax.record",
            ),
            description="Settle one confirmed payment.",
        ),
        TaskSpec(
            code="tell_order",
            handler="dotmac_money_flows.order_port:tell_order",
            args_model=TellOrderArgs,
            safe_to_repeat=True,  # the owner keeps one row for each thing said
            retry_on=(Exception,),
            max_attempts=12,
            on_failed="tell_order_failed",
            description="Tell the owner of an order what happened to its money.",
        ),
        TaskSpec(
            code="tell_order_failed",
            handler="dotmac_money_flows.order_port:tell_order_failed",
            args_model=RunFailed,
            retry_on=(Exception,),
            max_attempts=12,
            cancel="owner",
            safe_to_repeat=True,  # the same report once
            description="Keep that the owner of an order could not be told.",
        ),
        TaskSpec(
            code="settle_failed",
            handler="dotmac_money_flows.jobs:settle_failed",
            args_model=RunFailed,
            retry_on=(Exception,),
            max_attempts=12,
            cancel="owner",
            safe_to_repeat=True,  # the same row is written once
            description="Keep that a payment could not be settled.",
        ),
    ),
    extension_points=(
        # a charge whose owner is not there is refused (D-2107, D-2108)
        ExtensionPoint(
            CHARGE_SOURCES_POINT,
            ChargeSource,
            key="source_kind",
            absent=Absence.REFUSED,
            asks=(
                # used days ask the first charge's owner, who may refuse
                Ask(
                    "read",
                    when="save",
                    refusals=(FundedChargeRefused, DocumentsRefused),
                    shown="asker:money_flows.waiting_charge",
                ),
                Ask("begun", when="save", shown="nothing"),
                Ask("really_began", when="save", shown="nothing"),
                Ask("may_stop", when="save", shown="nothing"),
                Ask("stop_ends_billing", when="save", shown="nothing"),
                Ask("answered", when="save", writes=True, shown="nothing"),
                Ask("in_use_from", when="save", shown="nothing"),
                Ask("elsewhere_days", when="save", shown="nothing"),
            ),
        ),
        ExtensionPoint(
            STOP_PRESS_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("choose", when="save"),
                Ask("waiting", when="save"),
                Ask("numbers", when="save"),
            ),
        ),
        ExtensionPoint(
            STOP_WARNING_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("numbers", when="save", shown="asker:money_flows.charging"),
                Ask("services", when="save", shown="asker:money_flows.charging"),
            ),
        ),
        ExtensionPoint(
            STOP_TOLD_POINT,
            Partner,
            absent=Absence.LEFT_OUT,  # no answer: not told, so no stop
            # it decides whether a stop goes; the moment is shown nowhere
            asks=(Ask("free_from", when="save", shown="nothing"),),
        ),
        ExtensionPoint(
            CHARGE_PREVIEWS,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask(
                    "would_ask", when="save", shown="asker:money_flows.charging_switch"
                ),
            ),
        ),
        ExtensionPoint(
            CHARGE_BLOCKERS,
            Partner,
            # a sentence about what is not set up, to who switches charging on
            asks=(Ask("why_not", when="save", shown="asker:money_flows.charging"),),
        ),
        ExtensionPoint(
            CUSTOMER_NAMES_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(Ask("said", when="page"),),
        ),
        # with nobody there money stays unused; a hold let go waits (D-2110)
        ExtensionPoint(
            PERIOD_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("account", when="save", shown="nothing"),
                Ask("owed", when="save", writes="locks", shown="nothing"),
                Ask("held", when="save", writes=True, shown="nothing"),
                Ask("not_held", when="save", writes=True, shown="nothing"),
                Ask("let_go", when="save", writes=True, shown="nothing"),
                Ask("used", when="save", writes=True, shown="nothing"),
                Ask("still_held", when="job", shown="nothing"),
            ),
        ),
        ExtensionPoint(
            ROAD_POINT,
            Partner,
            asks=(Ask("quote", when="save"), Ask("agree", when="save", writes=True)),
        ),
        ExtensionPoint(BANK_ENTRIES_POINT, Partner),
        # bank lines and the notes of money, where banking is there
        # who sees: unsaid; a bank line is read by whoever may see that bank
        ExtensionPoint(
            BANK,
            Partner,
            single=True,
            absent=Absence.REFUSED,
            asks=(
                Ask("line", when="save"),
                Ask("noted", when="save"),
                Ask("locks_to_match", when="save"),
                Ask("locks_to_unmatch", when="save"),
                Ask("note_money_in", when="save", writes=True),
                Ask("accept", when="save", writes=True),
                Ask("undo_match", when="save", writes=True),
                Ask("withdraw", when="save", writes=True),
            ),
        ),
    ),
)
module = module_manifest(*RESOURCES, **DECLARED)

wire(module)
actions_of(
    ChargingSwitch,
    module=module,
    steps={"switch_on": Step(rule=only_one)},
)
# Bound where the module is composed; an application may bind its own after.
bind_charge_documents(StandardDocuments())

__all__ = ["INSTANCE_TABLE_ALLOWLIST", "module"]
