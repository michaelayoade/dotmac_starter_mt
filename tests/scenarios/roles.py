"""Every right the walks' people hold, in one place.

These are the walks' people, not product roles. When the role pack is on the
line, its roles replace these sets here and nowhere else.
"""

from __future__ import annotations

# -- single jobs, as the money scenarios' steps name them ---------------------
BOOKKEEPING = (
    "accounting.period.change",
    "accounting.period.open",
    "accounting.fiscal_year.read",
    "accounting.fiscal_year.change",
    "accounting.account.read",
    "accounting.account.change",
    "accounting.account_category.read",
    "accounting.account_category.change",
    "accounting.settings.manage",
)
TERMS = ("billing.terms.record_default",)
# the address names an area, which the person has to be able to read (D-1712)
OPEN_CUSTOMER = ("customers.read", "customers.manage", "place.read")
OPEN_ACCOUNT = ("billing.account.create", "billing.account.read", "customers.read")
PRICE_PLAN = (
    "subscriptions.plan.read",
    "subscriptions.plan.write",
    "subscriptions.plan.price",
)
TAX_SETUP = (
    "tax.authority.read",
    "tax.authority.change",
    "tax.jurisdiction.read",
    "tax.jurisdiction.change",
    "tax.code.read",
    "tax.code.change",
)
SUBSCRIBE = (
    "customers.read",
    "subscriptions.plan.read",
    "subscriptions.subscription.read",
    "subscriptions.subscription.write",
)
ACTIVATE = (
    "subscriptions.subscription.read",
    "subscriptions.subscription.activate",
)
RECEIVE = ("billing.payment.receive", "billing.account.read")
# what the charge run asks of the person who starts it
CHARGE = (
    "subscriptions.subscription.read",
    "billing.invoice.issue",
    "billing.payment.spread",
    "billing.tax.record",
)
END = ("subscriptions.subscription.read", "subscriptions.subscription.cancel")
GIVE_BACK = ("billing.payment.give_back", "billing.payment.bounce")
CREDIT = ("billing.invoice.read", "billing.invoice.credit")
SLIP_DESK = (
    "payments.slip.read",
    "payments.slip.submit",
    "payments.slip.approve",
    "billing.account.read",
    "billing.invoice.read",
    "banking.statement.read",
    "banking.statement_line.read",
    "banking.statement.match",
)
CHASER = (
    "collections.chasing_case.read",
    "collections.arrangement.read",
    "collections.arrangement.agree",
    "billing.account.read",
    "billing.invoice.read",
)
MATERIALS = (
    "inventory.item.read",
    "inventory.warehouse.read",
    "inventory.material_request.read",
    "inventory.material_request.change",
    "inventory.material_request.submit",
    "inventory.material_request.approve",
    "inventory.material_request_line.change",
    "inventory.stock_movement.read",
    "inventory.stock_movement.book",
)
ADD_ON = (
    "subscriptions.plan.read",
    "subscriptions.plan.price",
    "subscriptions.subscription.read",
    "subscriptions.subscription.write",
)
STATEMENT = ("billing.account.read", "billing.invoice.issue")
LEAVE_DESK = (
    "people.leave_type.read",
    "people.leave_type.change",
    "people.leave.read",
    "people.leave.grant",
    "people.leave.approve",
    "people.leave.decide",
)

STOCK_SETUP = (
    "accounting.account.read",
    "accounting.settings.manage",
    "inventory.stock_posting.read",
    "inventory.stock_posting.change",
    "inventory.item.read",
    "inventory.item.change",
    "inventory.warehouse.read",
    "inventory.warehouse.change",
)
RECEIVE_STOCK = (
    "inventory.item.read",
    "inventory.warehouse.read",
    "inventory.stock_movement.read",
    "inventory.stock_movement.change",
    "inventory.stock_movement.book",
    "inventory.stock_movement_line.change",
)
DO_VISIT = (
    "inventory.item.read",
    "inventory.warehouse.read",
    "work_orders.visit.read",
    "work_orders.visit.change",
    "work_orders.visit_material.change",
)
APPROVE_VISIT = ("work_orders.visit.read", "work_orders.material.book")

