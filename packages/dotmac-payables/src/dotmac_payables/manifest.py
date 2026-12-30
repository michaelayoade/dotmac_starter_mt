"""Installable declaration for the tenant payables owner."""

from typing import Any

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.dataset_query import OrderBy, among, computed
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.lists import SUPPLIERS_SEE, FilterSpec, TabSpec
from dotmac_kernel.modules import LinkRef, ModulePlane, MoneyTable
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.portal_auth import shown_only_when
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.records import EntriesSection, RecordButton, RelationSpec
from dotmac_kernel.report_declarations import REPORTS_POINT
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import INSTALLER, LocalizedText
from dotmac_kernel.wording import audit_words
from dotmac_party import MERGED_POINT, OPENERS_POINT, opening_rights
from sqlalchemy import func, select

from dotmac_payables import (
    capitalise,
    contractor_invoice,
    contractor_portal,
    contractor_work,
    definitions,  # noqa: F401  (declares the kinds)
    held_accounts,
    invoice_offers,
    match,
    new_supplier,
    purchase_reports,
    receipt_booking,
    received,
    supplier_offers,
    supplier_party,
    supplier_reports,
    supplier_share,
    tax_hold,
    tax_on_bills,
    vendor_view,
    visit_actions,
    visits,
    withholding,
)
from dotmac_payables import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_payables import record_kinds as _record_kinds  # noqa: F401
from dotmac_payables.approving import APPROVAL
from dotmac_payables.dashboard import PAYABLES
from dotmac_payables.dashboard import SURFACE as DASHBOARD_SURFACE
from dotmac_payables.grounds import DOCUMENT_GROUND
from dotmac_payables.invoice_records import (
    ContractorInvoice,
    ContractorInvoiceWork,
    InvoiceOffer,
)
from dotmac_payables.models import TABLES, TaxDeferralPolicy
from dotmac_payables.money_checks import DRAFT_BILL_DAYS
from dotmac_payables.month import (
    MONTH_BILLS,
    MONTH_ITEMS,
    MONTH_VISITS,
    VISIT_MONTH_ITEMS,
)
from dotmac_payables.pay_these import PAY_THESE
from dotmac_payables.records import (
    ContractorMoney,
    ContractorReceived,
    ContractorUnknown,
    ContractorWork,
    SupplierAdvance,
    SupplierAdvanceUse,
    SupplierBankAccount,
    SupplierBill,
    SupplierBillLine,
    SupplierCredit,
    SupplierCreditLine,
    SupplierCreditUse,
    SupplierOffer,
    SupplierPaymentSheet,
    SupplierPaymentSheetLine,
    SupplierRefund,
    SupplierTerms,
    SupplierVisit,
)
from dotmac_payables.with_bank import BANK
from dotmac_payables.with_tax import TAX

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(
    [
        "most_of_order_ahead_percent",
        # "No", approve, pay, "Yes": the tax would leave with the payment
        "withholding_answer",
        "withholding_jurisdiction",
        "withhold_on_advances",
    ]
)

#: Whether tax is kept back is asked where a payment is approved and where an
#: advance is paid.
_TAX_KEPT = (
    ("payables.supplier_payment.approve",),
    ("payables.supplier_advance.pay",),
)

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "bill_ceiling": (("payables.supplier_bill.book",),),
    "most_of_order_ahead_percent": (("payables.contractor_invoice.approve",),),
    "price_tolerance_percent": (("payables.supplier_bill.book",),),
    "quantity_tolerance_percent": (("payables.supplier_bill.book",),),
    "visit_sheet_may_be_booked": (("payables.supplier_bill.book",),),
    "visit_tolerance_percent": (("payables.supplier_bill.book",),),
    "asset_lines": (),
    "tell_supplier_paid": (),
    "withholding_answer": _TAX_KEPT,
    "withholding_jurisdiction": _TAX_KEPT,
    "withholding_fact_kind": (),
    "withholding_basis": (),
    "withholding_account": (),
    "withhold_on_advances": (("payables.supplier_advance.pay",),),
    "visit_billing": (),
    "visit_draft_schedule": (),
    "contractors_hand_in": (),
}

