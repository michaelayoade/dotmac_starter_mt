"""Selectable dual-plane manifest for the recurring-commercial owner: it
charges here, so it needs money flows. What every composition shares is in
`declared`; this file adds what asks, credits or answers money.

It is where the two modules meet, so it is the one file that names money flows:
what money flows is given, and what it answers to ``subscriptions.money``. Only
an application that composes both lists it."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Final

from dotmac_billing import DocumentsRefused, tax_on
from dotmac_kernel.contributions import Contribution, Partner
from dotmac_kernel.jobs import JobSpec, TaskSpec
from dotmac_kernel.modules import LinkRef
from dotmac_kernel.planes import ModulePlane
from dotmac_money_flows import (
    CHARGE_BLOCKERS as CHARGE_BLOCKERS,
)
from dotmac_money_flows import (
    CHARGE_PREVIEWS,
    CHARGE_SOURCES_POINT,
    PERIOD_POINT,
    STOP_TOLD_POINT,
    STOP_WARNING_POINT,
    ChargeSource,
    ChargeV1,
    FundedChargeRefused,
    PeriodOwed,
    RatedChargeKeyV1,
    SwitchedOff,
    WouldAsk,
    accounts_of,
    ask_for_charges,
    ask_for_next_period,
    begun_with,
    charge_state,
    charge_stopped,
    charging_from,
    covers_again,
    credit_unused,
    first_charging_from,
    free_to_hold,
    has_unpaid_invoices,
    hold_next_period,
    lock_account,
    may_charge,
    may_have_been_billed,
    may_stop_service,
    needs_period,
    next_period_asked,
    open_charges,
    prepaid_period_differs,
    recheck_waiting,
    release_next_period,
    service_access,
    shut_by_code,
    standing_charges,
    still_charging,
    stops_apply,
    stops_unheard,
    stops_without_warning,
    total_again,
    unused_money,
    waiting_in_order,
    waits_behind_services,
)

from dotmac_subscriptions.charged.charges import (
    answer_voided,
    charge_begun,
    elsewhere_days,
    in_use_from,
    may_stop_asking,
    read_charge,
    really_began,
    stop_ends_billing,
)
from dotmac_subscriptions.charging_preview import PREVIEW
from dotmac_subscriptions.declared import SETTINGS_RIGHT, base
from dotmac_subscriptions.definitions import ACTIVATE, CANCEL, SUSPEND
from dotmac_subscriptions.final_bill import FINAL_BILL
from dotmac_subscriptions.jobs import ChargeAccountArgs
from dotmac_subscriptions.money import MONEY_POINT
from dotmac_subscriptions.month import CREDITED_ITEMS, MONTH_ITEMS
from dotmac_subscriptions.next_period import OWNER
from dotmac_subscriptions.rows import SOURCE_KIND
from dotmac_subscriptions.stop_days import WARNING
from dotmac_subscriptions.stop_told_answer import TOLD

#: What money flows reads a subscription charge through.
CHARGE_SOURCE: Final = ChargeSource(
    source_kind=SOURCE_KIND,
    read=read_charge,
    may_stop=may_stop_asking,
    stop_ends_billing=stop_ends_billing,
    answered=answer_voided,
    in_use_from=in_use_from,
    elsewhere_days=elsewhere_days,
    begun=charge_begun,
    really_began=really_began,
)
#: Money flows' answers to ``subscriptions.money``, and its value objects.
MONEY: Final = SimpleNamespace(
    accounts_of=accounts_of,
    ask_for_charges=ask_for_charges,
    ask_for_next_period=ask_for_next_period,
    charge_state=charge_state,
    charge_stopped=charge_stopped,
    ChargeV1=ChargeV1,
    charging_from=charging_from,
    begun_with=begun_with,
    still_charging=still_charging,
    stops_apply=stops_apply,
    shut_by_code=shut_by_code,
    stops_unheard=stops_unheard,
    stops_without_warning=stops_without_warning,
    SwitchedOff=SwitchedOff,
    first_charging_from=first_charging_from,
    covers_again=covers_again,
    credit_unused=credit_unused,
    DocumentsRefused=DocumentsRefused,
    free_to_hold=free_to_hold,
    FundedChargeRefused=FundedChargeRefused,
    has_unpaid_invoices=has_unpaid_invoices,
    hold_next_period=hold_next_period,
    lock_account=lock_account,
    may_charge=may_charge,
    may_have_been_billed=may_have_been_billed,
    may_stop_service=may_stop_service,
    needs_period=needs_period,
    next_period_asked=next_period_asked,
    open_charges=open_charges,
    PeriodOwed=PeriodOwed,
    prepaid_period_differs=prepaid_period_differs,
    RatedChargeKeyV1=RatedChargeKeyV1,
    recheck_waiting=recheck_waiting,
    release_next_period=release_next_period,
    service_access=service_access,
    standing_charges=standing_charges,
    tax_on=tax_on,
    total_again=total_again,
    unused_money=unused_money,
    waiting_in_order=waiting_in_order,
    waits_behind_services=waits_behind_services,
    WouldAsk=WouldAsk,
)

_SHARED = {job.code: job for job in base.jobs}
#: lets go of what was held ahead when a service ends
_RELEASE = "billing.funding.release"
_CHECK = next(task for task in base.tasks if task.code == "check_next_period")

module = replace(
    base,
    tenant_dependencies=("money_flows", "billing"),
    links=(
        *base.links,
        LinkRef(
            "dotmac_subscriptions.renewal_line:module", ("services", "subscriptions")
        ),
        # what another system charged, said from a file
        LinkRef(
            "dotmac_subscriptions.handover_file:module", ("imports", "subscriptions")
        ),
    ),
    contributions=(
        *base.contributions,
        Contribution(MONEY_POINT, Partner("subscriptions", MONEY)),
        Contribution(CHARGE_SOURCES_POINT, CHARGE_SOURCE),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        Contribution("accounting.month_open_items", CREDITED_ITEMS),
        Contribution(
            CHARGE_PREVIEWS, Partner("subscriptions", PREVIEW, part="subscriptions")
        ),
        Contribution(
            STOP_WARNING_POINT,
            Partner("subscriptions", WARNING, part="subscriptions"),
        ),
        Contribution(
            STOP_TOLD_POINT,
            Partner("subscriptions", TOLD, part="subscriptions"),
        ),
        Contribution(PERIOD_POINT, Partner("subscriptions", OWNER)),
        Contribution("billing.final_bill", Partner("subscriptions", FINAL_BILL)),
    ),
    jobs=(
        _SHARED["movements"],
        JobSpec(
            code="credit_unused_days",
            pausable=False,  # moves money: its time is fixed until it names hours
            handler="dotmac_subscriptions.jobs:credit_unused_days",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            permissions=("billing.invoice.credit",),
            description="Credit days paid ahead of a service that ended.",
        ),
        JobSpec(
            code="settle_upgrades",
            handler="dotmac_subscriptions.jobs:settle_upgrades",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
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
            description="Apply upgrades once their difference is paid.",
        ),
        replace(_SHARED["planned_steps"], permissions=(CANCEL, SUSPEND, _RELEASE)),
        _SHARED["end_pauses"],
        replace(_SHARED["expire_subscriptions"], permissions=(CANCEL, _RELEASE)),
        JobSpec(
            code="charge_run",
            pausable=False,  # moves money: its time is fixed until it names hours
            handler="dotmac_subscriptions.jobs:charge_run",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            mode="own_session",
            hard_limit_seconds=3000,
            # To make a waiting service active once it is invoiced, and to end
            # one still waiting whose sold line was cancelled.
            # The credit: a change to a cheaper plan.
            # The rest: asking a charge. Money already on the account pays it
            # at once, so the run issues the invoice, holds and draws; a period
            # paid ahead is released and charged in the same save
            permissions=(
                ACTIVATE,
                CANCEL,
                "billing.invoice.credit",
                "billing.earmark.pass_on",
                "billing.invoice.issue",
                "billing.payment.spread",
                "billing.funding.hold",
                "billing.funding.use",
                "billing.funding.release",
                "billing.tax.record",
            ),
            description="Ask for the charges of services that are due.",
        ),
    ),
    tasks=(
        TaskSpec(
            code="charge_one_account",
            handler="dotmac_subscriptions.jobs:charge_one_account",
            args_model=ChargeAccountArgs,
            safe_to_repeat=True,  # a period is asked once
            # it makes a waiting service active and asks charges; asking a
            # charge: money on the account pays it at once, and a period paid
            # ahead is released and charged in the same save
            permissions=(
                ACTIVATE,
                CANCEL,
                "billing.invoice.credit",
                "billing.earmark.pass_on",
                "billing.invoice.issue",
                "billing.payment.spread",
                "billing.funding.hold",
                "billing.funding.use",
                "billing.funding.release",
                "billing.tax.record",
            ),
            description="Ask one account's charges after a payment bounced.",
        ),
        replace(_CHECK, permissions=(_RELEASE,)),  # it only lets a hold go
    ),
)
__all__ = ["SETTINGS_RIGHT", "module"]
