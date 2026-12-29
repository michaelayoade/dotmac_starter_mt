"""Installable declaration for the dual-plane operational-receivables owner."""

from typing import Any

from dotmac_kernel.access_links import LinkRefused
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Check,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.measures import MEASURES_POINT
from dotmac_kernel.modules import LinkRef, ModuleManifest, MoneyTable
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane
from dotmac_kernel.prerequisites import (
    APP_RESTORES_V1,
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words
from dotmac_posting_contracts import BILLING_OWNER, CATALOGUES

from dotmac_billing import asset_sales as _asset_sales  # noqa: F401  setting
from dotmac_billing import book_records as _book_records
from dotmac_billing import control_figure, daily_total_feed, overdue, vat_sent
from dotmac_billing import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_billing import record_kinds as _record_kinds  # noqa: F401
from dotmac_billing.account_closing import ACCOUNT_HOLDS_POINT, closed_why
from dotmac_billing.account_holder import ACCOUNT_NAMES_POINT
from dotmac_billing.asset_sales import ASSET_SALE_ACCOUNT_POINT
from dotmac_billing.documents import (
    ACCOUNTS_POINT,
    CUSTOMER_POINT,
    NUMBERS_POINT,
    SELLER_POINT,
    TAX_POINT,
    DocumentsRefused,
)
from dotmac_billing.errors import BillingError
from dotmac_billing.invoice_health import COMPANY, VAT_ASKED
from dotmac_billing.invoice_setup import (
    CHARGES_VAT,
    DETAILS_CHANGE,
    INVOICE_SETUP_TABLES,
    SETUP_CHANGE,
    SETUP_READ,
)
from dotmac_billing.invoice_setup import SPECS as INVOICE_SPECS
from dotmac_billing.models import PLATFORM_TABLES, TENANT_TABLES
from dotmac_billing.money_back import IN_USE_FROM_POINT
from dotmac_billing.money_due import MONEY_DUE_POINT
from dotmac_billing.month import MONTH_ITEMS
from dotmac_billing.open_work import STILL_OPEN
from dotmac_billing.paid_twice import SALES_PAID_TWICE
from dotmac_billing.payment_banks import PAID_INTO_POINT, names_bank
from dotmac_billing.payment_banks import waiting as payments_waiting
from dotmac_billing.report_datasets import DATASETS, REPORTS
from dotmac_billing.report_datasets import READ as REPORT_READ
from dotmac_billing.sale_money import CAMPAIGN_MONEY
from dotmac_billing.tax_back import SALE_TAX_POINT

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(
    ["month_drafts", "month_totals", "month_unused_payments", "month_voided_not_billed"]
)

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "credit_note_approval_above": (("billing.invoice.credit",),),
    "credit_note_needs_approval": (("billing.invoice.credit",),),
    "invoice_other_date": (("billing.invoice.issue",),),
    "month_drafts": (("accounting.period.close",),),
    "month_totals": (("accounting.period.close",),),
    "month_unused_payments": (("accounting.period.close",),),
    "month_voided_not_billed": (("accounting.period.close",),),
    "months_of_care_after_bounce": (("billing.payment.receive",),),
    "paid_twice_days": (("billing.payment.receive",),),
    "same_lines_days": (("billing.invoice.issue",),),
    "tax_rate_required": (("billing.invoice.issue",),),
    "company_charges_vat": (),
    "invoice_fact_kind": (),
    "invoice_series": (),
    "invoice_tax_basis": (),
    "typed_invoice_approval_above": (("billing.invoice.issue",),),
    "typed_invoice_needs_approval": (("billing.invoice.issue",),),
    "payment_days": (),
    "certificate_wait_days": (),
    "charge_used_days_on_refund": (),
    "goodwill_keeps_its_days": (),
    "prepaid_paid_first": (),
    "tell_payment_bounced": (),
    "deposit_booking": (),
    "write_off_vat": (),
    "asset_sales_elsewhere": (),
    "bank_statements_where": (),
    "invoices_cancelled_together": (),
    "daily_totals_on": (),
    "draft_invoice_days": (),
    "age_bands_days": (),
}

