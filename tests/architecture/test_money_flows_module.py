"""Structural guards for ``dotmac-money-flows`` (ST-1 composition rule).

Every rule is a pure function over source text or a schema description, so each
one is proved twice: once against the real package (must be clean) and once
against a planted violation (must be refused). A guard that has never been seen
to refuse is not evidence.
"""

from __future__ import annotations

import ast
import importlib
import inspect
import re
import sys
import tomllib
from collections.abc import Mapping
from pathlib import Path

import pytest
from dotmac_billing import BillingPorts, billing_commands
from dotmac_kernel.namespaces import MIGRATION_OWNER_LEDGER
from dotmac_money_flows import models
from dotmac_money_flows.manifest import (
    INSTANCE_TABLE_ALLOWLIST,
    module,
)

from scripts.module_edges import above_money_flows, link_lines, money_gate

ROOT = Path(__file__).resolve().parents[2]
PACKAGE_DIR = ROOT / "packages/dotmac-money-flows"
MODULE_ROOT = Path(inspect.getfile(models)).parent
MIGRATIONS = MODULE_ROOT / "migrations/versions"

# --- The named owner list (ST-1) -------------------------------------------
# Full surface: the owner's top-level ``__all__`` may be imported.
FULL_SURFACE_OWNERS = frozenset(
    {
        "dotmac_billing",
        "dotmac_payments",
        "dotmac_approvals",
        "dotmac_durable_timers",
        "dotmac_fulfillment",
        "dotmac_imports",
        # optional, and the customer's name: by name, for one file each
        "dotmac_banking",
        "dotmac_customers",
    }
)
# Contracts only: top-level ``__all__`` names, and none of them may be a function.
CONTRACT_ONLY_OWNERS = frozenset({"dotmac_collections", "dotmac_service_access_policy"})
OWNERS = FULL_SURFACE_OWNERS | CONTRACT_ONLY_OWNERS
SELF = "dotmac_money_flows"
KERNEL = "dotmac_kernel"
# Third-party roots the package itself needs (persistence only).
THIRD_PARTY_ROOTS = frozenset({"sqlalchemy", "alembic", "pydantic"})

# The one file a provider's money comes in by, and exactly what it alone may
# name of the integrator and of the standard library: no whole modules.
PROVIDER_FILE = "provider_money.py"
_PROVIDER = frozenset({PROVIDER_FILE})
INTEGRATOR_NAMES: Mapping[str, Mapping[str, frozenset[str]]] = {
    "dotmac_integration.flows": dict.fromkeys(
        ("CALLBACK_POINT", "CallbackSpec"), _PROVIDER
    ),
    "dotmac_integration.payment_state": dict.fromkeys(
        ("later_state", "FAILED", "UNKNOWN"), _PROVIDER
    ),
    "dotmac_integration.payments": {
        **dict.fromkeys(
            (
                "PaymentNotice",
                "PaymentRefused",
                "ProviderNotAnswering",
                "account_mark",
                "ask_reference",
                "connection_facts",
                "payment_connection",
                "payment_connections",
                "connection_on",
                "payment_notice",
                "payment_unknown",
                "start_payment",
            ),
            _PROVIDER,
        ),
        # the pay link reads how a start stands
        "payment_started": _PROVIDER | {"pay_link.py"},
    },
}
#: Stdlib modules allowed in named files only.
STDLIB_IN_FILES: Mapping[str, frozenset[str]] = {
    "decimal": frozenset(
        {
            PROVIDER_FILE,
            "charging.py",
            "bank_money.py",
            "charging_switch.py",
            "funded_charge.py",
            "invoice_setup.py",
            "order_funds.py",
            "order_port.py",
            "pay_back.py",
            "pay_back_models.py",
            "period_port.py",
            "waiting_money.py",
        }
    ),
    # a mark, kept and compared
    "hashlib": frozenset({"pay_link.py"}),
    # words of a bank text, never an amount
    "re": frozenset({"bank_money.py", PROVIDER_FILE}),
    "logging": frozenset({"funded_charge.py", "settle.py"}),
    "types": frozenset({"bank_money.py", "funded_charge.py", PROVIDER_FILE}),
}

# --- Schema vocabulary ------------------------------------------------------
REF_COLUMN = re.compile(r"^[a-z_]+_(id|ref)$")
FORBIDDEN_NAME_PARTS = (
    "amount",
    "balance",
    "total",
    "price",
    "money",
    "lease",
    "claim",
    "attempt",
    "retry",
    "scan",
    "dead_letter",
    "timer",
)
FORBIDDEN_COLUMN_TYPES = frozenset(
    {"Numeric", "Float", "DECIMAL", "NUMERIC", "REAL", "FLOAT", "Double", "DOUBLE"}
)

# --- Literal scan -----------------------------------------------------------
PRODUCT_TOKENS = frozenset(
    {
        "paystack",
        "flutterwave",
        "remita",
        "mono",
        "nira",
        "whatsapp",
        "meta",
        "linkedin",
        "traccar",
        "freeradius",
        "resend",
        "stripe",
        "paypal",
        "sub",
        "erp",
        "academy",
        "crm",
        "omni",
    }
)
IS_PRODUCT = re.compile(r"\bis_[a-z0-9]+\b")

