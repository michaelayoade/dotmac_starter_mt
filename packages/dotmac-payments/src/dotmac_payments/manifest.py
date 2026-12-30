from typing import Any, cast

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.modules import LinkRef, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.record_kind import ActionField
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.settings_pages import SettingsExempt
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText

from dotmac_payments import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_payments import record_kinds as _record_kinds  # noqa: F401
from dotmac_payments import service_types
from dotmac_payments.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_payments.capability_contracts import RESULTS as _ANSWERS
from dotmac_payments.connection_uses import HOLDS_CONNECTIONS
from dotmac_payments.models import TENANT_TABLES, PaymentReference, PaymentServiceType
from dotmac_payments.month import MONTH_ITEMS
from dotmac_payments.purposes import PURCHASE_FUNDING, PURPOSES_POINT, Purpose
from dotmac_payments.references import (
    FOR_PAYROLL,
    FOR_TAX,
    SUBJECT_POINT,
    account_choices,
    cancel,
    check,
    create,
    expire,
    hidden_from,
    mark_paid,
    owed_choices,
    recorded_by_hand,
)
from dotmac_payments.references_provider import REFERENCES
from dotmac_payments.report_datasets import CONFIRMATIONS, READ


def _said(code: str, text: str) -> LocalizedText:
    return LocalizedText(f"payments.{code}", text)


_CHANGE = "payments.reference.change"
REFERENCE_RECORDS = resource(
    cast(Any, PaymentReference),
    create=create,
    asks_rights=rights_where_installed("payroll.statutory.pay"),
    changes=False,
    barred=hidden_from,
    ask=(
        ActionField(
            "owed", _said("owed", "What is paid"), "select", options=owed_choices
        ),
        ActionField(
            "paying", _said("amount", "Amount"), "number", value_type="decimal"
        ),
        ActionField(
            "paid_from",
            _said("paid_from", "Bank account"),
            "select",
            options=account_choices,
        ),
        ActionField(
            "service_type",
            _said("agency", "Agency, from our list"),
            "select",
            options=service_types.choices,
        ),
        ActionField(
            "got",
            _said("got", "Reference already got (empty: ask for one)"),
            required=False,
        ),
    ),
    actions=(
        record_action(
            "check",
            _said("check", "Ask whether it is paid"),
            _CHANGE,
            check,
            confirm=_said("check_confirm", "A paid answer is kept and then booked."),
        ),
        record_action(
            "mark_paid",
            _said("mark_paid", "It was paid"),
            "payments.reference.mark_paid",
            mark_paid,
            ask=(
                ActionField("day", _said("day", "Paid on"), kind="date"),
                ActionField("why", _said("why", "Reason")),
                ActionField(
                    "paid_from",
                    _said("paid_from", "Bank account"),
                    "select",
                    options=account_choices,
                    required=False,
                ),
            ),
            confirm=_said("mark_paid_confirm", "It is booked as paid."),
        ),
        record_action(
            "recorded_by_hand",
            _said("recorded_by_hand", "Recorded by hand"),
            "payments.reference.mark_paid",
            recorded_by_hand,
            ask=(
                ActionField(
                    "recorded_as",
                    _said("recorded_as", "The payment it was recorded as"),
                ),
                ActionField("why", _said("why", "Reason")),
            ),
            confirm=_said("recorded_confirm", "Nothing is booked by this."),
        ),
        record_action(
            "cancel",
            _said("cancel", "Cancel"),
            _CHANGE,
            cancel,
            # needed only where the request was never answered
            ask=(
                ActionField("why", _said("why", "Reason"), required=False),
                ActionField("said_by", _said("said_by", "Who said so"), required=False),
            ),
            confirm=_said("cancel_confirm", "Nothing is booked."),
        ),
        record_action(
            "expired",
            _said("expired", "It has expired"),
            _CHANGE,
            expire,
            confirm=_said("expired_confirm", "Nothing is booked."),
        ),
    ),
)

SERVICE_TYPE_RECORDS = resource(
    cast(Any, PaymentServiceType),
    create=service_types.create,
    change=service_types.change,
    actions=(
        record_action(
            "confirm",
            _said("confirm_service_type", "Confirm"),
            "payments.service_type.change",
            service_types.confirm,
            ask=(ActionField("against", _said("compared_with", "Compared it with")),),
            # also again, when the connection turned from demo to live
            applies_to=lambda r: r.get("status") == "active",
            unavailable=_said("nothing_to_confirm", "It is stopped"),
            confirm=_said("confirm_confirm", "Money will be sent by this number."),
        ),
        record_action(
            "stop",
            _said("stop_service_type", "Stop using"),
            "payments.service_type.change",
            service_types.stop,
            applies_to=lambda r: r.get("status") == "active",
            unavailable=_said("stopped", "It is already stopped"),
            confirm=_said("stop_confirm", "Stop using this service type?"),
        ),
    ),
)