TYPE_BILL = (
    "accounting.account.read",
    "payables.supplier_bill.read",
    "payables.supplier_bill.change",
    "payables.supplier_bill_line.change",
    "party.party.read",
    "payables.supplier.read",
)
BOOK_BILL = ("payables.supplier_bill.read", "payables.supplier_bill.book")
PREPARE_PAYMENT = (
    "accounting.account.read",
    "payables.supplier_bill.read",
    "payables.supplier_payment.read",
    "payables.supplier_payment.change",
    "payables.supplier_payment_line.change",
)
APPROVE_PAYMENT = (
    "payables.supplier_payment.read",
    "payables.supplier_payment.approve",
)
PAY_SUPPLIER = ("payables.supplier_payment.read", "payables.supplier_payment.pay")


def of(*jobs: tuple[str, ...]) -> frozenset[str]:
    """The rights of one person who does these jobs."""
    return frozenset().union(*jobs)


# -- the people of the two customer walks -------------------------------------
SETUP = of(BOOKKEEPING, TERMS, PRICE_PLAN, TAX_SETUP, ("billing.terms.record",))
SALES = frozenset(
    {
        "customers.read",
        "sales.lead.read",
        "sales.lead.change",
        "sales.quote.read",
        "sales.quote.change",
        "sales.quote.send",
        "sales.quote.accept",
        "sales.quote_line.read",
        "sales.quote_line.change",
        "sales.order.read",
    }
)
OFFICE = of(OPEN_ACCOUNT, SUBSCRIBE, ACTIVATE, ("billing.account.read",))
DISPATCH = frozenset(
    {
        "customers.read",
        "work_orders.visit.read",
        "work_orders.visit.change",
        "party.party.read",
    }
)
NETWORK = frozenset({"network_access.login.read", "network_access.login.password"})
FINANCE = of(RECEIVE, ("billing.account.read", "billing.invoice.read"))
FRONT = of(OFFICE, OPEN_CUSTOMER)
LEAVING = of(
    OFFICE,
    END,
    ("billing.invoice.issue",),
)

# -- closing a month ----------------------------------------------------------
_JOURNAL = ("accounting.account.read", "accounting.journal.read")
BOOKKEEPER = frozenset(
    {*_JOURNAL, "accounting.journal.change", "accounting.fiscal_year.read"}
)
JOURNAL_APPROVER = frozenset({*_JOURNAL, "accounting.journal.approve"})
JOURNAL_POSTER = frozenset({*_JOURNAL, "accounting.journal.post"})
CONTROLLER = frozenset(
    {
        "accounting.fiscal_year.read",
        "accounting.report.read",
        "accounting.period.close",
        "accounting.period.reopen",
    }
)

# -- a new employee -----------------------------------------------------------
HR = frozenset(
    {
        "people.employee.read",
        "people.employee.change",
        "people.contract.read",
        "people.contract.change",
    }
)
PAY_SETUP = frozenset(
    {
        "payroll.pay_agreement.read",
        "payroll.pay_agreement.change",
    }
)
TREASURY = frozenset(
    {
        "banking.account.read",
        "banking.account.change",
        "banking.bank.read",
        "banking.bank.change",
    }
)
PAY_MAKER = frozenset({"payroll.run.read", "payroll.run.propose"})
PAY_APPROVER = frozenset({"payroll.run.read", "payroll.run.approve"})
PAY_POSTER = frozenset({"payroll.run.read", "payroll.run.post"})
PAY_PAYER = frozenset({"payroll.run.read", "payroll.run.pay", "banking.account.read"})

# -- the service record and an outage -----------------------------------------
SERVICE_DESK = of(
    ("subscriptions.subscription.read", "customers.read"),
    ("services.service.read", "services.service.write"),
)
NOC = frozenset(
    {
        "network_observability.alert.read",
        "network_observability.alert.change",
        "network_assurance.incident.read",
        "network_assurance.incident.change",
    }
)

# -- a complaint --------------------------------------------------------------
SUPPORT = frozenset(
    {"customers.read", "ticketing.read", "ticketing.work", "ticketing.administer"}
)