# --- Forbidden and allowlisted owner calls ----------------------------------
FORBIDDEN_DECISION = re.compile(r"^record_[a-z_]*_decision$")
ALWAYS_FORBIDDEN = frozenset({"seal_opening_lane", "issue_document", "IssueDocument"})
# DEFAULT-DENY for the owners that carry money and approval authority. Any name
# imported from one of these owners that is not listed here is refused, so a new
# owner command (``reverse_*``, ``refund_*`` ...) is unreachable until a reviewer
# adds it deliberately. Values are the flows modules (paths relative to the
# package source root) permitted to use the name; ``"*"`` means any flows module.
DEFAULT_DENY_OWNERS = frozenset(
    {
        "dotmac_billing",
        "dotmac_approvals",
        "dotmac_payments",
        "dotmac_service_access_policy",
        "dotmac_banking",
        "dotmac_customers",
    }
)
ANY_MODULE = frozenset({"*"})
# D2: the one module that funds a prepaid charge from account credit and issues
# its invoice. The account terms and funding availability reads are shared with
# Settle (see FUNDED_CHARGE_AND_SETTLE below).
FUNDED_CHARGE_ONLY = frozenset({"funded_charge.py"})
# The one entry point for asking a charge: postpaid is invoiced there.
CHARGING_ONLY = frozenset({"charging.py"})
# The one road a provider's money comes in by.
PROVIDER_ONLY = frozenset({"provider_money.py"})
# One order's money, asked by a person.
ORDERS_ONLY = frozenset({"orders.py"})
# An order's own money freed to pay its own charges (D-573).
ORDER_FUNDS_ONLY = frozenset({"order_funds.py"})
# Paying unused credit back: the requests, asked and recorded by a person.
PAY_BACK_ONLY = frozenset({"pay_back.py"})
# GAP-3: Settle also takes the account lock (get_funding_availability) and reads
# the account terms and the balance to pay a new postpaid invoice. Read-only
# names; the single widening beyond FundedCharge.
FUNDED_CHARGE_AND_SETTLE = frozenset({"funded_charge.py", "settle.py"})
# GAP-3 / GAP-L1 dating: only the private ``_credit_dating.py`` reads the account
# statement (read-only, one account, no lock) to find the newest credit that
# reached the account; Settle and FundedCharge call it and never read the
# statement themselves.
CREDIT_DATING_ONLY = frozenset({"_credit_dating.py"})
# W04 PR-C: Settle re-reads the withholding release / discharge record from Billing
# to verify the trigger it is handed (read-only reads of immutable evidence).
SETTLE_ONLY = frozenset({"settle.py"})
# The §2.6 owner calls F1 will use, plus the contract types they need. PR C may
# narrow this to modules; PR E adds the F3/F5 modules to the restricted names.
OWNER_NAME_ALLOWLIST: Mapping[str, frozenset[str]] = {
    # billing asks the request's side of paying back: read-only (D-2209)
    "IS_OUT": frozenset({"pay_back.py"}),
    "ON_RESTORED": frozenset({"pay_back.py"}),
    "owed_of": frozenset({"pay_back.py"}),
    # banking's own commands, each asking the person's banking right and locking
    # for itself (D-1004, the money architect's word), named by the link alone:
    # bank_money.py asks the ``money_flows.bank`` point and refuses where
    # banking is left out or off. ``money_line`` asks ``ask_private`` itself
    **dict.fromkeys(
        (
            "money_line",
            "locks_to_match",
            "locks_to_unmatch",
            "record_cash_observation",
            "CashObservationInput",
            "StatementLineDirection",
            "accept_match",
            "MatchInput",
            "undo_match",
            "withdraw_cash_observation",
            "standing_observation",
        ),
        frozenset({"banking_link.py"}),
    ),
    # the signed-in person's own customer accounts, by name and number
    "get_account": frozenset({"customers_link.py"}),
    "get_confirmed_cash_v1": ANY_MODULE,
    "open_amount": ANY_MODULE,  # a read-only SQL expression over one invoice
    "GetConfirmedCashV1": ANY_MODULE,
    "get_payment_intent_v1": ANY_MODULE,
    "GetPaymentIntentV1": ANY_MODULE,
    "get_document_exposure": ANY_MODULE,
    "invoices_kept_from_customer": {"settle.py"},
    "list_open_receivable_documents": ANY_MODULE,
    "OpenReceivableDocumentV1": ANY_MODULE,
    "AcceptSettlementV1": ANY_MODULE,
    "AcceptWithholdingDischarge": ANY_MODULE,
    "SettlementFundingLane": ANY_MODULE,
    "BillingRuleViolation": ANY_MODULE,
    # caught so one charge of a run is kept waiting, not the account's run undone
    "BillingConflict": CHARGING_ONLY,
    # F2 FundedCharge (D2) reads these and nothing else beyond the restricted
    # commands below. Each is a deliberate, single-module entry.
    # documents.py: the terms of the day
    "get_effective_account_terms": FUNDED_CHARGE_AND_SETTLE
    | CHARGING_ONLY
    | frozenset({"documents.py"}),
    "get_billed_charge": CHARGING_ONLY | FUNDED_CHARGE_ONLY,
    "get_charge_tax_terms": CHARGING_ONLY,
    "bounces_since": frozenset({"jobs.py"}),
    "BEING_PAID": frozenset({"provider_money.py"}),
    "tell_bounced": frozenset({"jobs.py"}),
    # Billing's money is written only through its commands.
    "billing_commands": frozenset(
        {"_billing_road.py", "bank_money.py", "provider_money.py"}
    )
    | PAY_BACK_ONLY,
    # A provider's money: what Payments keeps of it, and the holder's account
    # in another currency.
    "ProviderAsk": PROVIDER_ONLY,
    "ProviderSaid": PROVIDER_ONLY,
    "accept_slip": PROVIDER_ONLY,
    "asks_to_check": PROVIDER_ONLY,
    "close_provider_report": PROVIDER_ONLY,
    "expire_old_asks": PROVIDER_ONLY,
    "waiting_money": PROVIDER_ONLY,
    "keep_asking": PROVIDER_ONLY,
    "note_asked": PROVIDER_ONLY,
    "note_not_there": PROVIDER_ONLY,
    "note_provider_state": PROVIDER_ONLY,
    "open_provider_ask": PROVIDER_ONLY,
    # the pay link reads what is already asked for one invoice, and Settle notes
    # on the money that somebody else than the customer started the ask
    "open_asks": frozenset({"pay_link.py", "provider_money.py", "period_port.py"}),
    "paid_by_another": SETTLE_ONLY,
    "open_report": PROVIDER_ONLY,
    "provider_ask": PROVIDER_ONLY,
    "provider_reported": PROVIDER_ONLY,
    "record_provider_report": PROVIDER_ONLY,
    "reported_of": PROVIDER_ONLY,
    "slip_waiting": PROVIDER_ONLY,
    "submit_slip": PROVIDER_ONLY,
    "take_provider_answer": PROVIDER_ONLY,
    "take_provider_refund": PROVIDER_ONLY,
    # money matched to the invoice the person names, by billing's command
    "put_on_invoice": frozenset({"bank_money.py"}),
    "refund_in_doubt": PROVIDER_ONLY,
    "end_reports_like": PROVIDER_ONLY,
    "waiting_for_account": PROVIDER_ONLY,
    "end_dispute_reports": PROVIDER_ONLY,
    "held_elsewhere": PROVIDER_ONLY,
    "refund_word": PROVIDER_ONLY,
    "accounts_of_same_holder": PROVIDER_ONLY,
    # arrangement_portal.py: the signed-in customer's own accounts only
    "accounts_of_customer": PROVIDER_ONLY | frozenset({"arrangement_portal.py"}),
    "goodwill_of_customer": PROVIDER_ONLY,
    "money_of_customer": PROVIDER_ONLY,
    # a payment on its way, a provider's payouts, what waiting money pays first
    "Payout": frozenset({"payouts.py"}),
    # names only: what the provider comparison's money check says it reads
    "PROVIDER_MONEY_TABLES_OF_BILLING": frozenset({"banking_link.py"}),
    "PAYOUT_BOOKING_TABLES": frozenset({"money_checks.py"}),
    "PAYOUT_TABLES": frozenset({"money_checks.py"}),
    "PROVIDER_MONEY_TABLES_OF_PAYMENTS": frozenset({"banking_link.py"}),
    # reads only: a provider's figures against the books, and the payout checks
    "booked_payouts": frozenset({"ledger_compare.py", "money_checks.py"}),
    "cash_account_of": frozenset({"ledger_compare.py"}),
    "settlements_in_a_bank": frozenset({"ledger_compare.py"}),
    "settlements_recorded": frozenset({"ledger_compare.py"}),
    "provider_currencies": frozenset({"ledger_compare.py"}),
    "provider_position": frozenset({"ledger_compare.py"}),
    "payout_standings": frozenset({"money_checks.py"}),
    "record_provider_payout": frozenset({"payouts.py"}),
    "what_is_paid_first": frozenset({"funded_charge.py"}),
    "provider_has_payment": frozenset({"chasing_partner.py"}),
    "keep_confirmation": PROVIDER_ONLY,
    "received_as": PROVIDER_ONLY,
    "paid_twice_days": PROVIDER_ONLY,
    "paid_twice_words": PROVIDER_ONLY,
    "BillingPorts": PAY_BACK_ONLY
    | frozenset({"_billing_road.py", "settle.py", "bank_money.py", "provider_money.py"})
    | FUNDED_CHARGE_ONLY
    | CHARGING_ONLY
    | ORDERS_ONLY
    | ORDER_FUNDS_ONLY,
    # Values handed to billing's commands.
    "AllocationCommand": ORDERS_ONLY,
    "ApplyAvailableCreditCommand": FUNDED_CHARGE_AND_SETTLE,
    "CorrectSettlementEarmarkV1": ORDER_FUNDS_ONLY,
    "EarmarkCorrectionVerificationRequestV1": ORDER_FUNDS_ONLY,
    "EarmarkCorrectionVerificationV1": ORDER_FUNDS_ONLY,
    "PassOnEarmarkV1": ORDER_FUNDS_ONLY,
    "ReleaseEarmarkV1": ORDER_FUNDS_ONLY,
    "SetAsideV1": ORDER_FUNDS_ONLY,
    "set_aside_for_target": ORDER_FUNDS_ONLY,
    "released_as": frozenset({"order_port.py"}),
    "released_under": ORDER_FUNDS_ONLY,
    "ApplyNonCashCredit": frozenset({"settle.py", "funded_charge.py"}),
    "loose_goodwill": frozenset({"settle.py", "funded_charge.py"}),
    "ClaimWithholding": FUNDED_CHARGE_ONLY,
    "CreditInvoice": CHARGING_ONLY | ORDERS_ONLY,
    "GiveMoneyBack": frozenset({"bank_money.py"}),
    # filled in here (moved from orders.py), judged by the earmark command
    "EarmarkSettlementV1": frozenset({"_order_hold.py"}),
    "SettlementEarmarkTargetV1": frozenset({"_order_hold.py"}),
    # Reads.
    "SaleMoneyV1": ORDERS_ONLY,
    "money_of_sale": ORDERS_ONLY,
    "currency_accounts_of_customer": CHARGING_ONLY,
    "HELD_FOR_CHARGE": FUNDED_CHARGE_ONLY,
    # period_port.py: the money of the next period, held and let go by
    # billing's command
    "HoldMoney": FUNDED_CHARGE_ONLY | frozenset({"period_port.py"}),
    "HoldGoodwill": FUNDED_CHARGE_ONLY,
    "UseHeldGoodwill": FUNDED_CHARGE_ONLY,
    "ReleaseHeldGoodwill": FUNDED_CHARGE_ONLY,
    "ON_LET_GO": FUNDED_CHARGE_ONLY,
    "ReleaseHeldMoney": FUNDED_CHARGE_ONLY | frozenset({"period_port.py"}),
    "UseHeldMoney": FUNDED_CHARGE_ONLY,
    # a read, stricter than the unused money (D-599)
    # A decision only under the account's lock; without it for words only.
    "free_money": PAY_BACK_ONLY
    | ORDER_FUNDS_ONLY
    | frozenset({"charging.py", "period_port.py", "funded_charge.py"}),
    "hold_amount": FUNDED_CHARGE_ONLY,
    "open_holds": frozenset({"period_port.py"}),
    "expected_withholding": FUNDED_CHARGE_ONLY,
    "AskPayBack": PAY_BACK_ONLY,
    "CancelPayBack": PAY_BACK_ONLY,
    "Payable": PAY_BACK_ONLY,
    "PayBackReturned": PAY_BACK_ONLY,
    "PayBackSent": PAY_BACK_ONLY,
    "ON_WITHDRAWN": PAY_BACK_ONLY,
    "account_facts": PAY_BACK_ONLY,
    "account_of_settlement": PAY_BACK_ONLY,
    "lock_accounts": PAY_BACK_ONLY,
    "payable": PAY_BACK_ONLY,
    "standing_paid": PAY_BACK_ONLY,
    "charge_is_covered": FUNDED_CHARGE_ONLY,
    "get_withholding_component_position": FUNDED_CHARGE_ONLY,
    # account_holds.py: paid days that moved
    "get_paid_time_changes": CHARGING_ONLY | frozenset({"jobs.py", "account_holds.py"}),
    "BilledChargeV1": CHARGING_ONLY,
    "AccountTermsV1": FUNDED_CHARGE_ONLY,
    # charging.py takes the account's lock
    "get_funding_availability": FUNDED_CHARGE_AND_SETTLE | CHARGING_ONLY,
    "GetFundingAvailabilityV1": FUNDED_CHARGE_AND_SETTLE | CHARGING_ONLY,
    "get_account_statement": CREDIT_DATING_ONLY,
    "GetAccountStatementV1": CREDIT_DATING_ONLY,
    # jobs.py reads again what it was told
    "get_withholding_release": SETTLE_ONLY | frozenset({"jobs.py"}),
    "get_withholding_discharge_record": SETTLE_ONLY | frozenset({"jobs.py"}),
    "get_confirmed_settlement": FUNDED_CHARGE_ONLY,
    "GetConfirmedSettlementV1": FUNDED_CHARGE_ONLY,
    # What a paper says besides the charge is billing's (FC01, M2): these say
    # it, refuse in words and read the company's choice; none writes money.
    "DocumentsRefused": frozenset(
        {
            "charging.py",
            "documents.py",
            "funded_charge.py",
            "health.py",
            "jobs.py",
            "manifest.py",
            "pay_back.py",
            "waiting.py",
            "waiting_money.py",
        }
    ),
    **dict.fromkeys(
        (
            "EXEMPT",
            "Numbers",
            "paid_by",
            "parties",
            "series_of",
            "tax_on",
            "taxed_of",
            "taxes",
        ),
        frozenset({"documents.py"}),
    ),
    "SETUP_CHANGE": frozenset({"manifest.py", "service_stops.py"}),
    "missing_details": frozenset({"charging_switch.py"}),
    "offered_accounts": frozenset({"own_payments.py", "pay_link.py"}),
    # documents.py writes the invoice's input; billing's command issues it
    "IssueRatedInvoiceV3": FUNDED_CHARGE_ONLY
    | CHARGING_ONLY
    | frozenset({"documents.py"}),
    "ObligationSourceRegistry": CHARGING_ONLY,
    "NumberingProvider": CHARGING_ONLY,
    # Owner refusals are caught here to record attention (one module).
    # bank_money.py catches it to refuse in words
    "BillingError": PAY_BACK_ONLY | FUNDED_CHARGE_ONLY | frozenset({"bank_money.py"}),
    # --- D-939: judged name by name, each for exactly the file named --------
    # Values money flows fills in and an owner's command judges: the one
    # place that writes the invoice's input; billing's command issues it.
    "AcceptRatedObligationV3": frozenset({"documents.py"}),
    "DueDateBasisStatus": frozenset({"documents.py"}),
    "DueDateBasisV1": frozenset({"documents.py"}),
    "PresentationAssetReferenceV1": frozenset({"documents.py"}),
    "ServicePeriodEvidenceV1": frozenset({"documents.py"}),
    "ServicePeriodStatus": frozenset({"documents.py"}),
    # Reads: whose account, no money.
    "customer_of_account": frozenset({"documents.py", "waiting_money.py"}),
    # The terms of the day.
    "payment_days_at": frozenset({"documents.py"}),
    # The terms of the day.
    "first_default_terms_from": frozenset({"settle.py"}),
    # What keeps an account from closing.
    "invoices_of_account": frozenset({"provider_money.py"}),
    # What the customer is asked; stricter than the open amount.
    "still_to_pay": frozenset({"provider_money.py", "settle.py"}),
    # The signed-in customer's own accounts only.
    "account_brief": frozenset({"arrangement_portal.py"}),
    # Reads; settlements_that_paid for words only, never for a decision;
    # bind_pay_link is a place billing offers.
    "invoice_facts": frozenset({"pay_link.py"}),
    "settlements_that_paid": frozenset({"pay_link.py"}),
    "NO_PAYING": frozenset({"pay_link.py"}),
    "bind_pay_link": frozenset({"pay_link.py"}),
    # Reads; accounts are locked first (`also_locks`).
    "matching_account": frozenset({"bank_money.py"}),
    "payment_to_match": frozenset({"bank_money.py"}),
    "payment_used": frozenset({"bank_money.py"}),
    "accounts_paid_from": frozenset({"bank_money.py"}),
    "accounts_to_lock": frozenset({"bank_money.py"}),
    # Does the order's payment still stand.
    "payment_stands": frozenset({"order_port.py"}),
    # Showing only.
    "read_funding_availability": frozenset({"charging.py"}),
    # Payments' own command, which asks payments.payout.record itself.
    "withdraw_provider_payout": frozenset({"payouts.py"}),
    # A place the owner offers; adds itself once.
    "ON_TAKEN_BACK": frozenset({"order_port.py"}),
    # A place the owner offers; adds itself once.
    "VOID_ANSWERS": frozenset({"void_answer.py"}),
    # Billing sends one message per amount.
    "tell_short": frozenset({"waiting_money.py"}),
    # A place Payments offers.
    "PURPOSES_POINT": frozenset({"manifest.py"}),
    # A place Payments offers.
    "Purpose": frozenset({"settle.py"}),
    "purpose_rule": frozenset({"settle.py"}),
    # A read of Payments.
    "asked_twice": frozenset({"provider_money.py"}),
    # Taken from the owner's top, no longer from inside it.
    "account_is_closed": frozenset({"charging.py"}),
    # Taken from the owner's top, no longer from inside it.
    # Taken from the owner's top, no longer from inside it.
    "confirmations_for": frozenset({"pay_link.py"}),
    "open_asks_many": frozenset({"pay_link.py"}),
    "received_for": frozenset({"pay_link.py"}),
    # Taken from the owner's top, no longer from inside it.
    "confirmed_ids": frozenset({"period_port.py"}),
    # Money of a month, named one by one by the money architect (D-1141).
    "NameBank": frozenset({"bank_money.py"}),
    "bank_namings_by": frozenset({"bank_money.py"}),
    "given_back": frozenset({"bank_money.py"}),
    "payment_bank_of": frozenset({"bank_money.py"}),
    "BookPayout": frozenset({"payouts.py"}),
    "UnbookPayout": frozenset({"payouts.py"}),
    "payout_booking_standing": frozenset({"payouts.py"}),
    "payout_of": frozenset({"payouts.py"}),
    "hold_payout": frozenset({"payouts.py"}),
    "hold_provider_payouts": frozenset({"payouts.py"}),
    "may_be_taken_off": frozenset({"payouts.py"}),
    "also_on_another_account": frozenset({"payouts.py"}),
    "account_answer": PROVIDER_ONLY,
    "payment_said": PROVIDER_ONLY,
    "account_connections": PROVIDER_ONLY,
    "account_question_open": frozenset({"payouts.py"}),
    "note_not_booked": frozenset({"payouts.py"}),
    "accepted_slip_v1": frozenset({"settle.py"}),
    "ConfirmationSource": frozenset({"settle.py"}),
    "noted_bank": frozenset({"provider_money.py", "settle.py"}),
    "AcceptSettlementV2": frozenset({"bank_money.py", "settle.py"}),
}
# Owner commands only specific flows may touch. Nothing exists yet, so each set
# is empty. PR E adds the F3 module(s) to the first group and the F5 module to
# the reversal group. Reversals are only ever of settlement-acceptance groups;
# the module allowlist is the static enforcement, the group-kind check belongs to
# the F5 behaviour tests.
F3_ONLY_CALLERS: frozenset[str] = frozenset()
F5_REVERSAL_CALLERS: frozenset[str] = frozenset()
# C2a: F1 pays whole invoices from the balance, so Settle may draw available
# credit; D2 adds FundedCharge, which pays its own charge the same way. Nothing
# else may draw credit.
# These two build the command's input; no flows module calls a billing writer.
CREDIT_DRAW_CALLERS: frozenset[str] = frozenset({"settle.py", "funded_charge.py"})
ISSUE_CALLERS: frozenset[str] = frozenset()
# Q-F: releasing an expected withholding is a staff Tax correction on Billing,
# never a flow. No money-flows module may call it.
WITHHOLDING_RELEASE_CALLERS: frozenset[str] = frozenset()
# R8: a post-seal opening late item is recorded or reversed on Billing by the actor
# that holds the permission, never by a flow. No money-flows module may call it.
OPENING_LATE_ITEM_CALLERS: frozenset[str] = frozenset()
RESTRICTED_CALLERS: Mapping[str, frozenset[str]] = {
    "apply_available_credit": frozenset(),
    "ApplyAvailableCreditCommand": CREDIT_DRAW_CALLERS,
    "issue_rated_invoice": ISSUE_CALLERS,
    "void_document": F3_ONLY_CALLERS,
    "grant_non_cash_credit": F3_ONLY_CALLERS,
    "issue_credit_note": F3_ONLY_CALLERS,
    "reverse_posting_group": F5_REVERSAL_CALLERS,
    "reverse_cash_credit_draw": F5_REVERSAL_CALLERS,
    "reverse_non_cash_credit_application": F5_REVERSAL_CALLERS,
    "reverse_withholding_discharge": F5_REVERSAL_CALLERS,
    "release_withholding_component": WITHHOLDING_RELEASE_CALLERS,
    "reverse_withholding_release": WITHHOLDING_RELEASE_CALLERS,
    "record_opening_late_debit": OPENING_LATE_ITEM_CALLERS,
    "record_opening_late_credit": OPENING_LATE_ITEM_CALLERS,
    "reverse_opening_late_item": OPENING_LATE_ITEM_CALLERS,
}
FORBIDDEN_BUILTINS = frozenset(
    {
        "__import__",
        "eval",
        "exec",
        "globals",
        "vars",
        "locals",
        "compile",
        "breakpoint",
    }
)
# Dunder names and attributes are how introspection walks around every other
# guard (``x.__class__.__subclasses__()``, ``__builtins__``, ``__dict__``). Only
# these module-plumbing names are allowed.
ALLOWED_DUNDERS = frozenset({"__all__", "__version__", "__future__"})
# The one structural allowance: SQLAlchemy's declarative mapping needs these two
# assigned in an ORM class body. Assignment only, in ``models.py`` only; never a
# read, never anywhere else.
DECLARATIVE_DUNDERS = frozenset({"__tablename__", "__table_args__"})
DECLARATIVE_MODULE = "models.py"
# The other one: the Alembic lineage locator resolves its own directory from
# ``__file__``. That file, and only that name in it, is exempt.
LOCATOR_MODULE = "migrations/__init__.py"
LOCATOR_DUNDERS = frozenset({"__file__"})
_DUNDER = re.compile(r"^__\w+__$")
# Standard-library modules the package may import. ``importlib`` and ``sys`` are
# deliberately absent: they are how a guard is walked around.
STDLIB_ALLOWED = frozenset(
    {
        "__future__",
        "typing",
        "dataclasses",
        "enum",
        "uuid",
        "collections",
        "datetime",
        "pathlib",
        # GAP-5: a pure stdlib time-zone lookup (reads tzdata only), used by the
        # private period verifier. Own commit, for architect sign-off.
        "zoneinfo",
    }
)