_ADMIN = ("admin",)
_SETTINGS = "billing.settings.manage"
_TITLE = LocalizedText("billing.settings", "Billing")
_SECTION = LocalizedText("billing.settings_money", "Charges and refunds")
_APPROVAL_SECTION = LocalizedText("billing.settings_approval", "Approval")
_MONTH_SECTION = LocalizedText("billing.settings_month", "Checks and month end")
COMMANDS: dict[str, tuple[str, str, tuple[str, ...]]] = {
    "billing.payout.book": (
        "Book a payment provider's payout to the bank.",
        "Payout booked",
        _ADMIN,
    ),
    "billing.provider_loss.book": (
        "Book our own loss at a payment provider.",
        "Loss at a provider booked",
        (),
    ),
    "billing.provider_loss.take_back": (
        "Take such a loss back.",
        "Loss at a provider taken back",
        (),
    ),
    "billing.payment.name_bank": (
        "Say which bank account a recorded payment came into.",
        "Payment's bank named",
        (),
    ),
    "billing.payout.unbook": (
        "Take a payout's booking back.",
        "Payout booking taken back",
        _ADMIN,
    ),
    "billing.account.create": ("Open a billing account.", "Account opened", _ADMIN),
    "billing.terms.record": ("Set an account's terms.", "Terms set", _ADMIN),
    "billing.terms.record_default": (
        "Set the company's default terms.",
        "Default terms set",
        _ADMIN,
    ),
    "billing.invoice.issue": ("Issue an invoice.", "Invoice issued", _ADMIN),
    "billing.invoice.draft": ("Make a draft invoice.", "Invoice drafted", _ADMIN),
    "billing.invoice.post": ("Post a draft invoice.", "Invoice posted", _ADMIN),
    "billing.invoice.void": ("Void a document.", "Document voided", _ADMIN),
    "billing.invoice.credit": ("Credit an invoice.", "Invoice credited", _ADMIN),
    "billing.invoice.write_off": (
        "Write off what is owed on an invoice.",
        "Invoice written off",
        (),
    ),
    "billing.write_off.take_back": ("Take a write-off back.", "Write-off back", ()),
    "billing.account.close": ("Close a billing account.", "Account closed", _ADMIN),
    "billing.account.give_customer": (
        "Give an account that has none its customer.",
        "Account given a customer",
        (),
    ),
    "billing.account.take_back_customer": (
        "Take a customer off an account that was given to them.",
        "Customer taken off the account",
        (),
    ),
    "billing.account.show_from_gift": (
        "Show a customer a given account only from the day it was given.",
        "Earlier records of the account hidden from the customer",
        (),
    ),
    "billing.account.correct_holder": (
        "Correct the name on an account without a customer.",
        "Account name corrected",
        (),
    ),
    "billing.account.reopen": (
        "Open a closed billing account again.",
        "Account reopened",
        _ADMIN,
    ),
    "billing.payment.receive": ("Receive a payment.", "Payment received", _ADMIN),
    "billing.payment.pass_on": (
        "Pass part of a payment on to another customer.",
        "Money passed on",
        _ADMIN,
    ),
    "billing.payment.take_part_back": (
        "Take a part passed on back to the payer.",
        "Passed on money taken back",
        _ADMIN,
    ),
    "billing.payment.give_part_back": (
        "Give what lies unused on a part back to who paid it.",
        "Passed on money given back",
        (),  # the task's own: nobody is given it
    ),
    "billing.payment.spread": (
        "Spread unused money onto an invoice.",
        "Money spread",
        _ADMIN,
    ),
    "billing.pay_back.ask": (
        "Ask for a customer's credit to be paid back.",
        "Credit asked back",
        ("billing.pay_back.ask",),
    ),
    "billing.pay_back.paid": (
        "Record that credit asked back was sent.",
        "Credit paid back",
        ("billing.pay_back.paid",),
    ),
    "billing.pay_back.returned": (
        "Record that the bank returned it.",
        "Paid-back credit returned",
        ("billing.pay_back.returned",),
    ),
    "billing.pay_back.cancel": (
        "Cancel a request to pay credit back.",
        "Request to pay back cancelled",
        ("billing.pay_back.cancel",),
    ),
    "billing.funding.hold": (
        "Hold money for a paid charge.",
        "Money held",
        _ADMIN,
    ),
    "billing.funding.use": ("Use money held.", "Held money used", _ADMIN),
    "billing.funding.release": ("Let held money go.", "Held money let go", _ADMIN),
    "billing.goodwill.set_aside": (
        "Keep goodwill for a paid charge.",
        "Goodwill kept",
        _ADMIN,
    ),
    "billing.goodwill.use_set_aside": (
        "Use goodwill that was kept.",
        "Kept goodwill used",
        _ADMIN,
    ),
    "billing.goodwill.release_set_aside": (
        "Let kept goodwill go.",
        "Kept goodwill let go",
        _ADMIN,
    ),
    "billing.earmark.hold": ("Set money aside.", "Money set aside", _ADMIN),
    "billing.earmark.use": ("Use money set aside.", "Set-aside money used", _ADMIN),
    "billing.earmark.release": (
        "Free money that is set aside.",
        "Set-aside money freed",
        (),
    ),
    "billing.earmark.pass_on": (
        "Pay what money was set aside for out of that money.",
        "Set-aside money passed on",
        (),
    ),
    "billing.payment.take_back": (
        "Take money back off an invoice.",
        "Money taken back",
        _ADMIN,
    ),
    "billing.payment.give_back": ("Give money back.", "Money given back", ()),
    "billing.payment.bounce": (
        "Record that a payment bounced or was taken back.",
        "Payment bounced",
        _ADMIN,
    ),
    "billing.refund.reverse": (
        "Reverse a refund recorded by mistake.",
        "Refund reversed",
        (),
    ),
    "billing.goodwill.give": ("Give goodwill.", "Goodwill given", _ADMIN),
    "billing.goodwill.use": ("Use goodwill on an invoice.", "Goodwill used", _ADMIN),
    "billing.goodwill.take_back": (
        "Take used goodwill back.",
        "Goodwill taken back",
        _ADMIN,
    ),
    "billing.goodwill.reduce": ("Reduce goodwill.", "Goodwill reduced", _ADMIN),
    "billing.tax.record": ("Record withheld tax.", "Withheld tax recorded", _ADMIN),
    "billing.tax.take_back": (
        "Take recorded withheld tax back.",
        "Withheld tax taken back",
        _ADMIN,
    ),
    "billing.tax.release": (
        "Release expected withholding, or undo that.",
        "Expected withholding released",
        (),
    ),
}