# -- buying -------------------------------------------------------------------
_REQUEST = (
    "procurement.purchase_request.read",
    "procurement.purchase_request_line.read",
)
_ORDER = ("procurement.purchase_order.read", "procurement.purchase_order_line.read")
REQUESTER = frozenset(
    {
        *_REQUEST,
        "inventory.item.read",
        "procurement.purchase_request.change",
        "procurement.purchase_request_line.change",
        "procurement.purchase_request.submit",
    }
)
BUDGET_HOLDER = frozenset({*_REQUEST, "procurement.purchase_request.authorize_budget"})
REQUEST_APPROVER = frozenset({*_REQUEST, "procurement.purchase_request.approve"})
BUYER = frozenset(
    {
        *_REQUEST,
        *_ORDER,
        "inventory.item.read",
        "procurement.purchase_request.source",
        "procurement.purchase_order.change",
        "procurement.purchase_order_line.change",
        "procurement.purchase_order.submit",
        "procurement.purchase_order.send",
        "party.party.read",
        "payables.supplier.read",
    }
)
ORDER_APPROVER = frozenset({*_ORDER, "procurement.purchase_order.approve"})
STOREKEEPER = of(
    _ORDER,
    RECEIVE_STOCK,
    (
        "procurement.goods_receipt.read",
        "procurement.goods_receipt.change",
        "procurement.goods_receipt_line.change",
        "procurement.goods_receipt.accept",
    ),
)
BILL_CLERK = of(
    _ORDER,
    TYPE_BILL,
    BOOK_BILL,
    ("procurement.purchase_order.make_bill",),
)

# -- a reseller ---------------------------------------------------------------
RESELLER_DESK = frozenset(
    {
        "customers.read",
        "customers.manage",
        "reseller_management.account.read",
        "reseller_management.account.change",
        "reseller_management.member.read",
        "reseller_management.member.change",
        "reseller_management.customer.read",
        "reseller_management.customer.change",
        "reseller_management.request.read",
        "reseller_management.request.change",
        "reseller_management.request.review",
        "reseller_management.request.schedule",
        "reseller_management.request.complete",
        "party.party.read",
    }
)

# -- from advert to sale ------------------------------------------------------
ENQUIRIES = of(
    (
        "sales.lead.read",
        "sales.lead.change",
        "sales.lead.contacted",
        "sales.lead.qualified",
        "sales.lead_enquiry.read",
        "sales.lead_enquiry.change",
    ),
)
# -- a campaign ---------------------------------------------------------------
CAMPAIGNER = frozenset(
    {
        "campaigns.campaign.read",
        "campaigns.campaign.change",
        "campaigns.campaign.choose",
        "campaigns.campaign.send_now",
    }
)

# -- referrals ----------------------------------------------------------------
REFERRAL_DESK = frozenset(
    {
        "referrals.programme.read",
        "referrals.programme.change",
        "referrals.code.read",
        "referrals.code.change",
        "referrals.referral.read",
    }
)

# -- a month's salaries to the bank -------------------------------------------
PAY_ACCOUNT_CLERK = frozenset(
    {"payroll.pay_account.read", "payroll.pay_account.change"}
)
PAY_ACCOUNT_APPROVER = frozenset(
    {"payroll.pay_account.read", "payroll.pay_account.approve"}
)
BANK_FILE_MAKER = frozenset(
    {
        "banking.account.read",
        "banking.bank_file.read",
        "banking.bank_file.make",
        "payroll.run.read",
        "payroll.run.pay",
    }
)
BANK_CONFIRMER = frozenset(
    {"banking.bank_file.read", "banking.bank_file.confirm", "payroll.run.pay"}
)
LAYOUT_MAKER = frozenset({"reporting.layouts.manage"})