_COMMANDS = (
    *names_of("payables", SupplierBill),
    *names_of("payables", SupplierCredit),
    *names_of("payables", SupplierCreditUse),
    *names_of("payables", SupplierPaymentSheet),
    *names_of("payables", SupplierAdvance),
    *names_of("payables", SupplierAdvanceUse),
    *names_of("payables", SupplierRefund),
    *names_of("payables", ContractorInvoice),
)

#: Written by the services named in their own module, and by the actions above.
_WRITERS = ("payables_services",)
#: What makes what is booked, by name.
_BOOKED_BY = {
    "supplier_invoices": (
        "payables.supplier_bill.book",
        "payables.supplier_bill.approve",
    ),
    "supplier_payments": ("payables.supplier_payment.approve",),
    "credit_notes": ("payables.supplier_credit.book", "payables.supplier_bill.reverse"),
}
_QUANTITY = {
    "supplier_invoice_lines",
    "credit_note_lines",
    "supplier_bill_lines",
    "supplier_credit_lines",
}
_REFERENCE = {
    "supplier_terms": "days to pay and usual accounts of a supplier; no amount",
    "supplier_bank_accounts": "where a supplier is paid; no amount",
    "supplier_offers": "a supplier another application sent; no amount",
    "supplier_shares": "what another application may read of a supplier; no amount",
    "contractor_money": "where supplier money leaves from; no amount",
    "contractor_unknown": "a visit only the finance application has; no amount",
    "contractor_answer_shares": "what another application may read; no amount",
    "tax_deferral_policies": "which accounts deferred tax moves between; no amount",
}


#: Added to, never changed.
_LOG = {"contractor_former_recipients"}


def _money_table(name: str) -> MoneyTable:
    if name in _REFERENCE:
        return MoneyTable(name, "reference", reason=_REFERENCE[name], kind="reference")
    kind = "quantity" if name in _QUANTITY else "log" if name in _LOG else "money"
    return MoneyTable(name, "open", writers=_BOOKED_BY.get(name, _WRITERS), kind=kind)


def _words(name: str, text: str) -> LocalizedText:
    return LocalizedText(f"payables.{name}", text)


_SPECS = (*match.SPECS, *withholding.SPECS)
_PERMISSION = "payables.settings.manage"
_KINDS = {"integer": "number", "string": "text", "boolean": "switch"}


def _untaxed_advances(scope: Any, value: str) -> Any:
    """Paid, not used up, nothing kept back (advances from before D-632 among
    them): a list to read, nothing is corrected by itself."""
    return select(SupplierAdvance.id).where(
        SupplierAdvance.tenant_id == scope.tenant_id,
        SupplierAdvance.status == "paid",
        SupplierAdvance.withheld.is_(None),
        SupplierAdvance.paid
        > func.coalesce(SupplierAdvance.used, 0)
        + func.coalesce(SupplierAdvance.refunded, 0),
    )


def _tab(standing: str, label: str, *, opens: bool = False) -> TabSpec:
    return TabSpec(
        standing,
        _words(f"tab_{standing}", label),
        {"standing": standing},
        opens=opens,
    )


def _by_supplier(word: str) -> tuple[FilterSpec, ...]:
    return (FilterSpec("supplier", _words("supplier", word), record="party"),)


# what a supplier's person reads here, only where the company says so
shown_only_when("payables", INSTALLER, SUPPLIERS_SEE)