#: The partner that says what tax a typed invoice line carries.
LINE_TAX_POINT = "billing.line_tax"
#: A document of another module whose own right makes its draft:
#: ``Partner(name, right)``.
DRAFT_BY_DOCUMENT_POINT = "billing.draft_by_document"
#: The partner that takes what a customer pays in the portal (said again in
#: ``portal_payments``, which is not imported here).
PORTAL_PAYMENTS_POINT = "billing.portal_payments"
#: Who takes the asking and answering of an approval; see ``approval``.
APPROVALS_POINT = "billing.approvals"
#: Who keeps which customer agreed to be paid for by which; see
#: ``pay_for_others``.
PAYERS_POINT = "billing.paying_for"
#: The command of the typed draft's "issue" action.
DRAFT_ISSUE = "billing.invoice_draft.issue"
#: And of "withdraw", which saves the step and ends the request for approval.
DRAFT_WITHDRAW = "billing.invoice_draft.withdraw"
#: The invoice somebody is typing: owes nothing until it is issued.
DRAFT_TABLES = ("invoice_drafts", "invoice_draft_lines")
#: What approval was asked for. Holds no money.
ASK_TABLES = ("document_approval_asks",)
#: One payment for several customers: what is chosen and held, nothing booked.
OTHERS_TABLES = ("payments_for_others", "payment_for_others_lines")
#: The commands of that list's actions.
OTHERS_COMMANDS = tuple(
    f"billing.payment_for_others.{step}"
    for step in ("record", "hold", "take_back", "finish", "end")
)
#: What an account was before its customer. Holds no money.
GIFT_TABLES = ("account_gifts",)


#: The account first: it is the root every change to an account locks.
def _bank_fixed(db: Any, tenant_id: Any, code: str) -> str:
    """A receipt is booked to this bank's ledger account: a refund of it must
    reach the same account."""
    if names_bank(db, tenant_id, code):
        return "The ledger account is fixed once a payment names this bank account."
    return ""


LOCK_ORDER: tuple[str, ...] = (
    "billing_accounts",
    *DRAFT_TABLES,
    *OTHERS_TABLES,
    "documents",
    *(n for n in TENANT_TABLES if n not in ("billing_accounts", "documents")),
    *GIFT_TABLES,
)
_WRITERS = ("billing's commands", "billing's public functions until they close")