module = module_manifest(
    REFERENCE_RECORDS,
    SERVICE_TYPE_RECORDS,
    code="payments",
    keeps_money=True,
    still_open=(
        OpenWork(
            "payment_intents",
            "status = 'PENDING'",
            "payments started and not finished",
        ),
        OpenWork(
            "payment_transfer_proofs",
            "state = 'SUBMITTED'",
            "transfer proofs to be looked at; ended by accepting or rejecting",
        ),
        OpenWork(
            "payment_references",
            "status = 'waiting' OR (status = 'paid' AND booked_at IS NULL)",
            "payment numbers waiting for money, or paid and not booked",
            # only Payments can say they are paid: while one stands, whoever
            # records by hand may pay twice (D-1970)
            keeps_on=True,
            named_by="coalesce(number, order_id)",
        ),
        OpenWork(
            "payment_cash_outcomes",
            "state = 'ATTENTION_REQUIRED'",
            "provider answers that need a look",
        ),
        OpenWork(
            "refund_instructions",
            "NOT EXISTS (SELECT 1 FROM mod_payments.payment_cash_outcomes o "
            "WHERE o.instruction_id = refund_instructions.id "
            "AND o.state = 'OBSERVED')",
            "refunds instructed with no outcome yet",
        ),
        OpenWork(
            "provider_accounts",
            "answer IS NULL",
            "connections not yet said to be a merchant account or not",
        ),
        OpenWork(
            "provider_reports",
            "closed_at IS NULL",
            "provider reports not closed",
        ),
    ),
    version="0.1.0a4",
    core=False,
    # a role of its own name: nobody holds it until given it
    datasets=(CONFIRMATIONS,),
    permissions=(
        PermissionSpec(
            "payments.reference.read",
            "See payment references.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            _CHANGE,
            "Ask about and cancel payment references.",
            default_roles=("admin",),
            opens=("payments.reference.read",),
        ),
        PermissionSpec(
            "payments.reference.mark_paid",
            "Say by hand that a reference was paid.",
            default_roles=("admin",),
            opens=("payments.reference.read",),
        ),
        # a wrong number sends money elsewhere: nobody holds these until given
        # one right to see and to manage: a sensitive right opens nothing
        PermissionSpec(
            "payments.service_type.change",
            "See, list, confirm and stop service types.",
            default_roles=("payments.service_type.change",),
            sensitive=True,
        ),
        PermissionSpec(READ, "Read payments' lists for reports."),
        PermissionSpec(
            "payments.payout.read",
            "See what providers paid out.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            "payments.payout.record",
            # a right held by nobody opens no other: give the two together
            "Record or take back a provider's payout.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            "payments.provider_report.close",
            "Close what a provider said, once looked at.",
            default_roles=("payments.provider_report.close",),
        ),
    ),
    setting_domains=("payments",),
    settings_exempt=(
        SettingsExempt("payments", "payout_within_days", "page_owed"),
        SettingsExempt("payments", "reference_ask_minutes", "page_owed"),
        SettingsExempt("payments", "reference_watch_days", "page_owed"),
        SettingsExempt("payments", "payout_most_kept_percent", "page_owed"),
        SettingsExempt("payments", "report_open_days", "page_owed"),
        SettingsExempt("payments", "reference_payer_name", "page_owed"),
        SettingsExempt("payments", "reference_payer_email", "page_owed"),
        SettingsExempt("payments", "reference_payer_phone", "page_owed"),
        SettingsExempt("payments", "month_unbooked_reference", "page_owed"),
    ),
    short_code="payments",
    migration_prefix="pm",
    migration_branch="payments",
    tables=TENANT_TABLES,
    platform_tables=(),
    works_with=("accounting", "integration", "tax", "payroll"),
    contributions=(
        Contribution(
            "integration.capability_contracts",
            Partner("payments", (_ASKED_FOR, _ANSWERS)),
        ),
        Contribution("tax.references", FOR_TAX),
        Contribution("payroll.references", FOR_PAYROLL),
        # asked also while Payments is off: money may be on its way
        Contribution("tax.open_references", FOR_TAX),
        Contribution("payroll.open_references", FOR_PAYROLL),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        Contribution(PURPOSES_POINT, PURCHASE_FUNDING),
        # asked also while Payments is off: money may be on its way
        Contribution("integration.connection_uses", HOLDS_CONNECTIONS),
    ),
    links=(
        LinkRef("dotmac_payments.integration_link:module", ("payments", "integration")),
    ),
    extension_points=(
        ExtensionPoint(REFERENCES, Partner, single=True, absent=Absence.REFUSED),
        ExtensionPoint(
            SUBJECT_POINT,
            Partner,
            asks=(
                Ask("owed", when="save"),
                Ask("accounts", when="save"),
                Ask("wanted", when="save", writes="locks"),
                Ask("paid", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            PURPOSES_POINT,
            Purpose,
            asks=(
                Ask("check", when="save", shown="nothing"),
                Ask("settle", when="save", writes=True, shown="nothing"),
            ),
        ),
    ),
    outbox_event_types=(
        "payments.provider_cash.qualified.v1",
        "payments.merchant_context.accepted.v1",
        "payments.merchant_context.ended.v1",
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
)

__all__ = ["module"]