def _source_files(directory: Path = MODULE_ROOT) -> list[Path]:
    return sorted(path for path in directory.rglob("*.py"))


def _relative(path: Path) -> str:
    return path.relative_to(MODULE_ROOT).as_posix()


def _owner_all(owner: str) -> frozenset[str] | None:
    """The owner's top-level ``__all__``, read from source; None if unavailable."""
    init = ROOT / "packages" / owner.replace("_", "-") / "src" / owner / "__init__.py"
    if not init.is_file():
        return None
    for node in ast.parse(init.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "__all__" for t in node.targets
        ):
            return frozenset(ast.literal_eval(node.value))
    return None


def _is_function_export(owner: str, name: str) -> bool:
    exported = getattr(importlib.import_module(owner), name, None)
    return inspect.isroutine(exported)


# --- Rule 1: imports --------------------------------------------------------
#: Functions a contracts-only owner offers as its contract, each in named files.
CONTRACT_FUNCTIONS: Mapping[tuple[str, str], frozenset[str]] = {}


def import_violations(source: str, file: str = "") -> list[str]:
    problems: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root, _, rest = alias.name.partition(".")
                problems.extend(_module_problems(root, rest, None, file))
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                continue  # relative: inside this package
            if node.module is None:
                continue
            root, _, rest = node.module.partition(".")
            names = [alias.name for alias in node.names]
            if "*" in names:
                problems.append(f"from {node.module} import *: name what you import")
            problems.extend(_module_problems(root, rest, names, file))
    return problems


def _module_problems(
    root: str, rest: str, names: list[str] | None, file: str = ""
) -> list[str]:
    if root in sys.stdlib_module_names or root == "__future__":
        if root in STDLIB_ALLOWED or file in STDLIB_IN_FILES.get(root, ()):
            return []
        return [f"imports stdlib module {root}: not on the allowed list"]
    if root == SELF or root in THIRD_PARTY_ROOTS:
        return []
    allowed = INTEGRATOR_NAMES.get(f"{root}.{rest}")
    if allowed is not None:
        open_here = {name for name, files in allowed.items() if file in files}
        if not open_here:
            return [f"imports {root}.{rest}: not from this file"]
        if names is None:
            return [f"import {root}.{rest}: import named public names instead"]
        return [
            f"{root}.{rest}.{name} is not allowed"
            for name in names
            if name not in open_here
        ]
    if root == KERNEL:
        if any(part.startswith("_") for part in rest.split(".") if part):
            return [f"imports a private kernel module: {KERNEL}.{rest}"]
        return []
    if root in OWNERS:
        if rest:
            return [f"imports {root}.{rest}: only the top-level public surface"]
        if names is None:
            return [f"import {root}: import named public names instead"]
        public = _owner_all(root)
        if public is None:
            return [f"{root} exposes no resolvable top-level __all__"]
        problems = []
        for name in names:
            if name not in public:
                problems.append(f"{name} is not in {root}.__all__")
            elif (
                root in CONTRACT_ONLY_OWNERS
                and _is_function_export(root, name)
                and file not in CONTRACT_FUNCTIONS.get((root, name), ())
            ):
                problems.append(f"{root}.{name} is a function; contracts only")
        return problems
    return [f"imports {root}: not the kernel, a named owner or persistence"]


# --- Rule 2: tables and columns --------------------------------------------
def schema_violations(
    tables: Mapping[str, Mapping[str, str]],
    allowlist: frozenset[str] = INSTANCE_TABLE_ALLOWLIST,
) -> list[str]:
    """``tables`` maps table name to ``{column: sqlalchemy type name}``."""
    problems: list[str] = []
    for table, columns in tables.items():
        if table not in allowlist:
            problems.append(f"table {table} is not in INSTANCE_TABLE_ALLOWLIST")
        for name in (table, *columns):
            lowered = name.lower()
            for part in FORBIDDEN_NAME_PARTS:
                if part in lowered:
                    problems.append(f"{table}.{name} contains forbidden word {part!r}")
        for column, type_name in columns.items():
            if column not in models.COMMON_COLUMNS and not REF_COLUMN.match(column):
                problems.append(
                    f"{table}.{column} is neither a common column nor an _id/_ref"
                )
            if type_name in FORBIDDEN_COLUMN_TYPES:
                problems.append(f"{table}.{column} has money-capable type {type_name}")
        missing = set(models.COMMON_COLUMNS) - set(columns)
        if missing:
            problems.append(f"{table} lacks common columns {sorted(missing)}")
    return problems


# Money-flows keeps no position: what is owed, paid, unused or held is billing's,
# asked when it is needed. So every number column of its tables says what it is,
# **asked** (a person typed it for this record) or a **copy** (naming the column
# with the record it was copied from), and nothing is ever added to a stored one.
POSITION_NAME_PARTS = ("balance", "total", "price")


def amount_violations(
    tables: Mapping[str, Mapping[str, tuple[str, dict]]],
) -> list[str]:
    """``tables``: table -> {column: (sqlalchemy type name, column info)}."""
    problems: list[str] = []
    for table, columns in tables.items():
        for name, (type_name, info) in columns.items():
            if any(part in name.lower() for part in POSITION_NAME_PARTS):
                problems.append(f"{table}.{name} names a position")
            if type_name not in FORBIDDEN_COLUMN_TYPES:
                continue
            source = info.get("copy_of")
            if source is None and info.get("amount") != "asked":
                problems.append(f"{table}.{name} says neither asked nor copy_of")
            elif source is not None and source not in columns:
                problems.append(f"{table}.{name}: copy_of {source} is no column")
    return problems