_ASKS_A_PAYOUT_RIGHT = (
    "billing.provider_loss.book",
    "billing.provider_loss.take_back",
)

#: The database rule that stops a command booking twice. The others are held by
#: the key in the kernel's repeat record, which each owner function writes.
_OWN_RULES = (
    ("billing.payout.book", "payout_bookings", "uq_payout_bookings_standing"),
    (
        "billing.payment.name_bank",
        "payment_bank_namings",
        "uq_payment_bank_namings_number",
    ),
    (
        "billing.account.create",
        "billing_accounts",
        "uq_billing_accounts_tenant_external_currency",
    ),
    (
        "billing.invoice.issue",
        "rated_obligations",
        "uq_rated_obligations_tenant_natural_key",
    ),
    ("billing.invoice.void", "document_events", "uq_document_events_tenant_kind"),
    (
        "billing.payment.receive",
        "confirmed_settlements",
        "uq_settlements_tenant_source_key",
    ),
    (
        "billing.goodwill.give",
        "non_cash_credit_grants",
        "uq_non_cash_credit_grants_source",
    ),
    (
        "billing.tax.record",
        "withholding_discharges",
        "uq_withholding_discharges_source",
    ),
    (
        "billing.tax.take_back",
        "withholding_discharges",
        "uq_withholding_discharges_source",
    ),
)
_REPEAT_RECORD = ("idempotency_records", "uq_idempotency_records_tenant_scope_key")
REPEAT_RULES = (
    *_OWN_RULES,
    *(
        (name, *_REPEAT_RECORD)
        for name in COMMANDS
        if name not in {command for command, _, _ in _OWN_RULES}
    ),
)