# -- an expense claim ---------------------------------------------------------
FX_RATES = frozenset({"fx_policy.rate.read", "fx_policy.rate.change"})
EXPENSE_SETUP = frozenset(
    {"expenses.categories.read", "expenses.settings.manage", "accounting.account.read"}
)
CLAIMANT = frozenset(
    {"expenses.claims.read", "expenses.claims.submit", "expenses.categories.read"}
)
CARD_KEEPER = frozenset(
    {
        "expenses.cards.read",
        "expenses.card_line.read",
        "expenses.cards.manage",
        "expenses.cards.statement",
        "accounting.account.read",
    }
)
EXPENSE_PAYER = frozenset(
    {
        "expenses.claims.read",
        "expenses.payments.record",
        "accounting.account.read",
    }
)

# -- a purchase return --------------------------------------------------------
RETURNER = frozenset(
    {
        "procurement.goods_receipt.read",
        "procurement.goods_receipt_line.read",
        "procurement.supplier_return.read",
        "procurement.supplier_return.change",
        "procurement.supplier_return_line.change",
        "inventory.item.read",
    }
)
RETURN_SENDER = frozenset(
    {
        "procurement.supplier_return.read",
        "procurement.supplier_return.send",
        "inventory.item.read",
        "inventory.warehouse.read",
    }
)

# -- a stock count ------------------------------------------------------------
_STOCK_SEEN = (
    "inventory.item.read",
    "inventory.warehouse.read",
    "inventory.stock_movement.read",
)
COUNTER = frozenset(
    {
        *_STOCK_SEEN,
        "inventory.stock_movement.change",
        "inventory.stock_movement_line.change",
    }
)
COUNT_BOOKER = frozenset({*_STOCK_SEEN, "inventory.stock_movement.book"})

# -- an asset -----------------------------------------------------------------
ASSET_KEEPER = frozenset(
    {
        "assets.category.read",
        "assets.category.change",
        "assets.asset.read",
        "assets.asset.change",
        "assets.asset.use",
        "assets.asset.cost",
        "assets.disposal.read",
        "assets.disposal.change",
        "accounting.account.read",
    }
)
ASSET_ACCOUNTANT = frozenset(
    {
        "assets.asset.read",
        "assets.write_off.read",
        "assets.write_off.change",
        "assets.write_off.book",
        "assets.disposal.read",
        "assets.disposal.book",
        "accounting.account.read",
    }
)
ASSET_APPROVER = frozenset(
    {"assets.asset.read", "assets.disposal.read", "assets.disposal.approve"}
)

# -- a change to a running service ---------------------------------------------
CHANGES = frozenset(
    {
        "customers.read",
        "subscriptions.subscription.read",
        "services.service.read",
        "service_changes.change_request.read",
        "service_changes.change_request.write",
        "service_changes.change_request.confirm",
        "service_changes.change_request.apply",
    }
)
PLACES = frozenset({"place.read", "place.change"})

# -- a bank statement ---------------------------------------------------------
RECONCILER = frozenset(
    {
        "banking.account.read",
        "banking.statement.read",
        "banking.statement_line.read",
        "banking.statement.import",
        "banking.statement.match",
        "banking.match.read",
        "banking.reconciliation.read",
        "banking.reconciliation.prepare",
        "banking.reconciliation.approve",
    }
)

# -- a VAT return -------------------------------------------------------------
TAX_OFFICER = frozenset(
    {
        "tax.return.read",
        "tax.return.change",
        "tax.return.approve",
        "tax.return.file",
    }
)
#: Records what was paid to the tax office.
TAX_PAYER = frozenset({"tax.return.read", "tax.payment.read", "tax.payment.change"})
#: Asks a customer to pay an invoice online.
ASKER = frozenset({"payments.ask.read", "payments.ask.create", "billing.invoice.read"})
#: Types an invoice and issues it.
BY_HAND = frozenset(
    {
        "billing.invoice_draft.read",
        "billing.invoice.draft",
        "billing.invoice.issue",
        "billing.account.read",
    }
)
#: Records that a payment bounced. The right is its own from build/billing.
BOUNCE = frozenset(
    {"billing.payment.give_back", "billing.payment.bounce", "billing.account.read"}
)
#: Lays out a tax return.
LAYOUT = frozenset(
    {
        "tax.return_layout.read",
        "tax.return_layout.change",
        "tax.code.read",
        "tax.jurisdiction.read",
    }
)