def running_total_violations(source: str, columns: frozenset[str]) -> list[str]:
    """An assignment of an amount column that reads the same column."""

    def reads(value: ast.AST, column: str) -> bool:
        return any(
            isinstance(n, ast.Attribute) and n.attr == column for n in ast.walk(value)
        )

    problems: list[str] = []
    for node in ast.walk(ast.parse(source)):
        written: list[tuple[str, ast.AST | None]] = []
        if isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Attribute):
            written = [(node.target.attr, None)]
        elif isinstance(node, ast.Assign):
            written = [
                (t.attr, node.value)
                for t in node.targets
                if isinstance(t, ast.Attribute)
            ]
        elif isinstance(node, ast.Call) and _call_name(node) == "values":
            written = [(k.arg or "", k.value) for k in node.keywords]
        problems.extend(
            f"line {node.lineno}: {column} is added to"
            for column, value in written
            if column in columns and (value is None or reads(value, column))
        )
    return problems


def _module_tables() -> dict[str, dict[str, tuple[str, dict]]]:
    """Every table of the module's schema, as the manifest's imports map them."""
    return {
        table.name: {c.name: (type(c.type).__name__, c.info) for c in table.columns}
        for table in models.TENANT_MODELS[0].metadata.tables.values()
        if table.schema == module.db_schema
    }


def _orm_schema() -> dict[str, dict[str, str]]:
    return {
        model.__table__.name: {
            column.name: type(column.type).__name__
            for column in model.__table__.columns
        }
        for model in models.TENANT_MODELS
    }


def _call_name(node: ast.Call) -> str:
    func = node.func
    return func.attr if isinstance(func, ast.Attribute) else getattr(func, "id", "")


def _type_name(node: ast.expr) -> str:
    target = node.func if isinstance(node, ast.Call) else node
    return (
        target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", "")
    )


def migration_schema(source: str) -> dict[str, dict[str, str]]:
    found: dict[str, dict[str, str]] = {}
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and _call_name(node) == "create_table"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ):
            columns: dict[str, str] = {}
            for inner in ast.walk(node):
                if (
                    isinstance(inner, ast.Call)
                    and _call_name(inner) == "Column"
                    and len(inner.args) >= 2
                    and isinstance(inner.args[0], ast.Constant)
                ):
                    columns[inner.args[0].value] = _type_name(inner.args[1])
            found[node.args[0].value] = columns
    return found


def migration_added_columns(source: str) -> dict[str, dict[str, str]]:
    """Columns an ``add_column`` call adds: table -> {column: type}."""
    found: dict[str, dict[str, str]] = {}
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.Call)
            and _call_name(node) == "add_column"
            and len(node.args) >= 2
            and isinstance(node.args[0], ast.Constant)
        ):
            column = node.args[1]
            if (
                isinstance(column, ast.Call)
                and _call_name(column) == "Column"
                and len(column.args) >= 2
                and isinstance(column.args[0], ast.Constant)
            ):
                found.setdefault(node.args[0].value, {})[column.args[0].value] = (
                    _type_name(column.args[1])
                )
    return found


def added_column_violations(added: Mapping[str, Mapping[str, str]]) -> list[str]:
    """An added column obeys the same vocabulary as a created one."""
    problems: list[str] = []
    for table, columns in added.items():
        if table not in INSTANCE_TABLE_ALLOWLIST:
            problems.append(f"table {table} is not in INSTANCE_TABLE_ALLOWLIST")
        for column, type_name in columns.items():
            for part in FORBIDDEN_NAME_PARTS:
                if part in column.lower():
                    problems.append(
                        f"{table}.{column} contains forbidden word {part!r}"
                    )
            if not REF_COLUMN.match(column):
                problems.append(f"{table}.{column} is not an _id/_ref column")
            if type_name in FORBIDDEN_COLUMN_TYPES:
                problems.append(f"{table}.{column} has money-capable type {type_name}")
    return problems


def foreign_key_violations(source: str) -> list[str]:
    """Only the kernel tenants table and this package's own schema may be targets."""
    problems: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            value = node.value
            if re.fullmatch(r"[a-z_]+\.[a-z_]+(\.[a-z_]+)?", value) and (
                value.startswith("mod_") or value.startswith("public.")
            ):
                allowed = value == "public.tenants.id" or value.startswith(
                    f"{models.SCHEMA}."
                )
                if "." in value and value.count(".") == 2 and not allowed:
                    problems.append(f"foreign key target {value} is another owner's")
    return problems


def migration_security_violations(source: str, *, creates: bool = True) -> list[str]:
    """DELETE and GRANT ALL are refused everywhere; FORCE RLS where a table is made."""
    text = re.sub(r"\s+", " ", source)
    problems = []
    if creates and "FORCE ROW LEVEL SECURITY" not in text:
        problems.append("row level security is not forced")
    if re.search(r"GRANT [^;]*\bDELETE\b[^;]*TO app_user", text):
        problems.append("the runtime role is granted DELETE")
    if "GRANT ALL" in text.upper():
        problems.append("GRANT ALL is not permitted")
    return problems


# --- Rule 3: literal scan ---------------------------------------------------
def literal_violations(source: str) -> list[str]:
    problems: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom | ast.Import):
            continue
        text = None
        if isinstance(node, ast.Name):
            text = node.id
        elif isinstance(node, ast.Attribute):
            text = node.attr
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
        elif isinstance(node, ast.FunctionDef | ast.ClassDef):
            text = node.name
        if text is None:
            continue
        spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", text).lower()
        tokens = re.split(r"[^a-z0-9]+", spaced)
        for token in tokens:
            if token in PRODUCT_TOKENS:
                problems.append(f"product or provider literal {token!r} in {text!r}")
        if IS_PRODUCT.search(spaced) and any(t in PRODUCT_TOKENS for t in tokens):
            problems.append(f"is_<product> branch {text!r}")
    return problems


# --- Rule 4: no transaction control, no wall clock, no dynamic escape -------
_CONTROL_ATTRS = frozenset({"commit", "rollback", "begin_nested", "connect"})
_SESSION_FACTORIES = frozenset(
    {"Session", "sessionmaker", "scoped_session", "create_engine"}
)
# zoneinfo calls that change where the tz database comes from or throw its cache
# away: a time-zone lookup may only read, never reconfigure (GAP-5).
_TZ_ESCAPES = frozenset({"reset_tzpath", "clear_cache", "from_file"})
_TRANSACTION_WORDS = re.compile(r"\b(COMMIT|ROLLBACK|SAVEPOINT|BEGIN)\b", re.IGNORECASE)
_CLOCKS = frozenset(
    {
        "datetime.now",
        "datetime.utcnow",
        "datetime.today",
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.datetime.today",
        "datetime.date.today",
        "time.time",
        "time.time_ns",
        "time.monotonic",
        "time.monotonic_ns",
        "time.perf_counter",
        "time.perf_counter_ns",
    }
)


def _aliases(tree: ast.AST) -> dict[str, str]:
    """Map every locally bound import name to its fully qualified dotted name."""
    mapping: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mapping[alias.asname or alias.name.split(".")[0]] = (
                    alias.name if alias.asname else alias.name.split(".")[0]
                )
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            for alias in node.names:
                mapping[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return mapping


def _dotted(node: ast.expr, aliases: Mapping[str, str]) -> str | None:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(aliases.get(node.id, node.id))
    return ".".join(reversed(parts))


def _docstring_nodes(tree: ast.AST) -> set[int]:
    found: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(
            node, ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef
        ):
            body = node.body
            if (
                body
                and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)
            ):
                found.add(id(body[0].value))
    return found


def transaction_and_clock_violations(
    source: str, *, in_migration: bool = False
) -> list[str]:
    """Transaction control, wall-clock and dynamic-escape rule.

    ``in_migration`` exempts the string-literal scan only: a migration's SQL
    legitimately contains plpgsql ``BEGIN``. Attribute and clock checks still run.
    """
    tree = ast.parse(source)
    aliases = _aliases(tree)
    docstrings = _docstring_nodes(tree)
    problems: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if node.attr in _CONTROL_ATTRS:
                problems.append(
                    f".{node.attr} is transaction control; the caller owns it"
                )
            if node.attr in {"utcnow", "today"}:
                problems.append(f".{node.attr} reads the clock; instants are inputs")
            if node.attr in _TZ_ESCAPES:
                problems.append(f".{node.attr} reconfigures the tz database")
        if isinstance(node, ast.Name) and node.id in _TZ_ESCAPES:
            problems.append(f"{node.id} reconfigures the tz database")
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                # Whatever the alias: ``from zoneinfo import reset_tzpath as r``.
                if alias.name in _TZ_ESCAPES:
                    problems.append(
                        f"imports {alias.name}: reconfigures the tz database"
                    )
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value in _TZ_ESCAPES
            and id(node) not in docstrings
        ):
            # ``getattr(zoneinfo, "reset_tzpath")`` and any other by-name lookup.
            problems.append(f"{node.value!r} named as a string reaches the tz database")
        if isinstance(node, ast.Attribute | ast.Name):
            dotted = _dotted(node, aliases)
            if dotted in _CLOCKS:
                problems.append(f"{dotted} reads the clock; instants are inputs")
        if isinstance(node, ast.Call):
            target = _dotted(node.func, aliases)
            if target and target.rsplit(".", 1)[-1] in _SESSION_FACTORIES:
                problems.append(f"{target}( opens its own session or engine")
            func = node.func
            if isinstance(func, ast.Name) and func.id in {"getattr", "setattr"}:
                name_arg = node.args[1] if len(node.args) > 1 else None
                if not (
                    isinstance(name_arg, ast.Constant)
                    and isinstance(name_arg.value, str)
                ):
                    problems.append(f"{func.id} with a non-literal attribute name")
        if isinstance(node, ast.Name) and node.id in FORBIDDEN_BUILTINS:
            problems.append(f"builtin {node.id} is a way around the guards")
        if (
            not in_migration
            and isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and _TRANSACTION_WORDS.search(node.value)
        ):
            problems.append(
                f"string literal mentions transaction control: {node.value!r}"
            )
    return problems


def dunder_violations(source: str, relative_path: str = "") -> list[str]:
    """Refuse every dunder name, attribute, definition, keyword or string.

    Docstrings are exempt. ``__all__``, ``__version__`` and ``__future__`` are
    allowed; the two declarative table names are allowed only as class-body
    assignment targets in ``models.py``.
    """
    tree = ast.parse(source)
    docstrings = _docstring_nodes(tree)
    declarative: set[int] = set()
    if relative_path == DECLARATIVE_MODULE:
        for cls in ast.walk(tree):
            if not isinstance(cls, ast.ClassDef):
                continue
            for statement in cls.body:
                if isinstance(statement, ast.Assign):
                    targets = list(statement.targets)
                elif isinstance(statement, ast.AnnAssign):
                    targets = [statement.target]
                else:
                    continue
                declarative.update(
                    id(target)
                    for target in targets
                    if isinstance(target, ast.Name) and target.id in DECLARATIVE_DUNDERS
                )
    problems: list[str] = []
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Name):
            names.append(node.id)
        elif isinstance(node, ast.Attribute):
            names.append(node.attr)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.append(node.name)
        elif isinstance(node, ast.arg):
            names.append(node.arg)
        elif isinstance(node, ast.keyword) and node.arg:
            names.append(node.arg)
        elif isinstance(node, ast.alias):
            names.extend(part for part in node.name.split("."))
            if node.asname:
                names.append(node.asname)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.extend(node.module.split("."))
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
        ):
            names.append(node.value)
        for name in names:
            if (
                _DUNDER.match(name)
                and name not in ALLOWED_DUNDERS
                and id(node) not in declarative
                and not (relative_path == LOCATOR_MODULE and name in LOCATOR_DUNDERS)
            ):
                problems.append(f"dunder {name!r} is a way around the guards")
    return problems