module = module_manifest(
    resource(
        SupplierTerms,
        create=new_supplier.create,
        ask=new_supplier.ASK,
        refusals=new_supplier.REFUSALS,
        # likely doubles are looked for among what the person may see
        asks_rights=opening_rights,
        computed=(
            computed(
                "balance",
                "Left to pay",
                supplier_reports.balance_column,
                permission=supplier_reports.READ,
            ),
            computed(
                "overdue",
                "Overdue",
                supplier_reports.overdue_column,
                permission=supplier_reports.READ,
            ),
        ),
    ),
    resource(
        SupplierOffer,
        # taking one up looks for doubles of every kind of party (D-1456)
        asks_rights=lambda: {
            *rights_where_installed("payables.supplier.change")(),
            *opening_rights(),
        },
        changes=False,
        actions=supplier_offers.ACTIONS,
        computed=(computed("tax_note", "Tax number", supplier_offers.tax_number_note),),
        sections=(
            EntriesSection(
                "likely",
                _words("offer.likely", "Likely the same"),
                supplier_offers.likely_entries,
                read="payables.supplier.read",
                position=10,
            ),
        ),
    ),
    resource(SupplierBankAccount),
    resource(
        TaxDeferralPolicy,
        create=tax_hold.hold,
        changes=False,
        ask=tax_hold.ASK,
        computed=(
            computed("held_on", "Held on", tax_hold.held_on),
            computed("goes_to", "Goes to", tax_hold.goes_to),
            computed("set_by", "Set by", tax_hold.set_by),
        ),
    ),
    resource(
        SupplierVisit,
        actions=visit_actions.VISIT_ACTIONS,
        # and the bill's cancel, which an emptied sheet asks (visit_actions)
        asks_rights=lambda: (visits.BILL_VISITS, "payables.supplier_bill.cancel"),
        order=(OrderBy("approved_at"),),
        tabs=(
            _tab("waiting", "Approved, not billed", opens=True),
            _tab("no_payee", "Company not said"),
            _tab("set_aside", "To decide"),
            _tab("salary", "Own employees"),
            TabSpec("all", _words("tab_all", "All")),
        ),
        computed=(visit_actions.DAYS_WAITING,),
    ),
    resource(
        ContractorWork,
        changes=False,
        actions=(contractor_work.LEAVE_BILLED_THERE,),
        order=(OrderBy("asked_at"), OrderBy("approved_at")),
        tabs=(
            TabSpec(
                "asked_back",
                _words("tab_asked_back", "Asked back"),
                {"state": "asked_back"},
                opens=True,
            ),
            TabSpec(
                "approved",
                _words("tab_with_finance", "With finance"),
                {"state": "approved"},
            ),
            TabSpec(
                "being_finished",
                _words("tab_being_finished", "Released, being finished"),
                {"after_release": "released_being_finished"},
            ),
            TabSpec(
                "not_finished",
                _words("tab_not_finished", "Not finished"),
                {"after_release": "not_finished"},
            ),
            TabSpec("ended", _words("tab_released", "Released"), {"state": "ended"}),
            TabSpec("all", _words("tab_all", "All")),
        ),
    ),
    resource(
        ContractorMoney,
        changes=False,
        actions=(
            contractor_work.SEND_TO,
            contractor_work.BRING_BACK,
            contractor_work.LEAVE_THERE,
            contractor_work.FINANCE_GONE,
            received.COMPARED,
        ),
    ),
    resource(
        ContractorReceived,
        changes=False,
        actions=(received.DEALT_WITH,),
        asks_rights=lambda: (received.COMPARE,),
        order=(OrderBy("approved_at"),),
    ),
    resource(ContractorUnknown, changes=False),
    resource(
        InvoiceOffer,
        changes=False,
        actions=invoice_offers.ACTIONS,
        asks_rights=lambda: invoice_offers.ASKED_RIGHTS,
        order=(OrderBy("billed_on"),),
    ),
    resource(
        ContractorInvoice,
        lines=(resource(ContractorInvoiceWork),),
        others_decide=contractor_invoice.OTHERS_DECIDE,
        creates_when=contractor_invoice.offered,
        own_files_told=contractor_portal.their_file,
        files_told=contractor_portal.staff_file,
        # what the person compares with the paper before approving
        computed=(computed("total", "With tax", contractor_invoice.totals),),
        order=(OrderBy("billed_on"),),
    ),
    resource(
        SupplierBill,
        asks_rights=rights_where_installed(
            "payables.supplier_bill.without_order", visits.BILL_VISITS
        ),
        lines=(resource(SupplierBillLine),),
        actions=(PAY_THESE, *visit_actions.BILL_VISIT_ACTIONS),
        sections=(tax_on_bills.TAX,),
        filter_words=(
            *_by_supplier("Supplier"),
            FilterSpec(
                "purchase_order_id",
                _words("filter_order", "Purchase order"),
                common=False,
                record="purchase_order",
            ),
        ),
        computed=(
            computed("amount", "Amount", vendor_view.amount_column),
            computed("paid", "Paid", vendor_view.paid_column),
            visit_actions.UNUSED_ADVANCE,
        ),
    ),
    resource(
        SupplierCredit,
        lines=(resource(SupplierCreditLine),),
        filter_words=_by_supplier("Supplier"),
    ),
    resource(SupplierCreditUse),
    resource(
        SupplierPaymentSheet,
        lines=(resource(SupplierPaymentSheetLine),),
        filter_words=_by_supplier("Supplier"),
    ),
    resource(
        SupplierAdvance,
        saved_filters=(among("advance_tax", _untaxed_advances),),
        filter_words=(
            FilterSpec(
                "advance_tax",
                _words("filter_advance_tax", "Tax on the advance"),
                options=(
                    (
                        "none",
                        _words(
                            "filter_advance_tax_none",
                            "Paid, not used up, nothing kept back",
                        ),
                    ),
                ),
            ),
        ),
    ),
    resource(SupplierAdvanceUse),
    resource(SupplierRefund, filter_words=_by_supplier("Supplier")),
    code="payables",
    version="0.2.0a1",
    core=False,
    short_code="payables",
    migration_prefix="pa",
    migration_branch="payables",
    tables=TABLES,
    platform_tables=(),
    # what lets a bill and a price credit move what stock is worth
    command_grounds=(DOCUMENT_GROUND,),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
    ),
    links=(
        LinkRef("dotmac_payables.bank_link:module", ("payables", "banking")),
        LinkRef("dotmac_payables.tax_link:module", ("payables", "tax")),
        LinkRef(
            "dotmac_payables.procurement_link:module",
            ("payables", "procurement"),
        ),
        LinkRef("dotmac_payables.supplier_import:module", ("payables", "imports")),
    ),
    dependencies=("approvals", "party"),
    works_with=(
        "accounting",
        "assets",
        "banking",
        "integration",
        "people",
        "procurement",
        "projects",
        "reporting",
        "tax",
        "work_orders",
    ),
    api_routers=(
        supplier_share.router,
        contractor_work.router,
        received.router,
        contractor_invoice.router,
        invoice_offers.router,
    ),
    jobs=(
        JobSpec(
            code="supplier_share",
            handler="dotmac_payables.supplier_share:job",
            plane=ModulePlane.TENANT,
            interval_seconds=3600,
            description="Keep the supplier list other applications read.",
        ),
        JobSpec(
            code="contractor_work",
            handler="dotmac_payables.contractor_work:job",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            description="Say approved visits the finance application was not told.",
        ),
        JobSpec(
            code="contractor_answers",
            handler="dotmac_payables.received:job",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            description="Answer the other application per received visit.",
        ),
        JobSpec(
            code="invoice_answers",
            handler="dotmac_payables.invoice_offers:job",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            description="Answer the other application per received invoice.",
        ),
        JobSpec(
            code="visit_register",
            handler="dotmac_payables.visits:job",
            plane=ModulePlane.TENANT,
            interval_seconds=300,
            description="Keep the list of approved visits to bill.",
        ),
    ),
    datasets=(*supplier_reports.DATASETS, *purchase_reports.DATASETS),
    web_surfaces=(supplier_reports.SURFACE, DASHBOARD_SURFACE),
    column_catalogues=(PAYABLES.catalogue,),
    relations=(
        *(
            RelationSpec(
                key=key,
                label=_words(key, label),
                of="party",
                list_code=code,
                filter="supplier",
            )
            for key, label, code in (
                ("supplier_bills", "Supplier bills", "payables.supplier_bill"),
                ("supplier_payments", "Supplier payments", "payables.supplier_payment"),
                (
                    "supplier_credits",
                    "Credits from suppliers",
                    "payables.supplier_credit",
                ),
                (
                    "supplier_refunds",
                    "Refunds from suppliers",
                    "payables.supplier_refund",
                ),
            )
        ),
        RelationSpec(
            key="bills_of_order",
            label=_words("bills_of_order", "Supplier bills"),
            of="purchase_order",
            list_code="payables.supplier_bill",
            filter="purchase_order_id",
        ),
    ),
    record_buttons=(
        RecordButton(
            key="supplier_statement",
            label=_words("statement", "Statement"),
            of="supplier",
            route=supplier_reports.STATEMENT.web_page.route_name,
            permission=supplier_reports.READ,
            param="f.supplier",
        ),
        RecordButton(
            key="supplier_ageing",
            label=_words("ageing", "Ageing"),
            of="supplier",
            route=supplier_reports.AGEING.web_page.route_name,
            permission=supplier_reports.READ,
            param="f.supplier",
        ),
    ),
    extension_points=(
        # who sees: unsaid; the questions of a press show its choices to whoever
        # may press it. Without Banking everything is paid by hand (`_NoBank`)
        ExtensionPoint(
            BANK,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("standing", when="save"),
                Ask("claim", when="save", writes=True),
                Ask("note_paid", when="save", writes=True),
                Ask("note_received", when="save", writes=True),
                Ask("release", when="save", writes=True),
                Ask("account_paid_from", when="save"),
                Ask("accounts_to_choose", when="save"),
                Ask("left_choices", when="save"),
                Ask("our_account", when="save"),
            ),
        ),
        # it decides money: without Tax, what needs it is refused in words
        ExtensionPoint(
            TAX,
            Partner,
            single=True,
            absent=Absence.REFUSED,
            asks=(
                Ask("usual_rate", when="save"),
                Ask("deductible", when="save"),
                Ask("record", when="save", writes=True),
                Ask("take_back", when="save", writes=True),
                Ask("take_back_part", when="save", writes=True),
                Ask("count_again", when="save", writes=True),
                Ask("registered", when="save"),
                Ask("held_unfiled_day", when="save", writes=True),
                Ask("hold_periods", when="save", writes="locks"),
                Ask("places", when="page"),
                Ask("withhold", when="save", writes=True),
                Ask("give_back_withheld", when="save", writes=True),
            ),
        ),
        # nobody says visits: there is nothing to bill and no register is filled
        ExtensionPoint(
            visits.VISIT_SOURCE,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("approved", when="save"),),
        ),
        ExtensionPoint(
            visits.OWN_STAFF,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("employed_on", when="save"),),
        ),
        ExtensionPoint(
            visits.SUPPLIER_MEMBERS,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("members_on", when="save"),),
        ),
        ExtensionPoint(
            contractor_work.ANSWERS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("applications", when="page"),),
        ),
        ExtensionPoint(
            capitalise.POINT,
            Partner,
            absent=Absence.REFUSED,
            asks=(
                Ask("is_asset_line", when="save"),
                Ask("make", when="save", writes=True),
                Ask("made", when="save"),
                Ask("rate_of", when="save"),
                Ask("why_not", when="save"),
                Ask("gone", when="save"),
                Ask("withdraw", when="save", writes=True),
                Ask("correct", when="save", writes=True),
            ),
        ),
    ),
    contributions=(
        Contribution(OPENERS_POINT, supplier_party.SUPPLIER_OPENER),
        Contribution(MERGED_POINT, supplier_party.MERGE_GUARD),
        Contribution(
            "accounting.held_accounts", Partner("payables", held_accounts.held)
        ),
        *(Contribution(REPORTS_POINT, r) for r in purchase_reports.REPORTS),
        Contribution("approvals.processes", APPROVAL),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        Contribution(
            "projects.costs", Partner("payables", supplier_reports.SupplierCost())
        ),
        Contribution(
            "assets.vehicle_costs",
            Partner(
                "payables", supplier_reports.SupplierVehicleCost(), "supplier bills"
            ),
        ),
        receipt_booking.CONTRIBUTION,
        Contribution("work_orders.payee", Partner("payables", visits.PayeeRoad())),
        Contribution(
            "work_orders.billed",
            Partner("payables", contractor_work.WorkRoad()),
            lets_see=LetsSee(
                (
                    "payables.supplier_bill.number",
                    "payables.contractor_work.application",
                    "payables.contractor_work.asked_at",
                    "payables.contractor_work.booked_on",
                ),
                "Who takes an approval off a visit reads why the bill holds it.",
            ),
        ),
        Contribution("accounting.month_open_items", VISIT_MONTH_ITEMS),
    ),
    permissions=(
        # declared, or no key could be given them
        PermissionSpec(
            code=contractor_work.READ_SCOPE,
            description="Read the contractors' work the finance application reads.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=contractor_work.SWITCH,
            description="Say where supplier money leaves from.",
            default_roles=("admin",),
            opens=("payables.contractor_work.read",),
        ),
        PermissionSpec(
            code=received.READ_SCOPE,
            description="Read what is answered about received contractors' visits.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=received.COMPARE,
            description="Say the bank was compared; close a line one side has.",
            default_roles=("admin",),
            opens=("payables.contractor_work.read", "payables.supplier_visit.read"),
        ),
        PermissionSpec(
            code=contractor_invoice.READ_SCOPE,
            description="Read the contractors' invoices another application pays.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=contractor_invoice.FILES_SCOPE,
            description="Take the files of those invoices.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=invoice_offers.READ_SCOPE,
            description="Read what is answered about received contractors' invoices.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=supplier_share.READ_SCOPE,
            description="Read the list of suppliers another application reads.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=supplier_share.CONTACT_SCOPE,
            description="Read the suppliers' e-mail and phone in that list.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code="payables.supplier.identity",
            description="See and enter a supplier's identity details.",
            default_roles=("admin",),
        ),
        # whoever pays also records what comes back, and may open its page
        PermissionSpec(
            code="payables.supplier_payment.pay",
            description="Pay: supplier payment.",
            default_roles=("admin",),
            opens=("payables.supplier_payment.read", "payables.supplier_refund.read"),
        ),
        PermissionSpec(
            code=supplier_reports.READ,
            description="See what is owed to suppliers: balances and statements.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=supplier_reports.EXPORT,
            description="Take the supplier reports out in a file.",
            default_roles=("admin",),
            opens=(supplier_reports.READ,),
        ),
        PermissionSpec(
            code="payables.supplier_bill.without_order",
            description="Book a supplier bill that names no order.",
            default_roles=("admin",),
        ),
        PermissionSpec(
            code=visits.BILL_VISITS,
            description="Bill approved visits: make and change these drafts.",
            default_roles=("admin",),
            opens=("payables.supplier_visit.read", "payables.supplier_bill.read"),
        ),
        PermissionSpec(
            code=_PERMISSION,
            description="Set how supplier bills are checked and tax withheld.",
            default_roles=("admin",),
        ),
    ),
    commands=_COMMANDS,
    audit_actions=_COMMANDS,
    lock_order=(
        "contractor_invoices",
        "contractor_invoice_work",
        "contractor_money",
        "contractor_work",
        "contractor_unknown",
        "contractor_received",
        "invoice_offers",
        "supplier_payment_sheets",
        "supplier_payment_sheet_lines",
        "supplier_bills",
        "supplier_bill_lines",
        "supplier_visit_bills",
        "supplier_visits",
        "supplier_credits",
        "supplier_credit_lines",
        "supplier_credit_uses",
        "supplier_advance_uses",
        "supplier_advances",
        "supplier_refunds",
        "credit_notes",
        "supplier_payments",
        "supplier_payment_allocations",
        "payment_obligations",
        "supplier_invoices",
        "liability_events",
        "tax_deferral_policies",
        "contractor_invoice_shares",
        "contractor_former_recipients",
    ),
    money_tables=tuple(_money_table(name) for name in TABLES),
    setting_domains=(match.AREA,),
    settings_pages=(
        SettingsPageSpec(
            code="payables.bills",
            title=_words("page_bills", "Supplier bills"),
            group="purchasing",
            order=20,
            fields=(
                *(
                    SettingsField(
                        match.AREA,
                        s.key,
                        "choice"
                        if s.allowed or s.choices
                        else _KINDS[s.value_type.value],
                        section="bills",
                        checks=_SETTING_CHECKS.get(s.key),
                        guards=s.key in _GUARDED,
                    )
                    for s in _SPECS
                ),
                SettingsField(
                    match.AREA,
                    MONTH_BILLS.key,
                    "choice",
                    section="bills",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    match.AREA,
                    DRAFT_BILL_DAYS.key,
                    "number",
                    section="bills",
                    checks=(),
                ),
                *(
                    SettingsField(
                        match.AREA,
                        s.key,
                        "choice" if s.allowed else _KINDS[s.value_type.value],
                        section="visits",
                        checks=_SETTING_CHECKS.get(s.key),
                    )
                    for s in visits.SPECS
                ),
                SettingsField(
                    match.AREA,
                    MONTH_VISITS.key,
                    "choice",
                    section="visits",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                *(
                    SettingsField(
                        match.AREA,
                        s.key,
                        _KINDS[s.value_type.value],
                        section="contractors",
                        checks=_SETTING_CHECKS.get(s.key),
                        guards=s.key in _GUARDED,
                    )
                    for s in contractor_portal.SPECS
                ),
            ),
            sections=(
                SettingsSection("bills", _words("section_bills", "Bills")),
                SettingsSection("visits", _words("section_visits", "Visits to bill")),
                SettingsSection(
                    "contractors", _words("section_contractors", "Contractors")
                ),
            ),
            search=("supplier", "bill", "withholding"),
            read=_PERMISSION,
            manage=_PERMISSION,
        ),
    ),
    settings_groups=(
        SettingsGroup("purchasing", _words("group_purchasing", "Purchasing"), order=60),
    ),
    words=(
        _words("supplier", "Supplier"),
        _words("supplier_bills", "Supplier bills"),
        _words("supplier_credits", "Credits from suppliers"),
        _words("supplier_payments", "Supplier payments"),
        _words("supplier_refunds", "Refunds from suppliers"),
        _words("statement", "Statement"),
        _words("ageing", "Ageing"),
        _words("page_bills", "Supplier bills"),
        _words("section_bills", "Bills"),
        _words("section_visits", "Visits to bill"),
        _words("tab_waiting", "Approved, not billed"),
        _words("tab_no_payee", "Company not said"),
        _words("tab_set_aside", "To decide"),
        _words("tab_salary", "Own employees"),
        _words("tab_all", "All"),
        *(
            _words(f"field_{match.AREA}_{s.key}", s.label or s.key)
            for s in visits.SPECS
        ),
        _words("group_purchasing", "Purchasing"),
        *(_words(f"field_{match.AREA}_{s.key}", s.label or s.key) for s in _SPECS),
        *(
            _words(f"option_{match.AREA}_{key}", said)
            for key, said in (
                ("withholding_answer_not_said", "Not said yet"),
                ("withholding_answer_yes", "Yes"),
                ("withholding_answer_no", "No"),
                ("bill_ceiling_show", "Show it"),
                ("bill_ceiling_warn", "Warn: ask for an explanation"),
                ("bill_ceiling_refuse", "Refuse it"),
            )
        ),
        *audit_words(
            {
                "payables.supplier_bill.book": "Supplier bill booked",
                "payables.supplier_bill.ask": "Supplier bill sent for approval",
                "payables.supplier_bill.approve": "Supplier bill approved and booked",
                "payables.supplier_bill.cancel": "Supplier bill cancelled",
                "payables.supplier_bill.reverse": "Supplier bill reversed",
                "payables.supplier_credit.book": "Supplier credit booked",
                "payables.supplier_credit.cancel": "Supplier credit cancelled",
                "payables.supplier_credit.reverse": "Supplier credit reversed",
                "payables.supplier_credit_use.apply": "Credit set against a bill",
                "payables.supplier_credit_use.cancel": "Credit use cancelled",
                "payables.supplier_credit_use.reverse": "Credit use reversed",
                "payables.supplier_payment.approve": "Supplier payment approved",
                "payables.supplier_payment.pay": "Supplier payment paid",
                "payables.supplier_payment.cancel": "Supplier payment cancelled",
                "payables.supplier_payment.reverse": "Supplier payment reversed",
                "payables.supplier_advance.pay": "Advance paid",
                "payables.supplier_advance.cancel": "Advance cancelled",
                "payables.supplier_advance.reverse": "Advance reversed",
                "payables.supplier_advance_use.apply": "Advance taken off a bill",
                "payables.supplier_advance_use.cancel": "Advance settlement cancelled",
                "payables.supplier_advance_use.reverse": "Advance settlement reversed",
                "payables.supplier_refund.record": "Refund from a supplier recorded",
                "payables.supplier_refund.cancel": "Refund from a supplier cancelled",
                "payables.supplier_refund.reverse": "Refund from a supplier reversed",
            }
        ),
    ),
)

__all__ = ["module"]