core = ModuleManifest(
    code="billing",
    signals=("billing.money_on_account",),
    keeps_money=True,
    still_open=STILL_OPEN,
    version="0.1.0a19",
    core=False,
    short_code="billing",
    migration_prefix="bi",
    migration_branch="billing",
    tables=(
        *TENANT_TABLES,
        *DRAFT_TABLES,
        *ASK_TABLES,
        *OTHERS_TABLES,
        *GIFT_TABLES,
        *INVOICE_SETUP_TABLES,
    ),
    platform_tables=PLATFORM_TABLES,
    money_tables=(
        *(
            MoneyTable(
                name,
                "open",
                # the daily job makes the totals; no command does
                writers=(*_WRITERS, "billing.daily_total")
                if name == "daily_totals"
                else _WRITERS,
                kind="money",
            )
            for name in (
                *TENANT_TABLES,
                *DRAFT_TABLES,
                *OTHERS_TABLES,
                *PLATFORM_TABLES,
            )
        ),
        *(
            MoneyTable(
                name,
                "reference",
                reason="Who was asked to approve what: no amount.",
                kind="reference",
            )
            for name in ASK_TABLES
        ),
        # whose an account was before its customer: no amount; written by the
        # four holder commands only (D-902)
        *(MoneyTable(name, "road", kind="log") for name in GIFT_TABLES),
        *(
            MoneyTable(
                name,
                "reference",
                reason="which account an invoice is paid into: no figure of money",
                kind="reference",
            )
            for name in INVOICE_SETUP_TABLES
        ),
    ),
    extension_points=(
        # with nobody there only an exempt line has an answer
        ExtensionPoint(
            LINE_TAX_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask(
                    "quote",
                    when="save",
                    refusals=(BillingError,),
                    shown="asker:billing.invoice_draft",
                ),
                Ask(
                    "determine",
                    when="save",
                    writes=True,
                    refusals=(BillingError,),
                    shown="asker:billing.invoice",
                ),
            ),
        ),
        # only data: the right a draft made from a document asks; none of it shown
        ExtensionPoint(DRAFT_BY_DOCUMENT_POINT, Partner, asks=(), shown="nothing"),
        # who sees of the names offered and noted: the giver (`lets_see`)
        ExtensionPoint(
            PAID_INTO_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("offered", when="save"),
                Ask("known", when="save", shown="nothing"),
                Ask("shown", when="page", shown="own_right"),
                Ask("lock", when="save", writes="locks", shown="nothing"),
                Ask("booked", when="save", shown="nothing"),
                Ask("noted", when="save"),
            ),
        ),
        ExtensionPoint(
            ACCOUNT_HOLDS_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            # who sees: unsaid; a hold can name another module's subscription
            asks=(Ask("holds", when="save"), Ask("tied", when="save")),
        ),
        ExtensionPoint(
            MONEY_DUE_POINT,
            Partner,
            # only queues work in billing's save; nothing comes back
            asks=(Ask("money_due", when="save", writes=True, shown="nothing"),),
        ),
        # the VAT that goes with daily totals, and the word of a tax
        ExtensionPoint(
            vat_sent.VAT_FACTS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("code_words", when="save"),
                Ask("take", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            ASSET_SALE_ACCOUNT_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # one call for the posting, one a page may make: a preview saves
            # nothing
            asks=(
                Ask("account", when="save", shown="asker:billing.invoice"),
                Ask("account_to_show", when="page", shown="asker:billing.invoice"),
            ),
        ),
        # kept on the invoice as billing's own copy
        ExtensionPoint(
            SELLER_POINT,
            Partner,
            asks=(Ask("details", when="save", shown="asker:billing.invoice"),),
        ),
        # kept on the invoice as billing's own copy
        ExtensionPoint(
            CUSTOMER_POINT,
            Partner,
            asks=(Ask("details", when="save", shown="asker:billing.invoice"),),
        ),
        ExtensionPoint(
            NUMBERS_POINT,
            Partner,
            asks=(
                Ask("has", when="save", shown="nothing"),
                # the number stands on the invoice or credit note
                Ask(
                    "allocate", when="save", writes=True, shown="asker:billing.invoice"
                ),
            ),
        ),
        ExtensionPoint(
            ACCOUNTS_POINT,
            Partner,
            asks=(
                # on the invoice: its readers, and its customer on the paper
                Ask(
                    "details",
                    when="save",
                    shown="asker:billing.invoice,billing.invoice_payment;"
                    "outsider:billing.billing_invoice",
                ),
                # no staff: a customer on their invoice or account, or the
                # holder of a pay link for an invoice or an order
                Ask(
                    "offered",
                    when="save",
                    shown="outsider:billing.billing_account,billing.billing_invoice,"
                    "sales.order",
                ),
            ),
        ),
        # with nobody there only an exempt charge has an answer
        ExtensionPoint(
            TAX_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                # also the coming price of a subscription, to its customer too
                Ask(
                    "of",
                    when="save",
                    refusals=(DocumentsRefused,),
                    shown="asker:billing.invoice,billing.invoice_draft,"
                    "money_flows.waiting_charge,sales.order,"
                    "subscriptions.subscription;"
                    "outsider:subscriptions.subscription",
                ),
                Ask(
                    "determine",
                    when="save",
                    writes=True,
                    refusals=(DocumentsRefused,),
                    shown="asker:billing.invoice",
                ),
                Ask(
                    "country",
                    when="save",
                    refusals=(DocumentsRefused,),
                    shown="asker:billing.invoice",
                ),
            ),
        ),
        # with nobody there, a void or credit note of registered tax is refused
        ExtensionPoint(
            SALE_TAX_POINT,
            Partner,
            absent=Absence.REFUSED,
            asks=(
                # tax's own refusals are ValueErrors, and billing may not
                # name them
                Ask(
                    "take",
                    when="save",
                    writes=True,
                    refusals=(ValueError,),
                    shown="nothing",
                ),
                Ask(
                    "again",
                    when="save",
                    writes=True,
                    refusals=(ValueError,),
                    shown="nothing",
                ),
            ),
        ),
        ExtensionPoint(
            IN_USE_FROM_POINT,
            Partner,
            absent=Absence.REFUSED,
            asks=(
                Ask("in_use_from", when="save", shown="asker:billing.invoice"),
                Ask("began", when="save", shown="asker:billing.invoice"),
            ),
        ),
        # paying in the customer portal: with no giver nothing is offered
        # who sees: unsaid; a customer pays and reads their own
        ExtensionPoint(
            PORTAL_PAYMENTS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("offer", when="save"),
                Ask("held", when="save"),
                Ask("started", when="save"),
                Ask("received", when="page"),
                Ask("beside", when="page"),
                Ask("note", when="page"),
                Ask("transfer_to", when="page"),
                Ask("pay", when="save", writes=True, refusals=(LinkRefused,)),
                Ask("add_money", when="save", writes=True, refusals=(LinkRefused,)),
                Ask("transfer", when="save", writes=True, refusals=(LinkRefused,)),
            ),
        ),
        ExtensionPoint(
            APPROVALS_POINT,
            Partner,
            absent=Absence.REFUSED,
            asks=(
                Ask("submit", when="save", writes=True, shown="nothing"),
                Ask("approve", when="save", writes=True, shown="nothing"),
                Ask("end", when="save", writes=True, shown="nothing"),
                # marks the approval used, in the save that does the act
                Ask("cleared", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            PAYERS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # who sees: unsaid; whether a payer is named goes to the customer
            asks=(
                Ask("on", when="save"),
                Ask("agreed", when="save", writes="locks"),
                Ask("named", when="page"),
                Ask("people", when="save"),
            ),
        ),
        # the customers' names, for the payments list; only where customers is
        ExtensionPoint(
            ACCOUNT_NAMES_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            # who sees: unsaid; a customer's name is shown beside accounts
            asks=(Ask("of", when="save"), Ask("matching", when="save")),
        ),
    ),
    api_routers=(daily_total_feed.router, control_figure.router),
    datasets=(*DATASETS, *overdue.DATASETS),
    jobs=(
        JobSpec(
            code="daily_total",
            handler="dotmac_billing.daily_total:daily_total_job",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            description="Total the kept bookings of each finished day.",
            # orders, position and the control figure are read at one moment
            snapshot=True,
        ),
        JobSpec(
            code="credit_waits",
            handler="dotmac_billing.credit_waits:credit_waits_job",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            mode="own_session",
            hard_limit_seconds=3000,
            pausable=False,  # money already gone back: its paper only
            permissions=("billing.invoice.credit",),
            description="Write the credit notes that waited for the tax register, "
            "and the paid days that waited for their use date.",
        ),
    ),
    lock_order=LOCK_ORDER,
    # the draft's "issue" asks billing.invoice.issue, the same right as above
    commands=(*COMMANDS, DRAFT_ISSUE, DRAFT_WITHDRAW, *OTHERS_COMMANDS),
    repeat_rules=REPEAT_RULES,
    # money is booked there when it is composed; without it, kept as orders
    # and "paid twice?" is answered for sales where it is there
    works_with=(
        "accounting",
        # the line under "What waits for me" while VAT has no answer
        "staff_workspace",
        "sales",
        # a waiting charge shows the tax of an amount (`billing.tax`)
        "money_flows",
        "reporting",
        "campaigns",
        "tax",
        # it answers subscriptions' closed-account question (D-875)
        "subscriptions",
        # and banking's: which payments are waited for, which ledger account
        # is fixed (D-608)
        "banking",
    ),
    links=(
        # A typed invoice or credit note waits for approval, where they run.
        LinkRef("dotmac_billing.approvals_link:module", ("billing", "approvals")),
        LinkRef("dotmac_billing.tax_link:module", ("billing", "tax")),
        LinkRef(
            "dotmac_billing.payment_import:module", ("billing", "imports", "customers")
        ),
        LinkRef("dotmac_billing.customer_had_link:module", ("billing", "customers")),
    ),
    contributions=(
        Contribution(WORK_POINT, VAT_ASKED),
        Contribution(
            "accounting.posting_books", Partner("billing", CATALOGUES[BILLING_OWNER])
        ),
        Contribution(
            "sales.paid_twice",
            SALES_PAID_TWICE,
            lets_see=LetsSee(
                (
                    "billing.billing_payment.occurred_at",
                    "billing.billing_payment.source_settlement_key",
                ),
                "To stop the same money being booked twice.",
            ),
        ),
        # subscriptions asks before it sells anything on an account
        Contribution("subscriptions.account_closed", Check("billing", closed_why)),
        Contribution("banking.ledger_account_uses", Partner("billing", _bank_fixed)),
        Contribution("banking.expected_money", Partner("billing", payments_waiting)),
        Contribution("campaigns.money", CAMPAIGN_MONEY),
        *(Contribution(MEASURES_POINT, item) for item in overdue.MEASURES),
        *(Contribution(REPORTS_POINT, report) for report in REPORTS),
        *(Contribution("accounting.month_open_items", item) for item in MONTH_ITEMS),
    ),
    setting_domains=("billing",),
    audit_actions=(
        *COMMANDS,
        DRAFT_ISSUE,
        DRAFT_WITHDRAW,
        *OTHERS_COMMANDS,
        "billing.payment_details.changed",
    ),
    words=(
        *audit_words(
            {"billing.payment_details.changed": "Where invoices say to pay changed"}
        ),
        *audit_words({name: said for name, (_, said, _) in COMMANDS.items()}),
        *audit_words(
            {
                DRAFT_ISSUE: "Typed invoice issued",
                DRAFT_WITHDRAW: "Invoice draft withdrawn",
            }
        ),
        *audit_words(
            dict(
                zip(
                    OTHERS_COMMANDS,
                    (
                        "Payment for others recorded",
                        "Money held for others",
                        "Part of a payment for others taken back",
                        "Payment for others finished",
                        "Payment for others ended",
                    ),
                    strict=True,
                )
            )
        ),
        _TITLE,
        _SECTION,
        _APPROVAL_SECTION,
        _MONTH_SECTION,
    ),
    health_sections=(COMPANY,),
    settings_groups=(SettingsGroup("billing", _TITLE, order=58),),
    settings_pages=(
        SettingsPageSpec(
            code="billing.money",
            title=_TITLE,
            group="billing",
            fields=tuple(
                SettingsField(
                    "billing",
                    key,
                    widget,
                    section=section,
                    guards=(
                        key
                        in ("credit_note_needs_approval", "credit_note_approval_above")
                    )
                    or key in _GUARDED,
                    checks=_SETTING_CHECKS.get(key),
                )
                for section, entries in (
                    (
                        "money",
                        (
                            ("tax_rate_required", "switch"),
                            ("invoice_other_date", "switch"),
                            ("payment_days", "number"),
                            ("certificate_wait_days", "number"),
                            ("charge_used_days_on_refund", "switch"),
                            ("goodwill_keeps_its_days", "switch"),
                            ("prepaid_paid_first", "choice"),
                            ("months_of_care_after_bounce", "number"),
                            ("tell_payment_bounced", "switch"),
                            ("deposit_booking", "choice"),
                            ("write_off_vat", "choice"),
                            ("asset_sales_elsewhere", "switch"),
                            ("bank_statements_where", "text"),
                        ),
                    ),
                    (
                        "approval",
                        (
                            ("typed_invoice_needs_approval", "switch"),
                            ("typed_invoice_approval_above", "number"),
                            ("credit_note_needs_approval", "switch"),
                            ("credit_note_approval_above", "number"),
                            ("invoices_cancelled_together", "switch"),
                        ),
                    ),
                    (
                        "month",
                        (
                            ("daily_totals_on", "switch"),
                            ("paid_twice_days", "number"),
                            ("same_lines_days", "number"),
                            ("draft_invoice_days", "number"),
                            ("age_bands_days", "text"),
                            ("month_drafts", "choice"),
                            ("month_unused_payments", "choice"),
                            ("month_totals", "choice"),
                            ("month_voided_not_billed", "choice"),
                        ),
                    ),
                )
                for key, widget in entries
            ),
            sections=(
                SettingsSection("money", _SECTION),
                SettingsSection("approval", _APPROVAL_SECTION),
                SettingsSection("month", _MONTH_SECTION),
            ),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
        SettingsPageSpec(
            code="billing.invoices",
            title=LocalizedText("billing.invoices.title", "What invoices say"),
            group="billing",
            fields=tuple(
                SettingsField(
                    "billing",
                    key,
                    widget,
                    section="money",
                    checks=_SETTING_CHECKS.get(key),
                )
                for key, widget in (
                    *((spec.key, "text") for spec in INVOICE_SPECS),
                    (CHARGES_VAT.key, "switch"),
                )
            ),
            sections=(
                SettingsSection(
                    "money", LocalizedText("billing.invoices.section", "Invoices")
                ),
            ),
            read=SETUP_CHANGE,
            manage=SETUP_CHANGE,
        ),
    ),
    requires=(
        MODULE_DATABASE_ROLES_V1.name,
        # an issued invoice asks whether the database was restored (bi_0051)
        APP_RESTORES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
    outbox_event_types=(
        "billing.posting.consequence.v1",
        "billing.withholding.released.v1",
        "billing.settlement.earmarked.v1",
        "billing.settlement.earmark.changed.v1",
        "billing.accounting.fact.v7",
        "billing.accounting.fact.v6",
        "billing.accounting.fact.v5",
        "billing.receivable.exposure.v2",
        "billing.accounting.fact.v4",
        "billing.accounting.fact.v1",
        "billing.accounting.fact.v2",
        "billing.accounting.fact.v3",
        "billing.receivable.position.v2",
        "billing.document.artifact.recorded.v1",
        "billing.document.artifact.repaired.v1",
        "billing.invoice.document.fact.v1",
        "billing.invoice.document.fact.v2",
        "billing.invoice.document.fact.v3",
        "billing.obligation.accepted.v1",
        "billing.receivable.exposure.v1",
        "billing.receivable.position.v1",
        "billing.settlement.accepted.v1",
    ),
    permissions=(
        # declared, or no key could be given it
        PermissionSpec(
            code=daily_total_feed.READ_SCOPE,
            description="Read the daily totals and control figures.",
            default_roles=("admin",),
        ),
        *_book_records.RIGHTS,
        PermissionSpec(
            code=SETUP_READ,
            description="See how invoices say to pay.",
            default_roles=_ADMIN,
        ),
        PermissionSpec(
            code=SETUP_CHANGE,
            description="Say how invoices are paid.",
            default_roles=_ADMIN,
            opens=(SETUP_READ,),
        ),
        PermissionSpec(
            code=DETAILS_CHANGE,
            description="Say where invoices tell customers to pay.",
            default_roles=_ADMIN,
            opens=(SETUP_READ,),
        ),
        PermissionSpec(
            code=daily_total_feed.READ_SCOPE,
            description="Read the daily totals and control figures with a key.",
            default_roles=_ADMIN,
        ),
        PermissionSpec(
            code=_SETTINGS,
            description="See and change billing's settings.",
            default_roles=_ADMIN,
        ),
        *(
            PermissionSpec(code=name, description=text, default_roles=roles)
            if roles and roles != (name,)
            # With no role named the right is its own role: nobody holds it
            # until an administrator gives it.
            else PermissionSpec(code=name, description=text, held_by_nobody=True)
            for name, (text, _, roles) in COMMANDS.items()
            # these two ask the payout's own rights and have none of their own
            if name not in _ASKS_A_PAYOUT_RIGHT
        ),
        *(
            PermissionSpec(
                code=code,
                description=said,
                held_by_nobody=True,
            )
            for code, said in (
                ("billing.pay_back.approve", "Be the second person for paying back."),
                (
                    "billing.pay_back.confirm_name",
                    "Accept another account name when paying credit back.",
                ),
            )
        ),
        PermissionSpec(
            code="billing.payment_for_others.finish",
            description="Finish a payment for others with nothing left to pay.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            code="billing.payment.for_others",
            description="Make, hold and end one payment for several customers.",
            default_roles=_ADMIN,
        ),
        PermissionSpec(
            code="billing.pay_link.make",
            description="Make or withdraw an invoice's pay link.",
            held_by_nobody=True,
        ),
        PermissionSpec(
            code=REPORT_READ,
            description="Read billing's lists for reports.",
            default_roles=_ADMIN,
        ),
        PermissionSpec(
            code="billing.withholding.freeze",
            description=(
                "Freeze expected withholding on an already issued invoice that has "
                "no frozen component. Append-only and Tax-confirmed; the actor, "
                "command id and reason are recorded on every row."
            ),
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="billing.opening_late_item.record",
            description=(
                "Record, apply or reverse a post-seal opening late item: a source "
                "open invoice the opening did not carry, or a source credit note "
                "applied to one open invoice. Books no revenue and no tax. "
                "Append-only; the actor, command id and evidence are recorded on "
                "every row."
            ),
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="billing.withholding.release",
            description=(
                "Tax correction: release expected withholding the customer did "
                "not deduct. Raises the cash the invoice requires; reduces no "
                "debt. Append-only; the actor, command id and reason are "
                "recorded on every row."
            ),
            default_roles=("admin",),
        ),
    ),
    tenant_requires=(TENANT_SCOPE_CATALOG_V1.name,),
    supported_plane_sets=(
        (ModulePlane.TENANT,),
        (ModulePlane.PLATFORM,),
        (ModulePlane.TENANT, ModulePlane.PLATFORM),
    ),
)

__all__ = ["core"]