# --- Rule 6: forbidden and restricted owner calls ---------------------------
def referenced_names(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Name):
            names.add(node.id)
        elif isinstance(node, ast.Attribute):
            names.add(node.attr)
        elif isinstance(node, ast.alias):
            names.add(node.name.rsplit(".", 1)[-1])
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            names.add(node.value)
    return names


def _owner_imports(source: str) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if (
            isinstance(node, ast.ImportFrom)
            and not node.level
            and node.module in DEFAULT_DENY_OWNERS
        ):
            names.update(alias.name for alias in node.names)
    return names


def _permitted(callers: frozenset[str] | None, relative_path: str) -> bool:
    return callers is not None and ("*" in callers or relative_path in callers)


def forbidden_call_violations(source: str, relative_path: str) -> list[str]:
    problems: list[str] = []
    for name in sorted(_owner_imports(source)):
        if name == "*" or not _permitted(
            {**OWNER_NAME_ALLOWLIST, **RESTRICTED_CALLERS}.get(name), relative_path
        ):
            problems.append(
                f"{name}: not on the owner-call allowlist for {relative_path} "
                "(default deny)"
            )
    for name in sorted(referenced_names(source)):
        if FORBIDDEN_DECISION.match(name):
            problems.append(
                f"{name}: the checker is always a human via the assembly; "
                "flows never record a decision"
            )
        elif name in ALWAYS_FORBIDDEN:
            problems.append(f"{name}: not callable from flows")
        elif name in RESTRICTED_CALLERS and not _permitted(
            RESTRICTED_CALLERS[name], relative_path
        ):
            problems.append(f"{name}: not permitted in {relative_path}")
    return problems


# --- Rule 6b: billing commands given by their code (D-961) ------------------
# A command given by code imports no name, so rule 6 can't see it. A file that
# takes one of the roads to billing's commands may write a command's code only
# where this list names the file for it. DEFAULT-DENY, one file at a time.
# Declared as the money architect's table (D-961); another file or code: ask.
COMMAND_CALLERS: Mapping[str, frozenset[str]] = {
    f"billing.{code}": frozenset(files.split())
    for code, files in (
        ("earmark.hold", "_order_hold.py"),
        ("earmark.use", "orders.py"),
        ("earmark.pass_on", "order_funds.py"),
        ("payment.receive", "bank_money.py orders.py provider_money.py settle.py"),
        ("payment.bounce", "bank_money.py"),
        ("payment.spread", "bank_money.py funded_charge.py settle.py"),
        ("invoice.issue", "charging.py funded_charge.py"),
        ("invoice.credit", "charging.py orders.py"),
        ("funding.hold", "funded_charge.py period_port.py"),
        ("funding.release", "funded_charge.py period_port.py"),
        ("funding.use", "funded_charge.py"),
        ("tax.record", "funded_charge.py settle.py"),
        ("goodwill.use", "funded_charge.py settle.py"),
        ("goodwill.set_aside", "funded_charge.py"),
        ("goodwill.use_set_aside", "funded_charge.py"),
        ("goodwill.release_set_aside", "funded_charge.py"),
        ("pay_back.ask", "pay_back.py"),
        ("pay_back.paid", "pay_back.py"),
        ("pay_back.returned", "pay_back.py"),
        ("pay_back.cancel", "pay_back.py"),
        ("payout.book", "payouts.py"),
        ("payout.unbook", "payouts.py"),
        ("payment.name_bank", "bank_money.py"),
    )
}
#: Files that may hand a command on by a variable (their own wrapper).
COMMAND_BY_VARIABLE: frozenset[str] = frozenset(
    {"_billing_road.py", "bank_money.py", "funded_charge.py", "pay_back.py"}
)
#: The two roads, and the wrappers in front of them: taken from anywhere.
COMMAND_ROADS = frozenset(
    {"run_billing", "billing_commands", "_billing_road", "_billing", "_funded_billing"}
)
#: Where a code is the name of a right that is asked, not a command given.
_RIGHT_KEYWORDS = frozenset({"right", "code", "permission", "permissions"})
_RIGHT_CALLS = frozenset({"_may"})


def _billing_command_codes() -> frozenset[str]:
    return frozenset(billing_commands(BillingPorts()))


def _codes_given(tree: ast.AST, codes: frozenset[str]) -> set[str]:
    """Every command code written in the file, but not where it names a right."""
    rights: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg in _RIGHT_KEYWORDS:
            rights.update(id(inner) for inner in ast.walk(node.value))
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id in _RIGHT_CALLS:
                for given in node.args:
                    rights.update(id(inner) for inner in ast.walk(given))
    return {
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value in codes
        and id(node) not in rights
    }


def _by_variable(tree: ast.AST) -> bool:
    """A command chosen by something that is not a written code or a constant
    of the module, or a code put together from pieces."""
    constants = {
        target.id
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign | ast.AnnAssign)
        and isinstance(node.value, ast.Constant)
        for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
        if isinstance(target, ast.Name) and target.id.isupper()
    }

    def written(node: ast.expr) -> bool:
        return isinstance(node, ast.Constant) or (
            isinstance(node, ast.Name) and node.id in constants
        )

    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and _dotted(node.func, {}) in (
            "run_billing",
            "_billing_road.run_billing",
        ):
            if len(node.args) < 3 or not written(node.args[2]):
                return True
        if isinstance(node, ast.Subscript) and "commands" in ast.unparse(node.value):
            if not written(node.slice):
                return True
        if isinstance(node, ast.JoinedStr) and ast.unparse(node).startswith(
            ("f'billing.", 'f"billing.')
        ):
            return True
    return False


def command_violations(
    source: str, relative_path: str, codes: frozenset[str]
) -> list[str]:
    if not referenced_names(source) & COMMAND_ROADS:
        return []
    tree = ast.parse(source)
    problems = [
        f"{code}: not on the command list for {relative_path} (default deny)"
        for code in sorted(_codes_given(tree, codes))
        if relative_path not in COMMAND_CALLERS.get(code, frozenset())
    ]
    if relative_path not in COMMAND_BY_VARIABLE and _by_variable(tree):
        problems.append(f"{relative_path}: hands a billing command on by a variable")
    return problems


# =============================== real tree ==================================
def test_manifest_declares_a_tenant_only_money_flows_lineage() -> None:
    assert module.code == "money_flows"
    assert module.short_code == "mflows"
    assert module.migration_prefix == "mf"
    assert module.migration_branch == "money_flows"
    assert module.db_schema == "mod_mflows"
    assert module.platform_tables == ()
    assert [
        tuple(p.value for p in planes) for planes in module.supported_plane_sets
    ] == [("tenant",)]
    assert set(models.TENANT_TABLES) == set(INSTANCE_TABLE_ALLOWLIST)
    # The bank receipts (mf_0010) are listed by the manifest composed with
    # banking (`with_accounts`), not by this one
    assert set(module.tables) == set(_module_tables()) - {
        "bank_receipts",
        "bank_receipt_parts",
    }
    assert set(module.outbox_event_types) == {
        "money_flows.settle.settled.v1",
        "money_flows.settle.attention.v1",
        "money_flows.funded_charge.discharged.v1",
        "money_flows.funded_charge.attention.v1",
        "money_flows.funded_charge.access.v1",
        "money_flows.funded_charge.reevaluate.v1",
        "money_flows.funded_charge.terms_recheck.v1",
        "money_flows.funded_charge.credit_recheck.v1",
    }
    assert set(module.requires) == {
        "module_database_roles.v1",
        "outbox_relay.v1",
        "app_key_guard.v1",
        "role_rights.v1",
        "tenant_settings.v1",
    }
    assert module.tenant_requires == ("tenant_scope_catalog.v1",)


def test_the_physical_identity_does_not_collide_with_an_allocated_owner() -> None:
    for row in MIGRATION_OWNER_LEDGER:
        if row.owner == "money_flows":
            assert (row.prefix, row.branch_label, row.db_schema) == (
                "mf",
                "money_flows",
                "mod_mflows",
            )
        else:
            assert row.prefix != "mf"
            assert row.branch_label != "money_flows"
            assert row.db_schema != "mod_mflows"


def test_package_version_surfaces_agree() -> None:
    pyproject = tomllib.loads((PACKAGE_DIR / "pyproject.toml").read_text())
    version = pyproject["tool"]["poetry"]["version"]
    import dotmac_money_flows

    assert version == module.version == dotmac_money_flows.__version__ == "0.1.0a5"


def test_public_surface_is_the_settle_and_funded_charge_contract() -> None:
    import dotmac_money_flows

    assert set(dotmac_money_flows.__all__) == {
        "AccountCreditChangedV1",
        "AccountTermsChangedV1",
        "BalanceAppliedOutcomeV1",
        "BalancePassFailed",
        "CHARGE_BLOCKERS",
        "CHARGE_PREVIEWS",
        "STOP_WARNING_POINT",
        "CHARGE_SOURCES_POINT",
        "ChargeAnswerV1",
        "ChargeBlocker",
        "ChargeDocuments",
        "ChargePreview",
        "ChargeSource",
        "ChargeV1",
        "CreditRecheckOutcomeV1",
        "DEFAULT_ACCEPTED_SOURCES",
        "DepositApplication",
        "DocumentsRefused",
        "FUNDED_CHARGE_ACCESS_EVENT_TYPE",
        "FUNDED_CHARGE_ATTENTION_EVENT_TYPE",
        "FUNDED_CHARGE_CREDIT_RECHECK_EVENT_TYPE",
        "FUNDED_CHARGE_DEFINITION_VERSION",
        "FUNDED_CHARGE_DISCHARGED_EVENT_TYPE",
        "FUNDED_CHARGE_REEVALUATE_EVENT_TYPE",
        "FUNDED_CHARGE_TERMS_RECHECK_EVENT_TYPE",
        "FUNDED_CHARGE_TRANSITIONS",
        "FundedChargeCursorV1",
        "FundedChargeInstanceV1",
        "FundedChargeOutcomeV1",
        "FundedChargePolicyReader",
        "FundedChargePolicyV1",
        "FundedChargePorts",
        "FundedChargeRefused",
        "FundedChargeState",
        "FundedChargeStepFailed",
        "InvoiceIssuedV1",
        "NO_LINE_VERSION",
        "OrderFacts",
        "OrderOwed",
        "RatedChargeKeyV1",
        "RatedChargeSource",
        "RatedChargeV1",
        "SETTLE_ATTENTION_EVENT_TYPE",
        "SETTLE_SETTLED_EVENT_TYPE",
        "SettleAttentionCursorV1",
        "SettleConfirmationV1",
        "SettleConfirmationV2",
        "SettleInstanceV1",
        "SettleOutcomeV1",
        "SettlePolicyReader",
        "SettlePolicyV1",
        "SettlePorts",
        "SettleRefused",
        "SettleState",
        "SettleWithholdingV1",
        "SettledFundsV1",
        "SettlementTargetResolver",
        "SettlementTargetV1",
        "StandardDocuments",
        "StartFundedChargeV1",
        "WithholdingAcceptedV1",
        "WithholdingReleasedV1",
        "WouldAsk",
        "__version__",
        "accounts_of",
        "apply_balance_on_invoice_issued",
        "apply_balance_on_withholding_accepted",
        "apply_balance_on_withholding_released",
        "ask_for_charges",
        "ask_used_days",
        "bind_charge_documents",
        "bind_order_facts",
        "bind_settle_ports",
        "charge_ports",
        "charge_ref_for",
        "charge_state",
        "charge_account",
        "charging_from",
        "first_charging_from",
        "shut_by_code",
        "covers_again",
        "credit_unused",
        "get_funded_charge_instance",
        "get_settle_instance",
        "give_back_order_money",
        "is_funded_charge_replay_conflict",
        "is_settle_replay_conflict",
        "key_for_charge_ref",
        "no_line_ref",
        "list_funded_charge_attention",
        "list_pending_funded_charges",
        "list_settle_attention",
        "lock_account",
        "may_charge",
        "begun_with",
        "still_charging",
        "stops_apply",
        "SwitchedOff",
        "may_stop",
        "may_stop_service",
        "module",
        "needs_period",
        "on_account_credit_changed",
        "on_settlement_settled",
        "order_money",
        "prepaid_period_differs",
        "queue_release",
        "drawn_onto",
        "queue_settle",
        "recheck_waiting",
        "record_funded_charge_attention",
        "record_settle_refusal",
        "reevaluate_account_terms",
        "refund_order",
        "retry_funded_charge",
        "retry_settle",
        "service_access",
        "settle_confirmation",
        "start_funded_charge",
        "take_order_deposit",
        "tax_on",
        "use_order_deposit",
        "used_days_key",
        "versions_dir",
        "total_again",
        "LineShare",
        "PERIOD_POINT",
        "PeriodOwed",
        "STOP_TOLD_POINT",
        "StopTold",
        "account_closed",
        "ask_for_next_period",
        "charge_stopped",
        "free_to_hold",
        "has_unpaid_invoices",
        "hold_next_period",
        "next_period_asked",
        "open_charges",
        "order_pay_purpose",
        "release_next_period",
        "renewal_need",
        "standing_charges",
        "stops_unheard",
        "stops_without_warning",
        "unused_money",
        "waiting_in_order",
        "waits_behind_services",
    }
    numbers = sorted(
        int(p.name.split("_")[1])
        for p in dotmac_money_flows.versions_dir().glob(
            f"{module.migration_prefix}_*.py"
        )
    )
    assert numbers == list(range(1, len(numbers) + 1))  # one line, no gap or twin


def test_real_imports_use_only_the_kernel_named_owners_and_persistence() -> None:
    for path in _source_files():
        found = import_violations(path.read_text("utf-8"), _relative(path))
        assert found == [], path


def bank_asking_violations(source: str, file: str) -> list[str]:
    """D-1294: banking is asked through ``money_flows.bank``, which the import
    rule can't see into, so only the bank line's own file may ask it."""
    if file == "bank_money.py":
        return []
    door = f"{SELF}.bank"
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            names = {alias.name for alias in node.names}
            said = node.module
            if node.level:  # written relative to the package
                said = f"{SELF}.{said}" if said else SELF
            if (said == door and names & {"banking", "*"}) or (
                said == SELF and "bank" in names
            ):
                found.append(f"asks banking: line {node.lineno}")
        elif isinstance(node, ast.Import):
            if door in {alias.name for alias in node.names}:
                found.append(f"asks banking: line {node.lineno}")
    return found


def test_only_the_bank_lines_file_asks_banking() -> None:
    for path in _source_files():
        found = bank_asking_violations(path.read_text("utf-8"), _relative(path))
        assert found == [], path


@pytest.mark.parametrize(
    "source",
    [
        "from dotmac_money_flows.bank import banking",
        "from dotmac_money_flows import bank",
        "import dotmac_money_flows.bank",
        "from .bank import banking",
    ],
)
def test_planted_asking_of_banking_is_refused(source: str) -> None:
    assert bank_asking_violations(source, "settle.py")
    assert not bank_asking_violations(source, "bank_money.py")


def test_real_tables_are_allowlisted_instance_tables() -> None:
    assert schema_violations(_orm_schema()) == []
    for path in sorted(MIGRATIONS.glob("mf_*.py")):
        source = path.read_text("utf-8")
        created = migration_schema(source)
        added = migration_added_columns(source)
        assert created or added, f"{path.name} creates no table and adds no column"
        instance = {k: v for k, v in created.items() if k in INSTANCE_TABLE_ALLOWLIST}
        assert schema_violations(instance) == [], path
        more = {k: v for k, v in added.items() if k in INSTANCE_TABLE_ALLOWLIST}
        assert added_column_violations(more) == [], path
        assert set(created) | set(added) <= set(module.tables), path
        assert foreign_key_violations(source) == [], path
        assert migration_security_violations(source, creates=bool(created)) == [], path
    additive = migration_added_columns(
        (MIGRATIONS / "mf_0003_settle_discharge_list.py").read_text("utf-8")
    )
    assert additive == {"settle_instances": {"withholding_discharge_list_ref": "ARRAY"}}
    for table, migration in (
        ("settle_instances", "mf_0001_settle_instances.py"),
        ("funded_charge_instances", "mf_0002_funded_charge_instances.py"),
    ):
        expected = set(
            migration_schema((MIGRATIONS / migration).read_text("utf-8"))[table]
        ) | set(additive.get(table, {}))
        assert set(_orm_schema()[table]) == expected


def test_every_stored_amount_is_asked_or_a_copy_and_none_is_added_to() -> None:
    tables = _module_tables()
    assert amount_violations(tables) == []
    amounts = frozenset(
        name
        for columns in tables.values()
        for name, (type_name, _) in columns.items()
        if type_name in FORBIDDEN_COLUMN_TYPES
    )
    for path in _source_files():
        found = running_total_violations(path.read_text("utf-8"), amounts)
        assert found == [], path


@pytest.mark.parametrize(
    "columns, needle",
    [
        ({"amount": ("Numeric", {})}, "neither asked nor copy_of"),
        ({"amount": ("Numeric", {"copy_of": "charge_ref"})}, "is no column"),
        ({"paid_total": ("String", {})}, "names a position"),
    ],
)
def test_planted_amounts_are_refused(columns: dict, needle: str) -> None:
    assert any(needle in p for p in amount_violations({"t": columns}))


@pytest.mark.parametrize(
    "source",
    [
        "row.amount = (row.amount or 0) + lost",
        "row.amount += lost",
        "update(T).values(amount=T.amount + lost)",
    ],
)
def test_a_planted_running_total_is_refused(source: str) -> None:
    assert running_total_violations(source, frozenset({"amount"}))
    assert not running_total_violations("row.amount = asked", frozenset({"amount"}))


def test_orm_foreign_keys_target_only_tenants_or_own_schema() -> None:
    for model in models.TENANT_MODELS:
        for constraint in model.__table__.foreign_key_constraints:
            for element in constraint.elements:
                target = element.column.table
                assert (target.schema, target.name) in {
                    (None, "tenants"),
                    ("public", "tenants"),
                } or target.schema == models.SCHEMA, element.target_fullname


def test_real_package_has_no_product_or_provider_literals() -> None:
    for path in _source_files():
        assert literal_violations(path.read_text("utf-8")) == [], path


def test_real_package_never_controls_transactions_or_reads_a_clock() -> None:
    for path in _source_files():
        found = transaction_and_clock_violations(
            path.read_text("utf-8"), in_migration="migrations" in path.parts
        )
        assert found == [], path


def test_real_package_uses_no_dunder_name_or_attribute() -> None:
    for path in _source_files():
        assert dunder_violations(path.read_text("utf-8"), _relative(path)) == [], path


def test_real_package_references_no_forbidden_or_restricted_owner_call() -> None:
    for path in _source_files():
        assert forbidden_call_violations(path.read_text("utf-8"), _relative(path)) == []
    # Only the input of the credit draw is allowlisted: billing's money is
    # written through its commands.
    assert {n for n, callers in RESTRICTED_CALLERS.items() if callers} == {
        "ApplyAvailableCreditCommand",
    }
    both = frozenset({"settle.py", "funded_charge.py"})
    assert RESTRICTED_CALLERS["ApplyAvailableCreditCommand"] == both
    for callers in RESTRICTED_CALLERS.values():
        for relative in callers:
            assert (MODULE_ROOT / relative).is_file(), relative


def test_real_package_gives_no_unlisted_billing_command() -> None:
    codes = _billing_command_codes()
    found = [
        problem
        for path in _source_files()
        for problem in command_violations(
            path.read_text("utf-8"), _relative(path), codes
        )
    ]
    assert found == []
    assert set(COMMAND_CALLERS) <= codes
    for callers in (*COMMAND_CALLERS.values(), COMMAND_BY_VARIABLE):
        for relative in callers:
            assert (MODULE_ROOT / relative).is_file(), relative


@pytest.mark.parametrize(
    "source",
    [
        'run_billing(db, scope, "billing.invoice.void", value)',
        '_billing_road.run_billing(db, scope, "billing.invoice.void", value)',
        'billing_commands(ports)["billing.invoice.void"]',
        'VOID = "billing.invoice.void"\nrun_billing(db, scope, VOID, value)',
        "run_billing(db, scope, chosen, value)",
        "billing_commands(ports)[chosen]",
        'run_billing(db, scope, f"billing.invoice.{act}", value)',
        '_billing(ctx, "billing.invoice.void", value, key)',
    ],
)
def test_a_command_given_by_code_is_denied_by_default(source: str) -> None:
    codes = frozenset({"billing.invoice.void"})
    assert command_violations(source, "settle.py", codes), source


def test_a_listed_command_is_accepted_in_its_file_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = {"billing.invoice.void": frozenset({"adjust.py"})}
    monkeypatch.setitem(globals(), "COMMAND_CALLERS", listed)
    codes = frozenset({"billing.invoice.void", "billing.invoice.issue"})
    given = 'run_billing(db, scope, "billing.invoice.void", value)'
    assert command_violations(given, "adjust.py", codes) == []
    assert command_violations(given, "settle.py", codes)
    # a right that is asked is no command; another command stays closed
    asked = (
        'run_billing(db, scope, "billing.invoice.void", v, '
        'right="billing.invoice.issue")'
    )
    assert command_violations(asked, "adjust.py", codes) == []
    other = 'run_billing(db, scope, "billing.invoice.issue", value)'
    assert command_violations(other, "adjust.py", codes)
    assert command_violations('x = "billing.invoice.issue"', "manifest.py", codes) == []


def test_the_owner_allowlist_names_only_real_public_owner_exports() -> None:
    public = {owner: _owner_all(owner) or frozenset() for owner in DEFAULT_DENY_OWNERS}
    everything = frozenset().union(*public.values())
    for name in (*OWNER_NAME_ALLOWLIST, *RESTRICTED_CALLERS):
        assert name in everything, f"{name} is in no allowed owner's __all__"
    # Every reversal and credit command the owner exports is explicitly decided.
    for name in public["dotmac_billing"]:
        if name.startswith("reverse_"):
            assert name in RESTRICTED_CALLERS, f"{name} has no allowlist decision"


#: What stands above money-flows and asks it for charges. Pinned by name here
#: a second time: the gate holds the same names itself, never read from the
#: layers, so that a module's place in that list opens nothing.
ABOVE_MONEY_FLOWS = frozenset(
    {
        "dotmac_sales",
        "dotmac_subscriptions",
        "dotmac_usage_rating",
        "dotmac_collections",
        "dotmac_service_changes",
    }
)


def test_the_money_flows_contract_forbids_every_other_root_package() -> None:
    config = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"]
    linter = config["importlinter"]
    contract = next(
        c
        for c in linter["contracts"]
        if c["name"] == "Modules and connectors must not import money flows"
    )
    assert above_money_flows(linter) == ABOVE_MONEY_FLOWS
    expected = set(linter["root_packages"]) - {"app", "dotmac_money_flows"}
    assert set(contract["source_modules"]) == expected - ABOVE_MONEY_FLOWS
    assert len(contract["source_modules"]) == len(set(contract["source_modules"]))
    assert contract["forbidden_modules"] == ["dotmac_money_flows"]
    # Only links reach it through a module above, each line written from joins=.
    assert set(contract.get("ignore_imports", [])) == link_lines(ROOT)[2]
    assert "allow_indirect_imports" not in contract


def test_a_sixth_name_that_may_import_money_flows_is_refused() -> None:
    linter = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"][
        "importlinter"
    ]
    assert money_gate(linter) == []
    contract = next(
        c
        for c in linter["contracts"]
        if c["name"] == "Modules and connectors must not import money flows"
    )
    contract["source_modules"].remove("dotmac_payments")
    assert money_gate(linter) == [
        "rule1: dotmac_payments may import money flows and is none of the five"
    ]


def test_a_module_put_above_money_flows_in_the_layers_gains_nothing() -> None:
    linter = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["tool"][
        "importlinter"
    ]
    layers = next(
        c for c in linter["contracts"] if c["name"] == "Modules import downward only"
    )["layers"]
    layers[:] = [
        " | ".join(m for m in map(str.strip, row.split("|")) if m != "dotmac_payments")
        for row in layers
    ]
    layers[0] += " | dotmac_payments"
    assert above_money_flows(linter) == ABOVE_MONEY_FLOWS
    assert money_gate(linter) == []


# ============================ planted violations ============================
@pytest.mark.parametrize(
    "source, needle",
    [
        ("from dotmac_billing.service import accept_settlement", "top-level"),
        ("import dotmac_billing.service", "top-level"),
        ("import dotmac_billing", "named public names"),
        (
            "from dotmac_billing import not_a_public_name_xyz",
            "not in dotmac_billing.__all__",
        ),
        ("from dotmac_collections import evaluate_grace", "contracts only"),
        ("from dotmac_sap import anything", "not the kernel"),
        (
            "from dotmac_service_access_policy import record_access_input_v2",
            "contracts only",
        ),
        (
            "from dotmac_service_access_policy import not_a_public_name_xyz",
            "not in dotmac_service_access_policy.__all__",
        ),
        ("from dotmac_service_access_policy.service import x", "top-level"),
        ("from dotmac_kernel._internal import thing", "private kernel module"),
        ("from dotmac_sub.app import thing", "not the kernel"),
        ("import httpx", "not the kernel"),
        ("from app.main import app", "not the kernel"),
        ("from dotmac_workflow_runtime import start_execution", "not the kernel"),
    ],
)
def test_planted_import_violations_are_refused(source: str, needle: str) -> None:
    assert any(needle in problem for problem in import_violations(source)), source


def test_the_import_rule_accepts_legitimate_imports() -> None:
    clean = (
        "from __future__ import annotations\n"
        "from datetime import datetime\n"
        "from dotmac_kernel.models import Base\n"
        "from dotmac_billing import AcceptSettlementV1\n"
        "from dotmac_collections import ReceivableObservationV1\n"
        "import sqlalchemy as sa\n"
        "from dotmac_money_flows.models import SettleInstance\n"
    )
    assert import_violations(clean) == []


_COMMON = dict.fromkeys(models.COMMON_COLUMNS, "String")


@pytest.mark.parametrize(
    "tables, needle",
    [
        ({"rogue_instances": dict(_COMMON)}, "not in INSTANCE_TABLE_ALLOWLIST"),
        ({"settle_instances": {**_COMMON, "net_amount": "String"}}, "forbidden word"),
        ({"settle_instances": {**_COMMON, "paid_total": "String"}}, "forbidden word"),
        (
            {"settle_instances": {**_COMMON, "lease_owner_ref": "String"}},
            "forbidden word",
        ),
        ({"settle_instances": {**_COMMON, "retry_count": "Integer"}}, "forbidden word"),
        (
            {"settle_instances": {**_COMMON, "dead_letter_ref": "String"}},
            "forbidden word",
        ),
        ({"settle_instances": {**_COMMON, "timer_id": "Uuid"}}, "forbidden word"),
        ({"settle_instances": {**_COMMON, "note": "String"}}, "neither a common"),
        ({"settle_instances": {**_COMMON, "other_id": "Numeric"}}, "money-capable"),
        ({"settle_instances": {**_COMMON, "other_ref": "Float"}}, "money-capable"),
        ({"settle_instances": {"id": "Uuid"}}, "lacks common columns"),
    ],
)
def test_planted_schema_violations_are_refused(
    tables: dict[str, dict[str, str]], needle: str
) -> None:
    assert any(needle in p for p in schema_violations(tables)), tables


def test_the_schema_rule_accepts_declared_refs_and_the_common_set() -> None:
    assert (
        schema_violations(
            {"settle_instances": {**_COMMON, "intent_id": "Uuid", "x_ref": "String"}}
        )
        == []
    )


def test_a_planted_migration_table_is_found_by_the_migration_walk() -> None:
    source = (
        "import sqlalchemy as sa\nfrom alembic import op\n"
        "def upgrade():\n"
        "    op.create_table('rogue_balances', sa.Column('id', sa.Uuid()),"
        " sa.Column('amount', sa.Numeric(20, 6)))\n"
    )
    found = migration_schema(source)
    assert found == {"rogue_balances": {"id": "Uuid", "amount": "Numeric"}}
    assert schema_violations(found)


def test_planted_foreign_keys_to_another_owner_are_refused() -> None:
    assert foreign_key_violations('X = ["mod_billing.documents.id"]')
    assert foreign_key_violations('X = ["public.accounts.id"]')
    assert foreign_key_violations('X = ["mod_mflows.settle_instances.id"]') == []
    assert foreign_key_violations('X = ["public.tenants.id"]') == []


def test_an_add_column_migration_still_gets_the_grant_checks() -> None:
    assert migration_security_violations("op.add_column(t, c)", creates=False) == []
    assert migration_security_violations("GRANT DELETE ON t TO app_user", creates=False)
    assert migration_security_violations("GRANT ALL ON t TO app_user", creates=False)


def test_planted_migration_security_violations_are_refused() -> None:
    assert migration_security_violations("GRANT SELECT ON t TO app_user")
    assert migration_security_violations(
        "FORCE ROW LEVEL SECURITY; GRANT SELECT, DELETE ON t TO app_user;"
    )
    assert migration_security_violations(
        "FORCE ROW LEVEL SECURITY; GRANT ALL ON t TO app_user;"
    )
    assert (
        migration_security_violations(
            "FORCE ROW LEVEL SECURITY; GRANT SELECT, INSERT, UPDATE ON t TO app_user;"
        )
        == []
    )


@pytest.mark.parametrize(
    "source",
    [
        "x = 'paystack'",
        "provider = 'Flutterwave'",
        "def is_paystack(x): return x",
        "if is_remita: pass",
        "class SubSettlement: pass",
        "x = 'erp_sync'",
        "whatsapp = 1",
    ],
)
def test_planted_product_literals_are_refused(source: str) -> None:
    assert literal_violations(source), source


def test_the_literal_scan_does_not_flag_ordinary_words() -> None:
    assert literal_violations("x = 'metadata'\nsubstitute = 'monotonic'") == []


@pytest.mark.parametrize(
    "source",
    [
        "db.commit()",
        "session.rollback()",
        "db.begin_nested()",
        "hook = db.commit",  # a reference, not a call
        "fns = [session.rollback]",
        "datetime.now()",
        "datetime.datetime.now(tz)",
        "datetime.utcnow()",
        "date.today()",
        "import datetime as dt\ndt.datetime.now()",
        "from datetime import datetime as D\nD.now()",
        "from datetime import datetime as D\nclock = D.utcnow",
        "from datetime import date as d\nd.today()",
        "import time\ntime.time()",
        "import time as t\nt.monotonic()",
        "from time import perf_counter as pc\npc()",
        "from time import time as now_fn\nnow_fn()",
        "import time\ntime.monotonic_ns()",
        "db.execute(text('COMMIT'))",
        "db.execute('rollback')",
        "q = 'SAVEPOINT s1'",
        "q = 'BEGIN'",
        "engine.connect()",
        "Session(engine)",
        "from sqlalchemy.orm import sessionmaker\nsessionmaker(bind=e)",
        "from sqlalchemy.orm import Session as S\nS(e)",
        "create_engine(url)",
        "import zoneinfo\nzoneinfo.reset_tzpath(['x'])",
        "from zoneinfo import reset_tzpath\nreset_tzpath()",
        "from zoneinfo import ZoneInfo\nZoneInfo.clear_cache()",
        "from zoneinfo import ZoneInfo\nZoneInfo.from_file(f)",
        "hook = zoneinfo.reset_tzpath",  # a reference, not a call
        "from zoneinfo import reset_tzpath as r\nr()",
        "from zoneinfo import ZoneInfo as Z\nfrom zoneinfo import clear_cache as c",
        'import zoneinfo\ngetattr(zoneinfo, "reset_tzpath")()',
        'import zoneinfo\nzoneinfo.__dict__["clear_cache"]',
    ],
)
def test_planted_transaction_control_and_clock_reads_are_refused(source: str) -> None:
    assert transaction_and_clock_violations(source), source


@pytest.mark.parametrize(
    "source",
    [
        "__import__('os')",
        "eval('1')",
        "exec('x = 1')",
        "globals()['x']",
        "vars(obj)",
        "getattr(db, name)",
        "setattr(db, 'a' + 'b', 1)",
        "getattr(db, attr)()",
    ],
)
def test_planted_dynamic_escapes_are_refused(source: str) -> None:
    assert transaction_and_clock_violations(source), source


@pytest.mark.parametrize(
    "source",
    [
        "locals()",
        "compile('1', 'f', 'eval')",
        "breakpoint()",
        "x = locals",
    ],
)
def test_planted_locals_compile_and_breakpoint_are_refused(source: str) -> None:
    assert transaction_and_clock_violations(source), source


@pytest.mark.parametrize(
    "source",
    [
        "x.__class__",
        "x.__dict__",
        "type(x).__mro__",
        "().__class__.__bases__[0].__subclasses__()",
        "__builtins__",
        "__file__",
        "__name__",
        "x.__globals__",
        "f.__code__",
        "x.__getattribute__('y')",
        "def __getattr__(self, name): return 1",
        "class __Hidden__: pass",
        "f(__x__=1)",
        "def f(__x__): return 1",
        "getattr(x, '__class__')",
        "import foo.__init__",
        "from __main__ import x",
        "from . import __init__",
        "__tablename__ = 'rogue'",  # outside models.py
        "def f():\n    __tablename__ = 'x'",  # not a class body
        "class A:\n    __tablename__ = 'x'\n    y = __tablename__",  # a read
        "class A:\n    __slots__ = ()",
    ],
)
def test_planted_dunders_are_refused(source: str) -> None:
    assert dunder_violations(source, "settle.py"), source


def test_the_dunder_rule_allows_only_module_plumbing_and_declarative_tables() -> None:
    assert dunder_violations("__all__ = ['x']\n__version__ = '1'") == []
    assert dunder_violations("from __future__ import annotations") == []
    assert dunder_violations('"""Mentions __class__ in a docstring."""\nx = 1') == []
    declared = "class A:\n    __tablename__ = 'x'\n    __table_args__ = ()"
    assert dunder_violations(declared, "models.py") == []
    assert dunder_violations(declared, "settle.py")
    read = "class A:\n    __tablename__ = 'x'\n    y = __tablename__"
    assert dunder_violations(read, "models.py")
    locator = "from pathlib import Path\nx = Path(__file__)"
    assert dunder_violations(locator, "migrations/__init__.py") == []
    assert dunder_violations(locator, "settle.py")
    assert dunder_violations("x = __class__", "migrations/__init__.py")


def test_a_literal_attribute_name_is_not_a_dynamic_escape() -> None:
    assert transaction_and_clock_violations("getattr(obj, 'name')") == []


def test_the_database_clock_and_migration_sql_are_not_violations() -> None:
    assert transaction_and_clock_violations("x = sa.func.now()\ny = func.now()") == []
    sql = "op.execute('CREATE FUNCTION f() AS $$ BEGIN RETURN NEW; END; $$')"
    assert transaction_and_clock_violations(sql, in_migration=True) == []
    # ...but the exemption is for the string scan only.
    assert transaction_and_clock_violations(sql + "\ndb.commit()", in_migration=True)
    assert transaction_and_clock_violations(sql, in_migration=False)
    docstring = '"""BEGIN here, then COMMIT."""\nx = 1'
    assert transaction_and_clock_violations(docstring) == []


@pytest.mark.parametrize(
    "source",
    [
        "import importlib",
        "from importlib import import_module",
        "import sys",
        "import os",
        "import subprocess",
        "import ast",
        "from pickle import loads",
        "from dotmac_billing import *",
        "from dotmac_collections import *",
        "from sqlalchemy import *",
    ],
)
def test_planted_unlisted_stdlib_and_wildcard_imports_are_refused(source: str) -> None:
    assert import_violations(source), source


@pytest.mark.parametrize(
    "source",
    [
        "from dotmac_approvals import record_tenant_decision",
        "approvals.record_platform_decision(db)",
        "record_anything_decision(x)",
        "seal_opening_lane(db)",
        "from dotmac_billing import issue_document",
        "x = IssueDocument(...)",
        "getattr(billing, 'issue_document')",
    ],
)
def test_planted_always_forbidden_calls_are_refused(source: str) -> None:
    assert forbidden_call_violations(source, "settle.py"), source


@pytest.mark.parametrize("name", sorted(RESTRICTED_CALLERS))
def test_restricted_commands_are_refused_outside_their_allowlist(name: str) -> None:
    if "settle.py" not in RESTRICTED_CALLERS[name]:
        assert forbidden_call_violations(f"billing.{name}(db)", "settle.py"), name
    assert forbidden_call_violations(f"billing.{name}(db)", "adjust.py"), name
    imported = f"from dotmac_billing import {name}\n{name}(db)"
    assert forbidden_call_violations(imported, "adjust.py"), name


@pytest.mark.parametrize(
    "source",
    [
        "from dotmac_billing import refund_settlement",
        "from dotmac_billing import deallocate_settlement",
        "from dotmac_billing import a_command_added_next_year",
        "from dotmac_payments import record_confirmation",
        "from dotmac_approvals import request_tenant_approval",
        "from dotmac_billing import *",
        "from dotmac_service_access_policy import record_access_input_v2",
        "from dotmac_service_access_policy import ServiceAccessInput",
        "from dotmac_service_access_policy import decide_access_input",
        "from dotmac_service_access_policy import *",
        "from dotmac_service_access_policy import AccessSignal",
        "from dotmac_service_access_policy import RecordAccessInputV2",
    ],
)
def test_an_unlisted_owner_name_is_denied_by_default(source: str) -> None:
    assert forbidden_call_violations(source, "settle.py"), source


def test_the_credit_draw_input_is_accepted_but_no_billing_writer() -> None:
    source = "from dotmac_billing import ApplyAvailableCreditCommand\n"
    assert forbidden_call_violations(source, "settle.py") == []
    assert forbidden_call_violations(source, "funded_charge.py") == []
    assert forbidden_call_violations(source, "adjust.py")
    for name in ("apply_available_credit", "issue_rated_invoice"):
        for relative in ("settle.py", "funded_charge.py", "charging.py"):
            called = f"from dotmac_billing import {name}\n{name}(db)\n"
            assert forbidden_call_violations(called, relative), (name, relative)


@pytest.mark.parametrize(
    "source, relative",
    [
        ("from dotmac_billing import apply_available_credit", "adjust.py"),
        ("from dotmac_billing import get_effective_account_terms", "adjust.py"),
        ("from dotmac_billing import get_funding_availability", "adjust.py"),
        ("from dotmac_billing import AccountTermsV1", "adjust.py"),
        ("from dotmac_billing import GetFundingAvailabilityV1", "adjust.py"),
        ("from dotmac_billing import get_confirmed_settlement", "settle.py"),
        ("from dotmac_billing import IssueRatedInvoiceV3", "settle.py"),
    ],
)
def test_funded_charge_only_names_are_refused_in_other_modules(
    source: str, relative: str
) -> None:
    assert forbidden_call_violations(source, relative), source
    if relative != "funded_charge.py" and "apply_available_credit" not in source:
        assert forbidden_call_violations(source, "funded_charge.py") == [], source


def test_terms_and_availability_reads_are_settle_and_funded_charge_only() -> None:
    names = (
        "get_effective_account_terms",
        "AccountTermsV1",
        "get_funding_availability",
        "GetFundingAvailabilityV1",
    )
    for name in names:
        source = f"from dotmac_billing import {name}\n"
        if name != "AccountTermsV1":  # settle.py no longer takes it
            assert forbidden_call_violations(source, "settle.py") == [], name
        assert forbidden_call_violations(source, "funded_charge.py") == [], name
        assert forbidden_call_violations(source, "adjust.py"), name


#: The only modules that may use the dating module (and so the statement read).
DATING_CALLERS = frozenset({"settle.py", "funded_charge.py"})
DATING_NAMES = frozenset({"_credit_dating", "newest_credit_at"})


def dating_reference_violations(source: str, relative_path: str) -> list[str]:
    """A module outside ``DATING_CALLERS`` may not reach the statement read through
    the dating module (``newest_credit_at``)."""
    if relative_path in DATING_CALLERS | {"_credit_dating.py"}:
        return []
    return [
        f"{name}: only {sorted(DATING_CALLERS)} may use the credit dating module"
        for name in sorted(referenced_names(source) & DATING_NAMES)
    ]


def test_only_settle_and_funded_charge_reach_the_credit_dating_module() -> None:
    for source in (
        "from dotmac_money_flows import _credit_dating",
        "from dotmac_money_flows._credit_dating import newest_credit_at",
        "import dotmac_money_flows._credit_dating",
        "newest_credit_at(db)",
        "dating.newest_credit_at(db)",
    ):
        assert dating_reference_violations(source, "adjust.py"), source
        assert dating_reference_violations(source, "settle.py") == [], source
        assert dating_reference_violations(source, "funded_charge.py") == [], source
    modules = {
        _relative(path)
        for path in _source_files()
        if referenced_names(path.read_text("utf-8")) & DATING_NAMES
    }
    assert modules <= DATING_CALLERS | {"_credit_dating.py"}
    assert DATING_CALLERS <= modules  # non-vacuous: both really use it
    for path in _source_files():
        assert (
            dating_reference_violations(path.read_text("utf-8"), _relative(path)) == []
        )


def test_the_account_statement_read_is_credit_dating_only() -> None:
    for name in ("get_account_statement", "GetAccountStatementV1"):
        source = f"from dotmac_billing import {name}\n"
        assert forbidden_call_violations(source, "_credit_dating.py") == [], name
        assert forbidden_call_violations(source, "settle.py"), name
        assert forbidden_call_violations(source, "funded_charge.py"), name
        assert forbidden_call_violations(source, "adjust.py"), name
    # The real tree: no module but the dating module names the statement read.
    for path in _source_files():
        if _relative(path) == "_credit_dating.py":
            continue
        names = referenced_names(path.read_text("utf-8"))
        assert not names & {"get_account_statement", "GetAccountStatementV1"}, path


def test_the_listed_owner_calls_are_accepted() -> None:
    source = (
        "from dotmac_billing import get_document_exposure, AcceptSettlementV1\n"
        "from dotmac_payments import get_confirmed_cash_v1\n"
    )
    assert forbidden_call_violations(source, "settle.py") == []


def test_service_access_policy_is_contracts_only_and_default_deny() -> None:
    assert "dotmac_service_access_policy" in CONTRACT_ONLY_OWNERS
    assert "dotmac_service_access_policy" in DEFAULT_DENY_OWNERS
    assert "dotmac_sap" not in OWNERS
    allowed = sorted(
        name
        for name in OWNER_NAME_ALLOWLIST
        if name in (_owner_all("dotmac_service_access_policy") or frozenset())
    )
    # Nothing of it is taken today, so nothing of it is listed.
    assert allowed == []
    taken = (
        "from dotmac_service_access_policy import RecordAccessInputV2, AccessSignal\n"
    )
    assert import_violations(taken) == []
    assert forbidden_call_violations(taken, "service_stops_link.py")


def test_a_restricted_command_is_accepted_only_in_an_allowlisted_module(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    allowed = {**RESTRICTED_CALLERS, "void_document": frozenset({"adjust.py"})}
    monkeypatch.setitem(globals(), "RESTRICTED_CALLERS", allowed)
    source = "from dotmac_billing import void_document\nvoid_document(db)"
    assert forbidden_call_violations(source, "adjust.py") == []
    assert forbidden_call_violations(source, "settle.py")
    # An allowlist for one command never opens another.
    other = "from dotmac_billing import issue_credit_note"
    assert forbidden_call_violations(other, "adjust.py")


def test_ordinary_decision_words_are_not_flagged() -> None:
    assert (
        forbidden_call_violations("decision = 1\nrecord_settle_refusal(db)", "a.py")
        == []
    )


# --- F2 reads the tenant policy in exactly one place (GAP-5 review) ----------
def policy_read_sites(source: str) -> list[str]:
    """Names of the functions that call ``<anything>.policy.read(...)``."""
    sites: list[str] = []

    def walk(node: ast.AST, owner: str) -> None:
        for child in ast.iter_child_nodes(node):
            name = (
                child.name
                if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef)
                else owner
            )
            if (
                isinstance(child, ast.Call)
                and isinstance(child.func, ast.Attribute)
                and child.func.attr == "read"
                and isinstance(child.func.value, ast.Attribute)
                and child.func.value.attr == "policy"
            ):
                sites.append(owner)
            walk(child, name)

    walk(ast.parse(source), "<module>")
    return sites


def test_the_f2_policy_is_read_only_through_the_validating_helper() -> None:
    source = (MODULE_ROOT / "funded_charge.py").read_text("utf-8")
    assert policy_read_sites(source) == ["_read_policy"]


@pytest.mark.parametrize(
    "source",
    [
        "def f(ports, db, scope):\n    return ports.policy.read(db, scope=scope)",
        "def _read_policy(p):\n    p.policy.read()\n"
        "def g(ports):\n    return ports.policy.read()",
        "class C:\n    def m(self):\n        return self.ports.policy.read(1)",
    ],
)
def test_a_planted_unvalidated_policy_read_is_found(source: str) -> None:
    assert policy_read_sites(source) != ["_read_policy"]


@pytest.mark.parametrize(
    "file,source",
    [
        ("settle.py", "from dotmac_integration.payments import ask_reference"),
        ("provider_money.py", "from dotmac_integration.payments import read_answer"),
        ("provider_money.py", "import dotmac_integration.payments"),
        ("provider_money.py", "from dotmac_integration import payments"),
        ("settle.py", "from decimal import Decimal"),
    ],
)
def test_the_provider_road_names_stay_in_one_file(file: str, source: str) -> None:
    assert import_violations(source, file), source
