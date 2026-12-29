"""Tenant-only module declaration for the Expenses owner."""

from dotmac_approvals import APPROVAL_PROCESSES_V1, PROCESS_POINT
from dotmac_files import FILE_USES_POINT, RECORD_FILES_POINT, FileUse
from dotmac_kernel import other_work
from dotmac_kernel.automation_port import RuleExample, offer_example
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.modules import Contribution, LinkRef, MoneyTable, OpenWork
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    PARTY_PERSON_CATALOG_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_expenses import (
    claim_received,
    claim_records,
    claim_sending,
    definitions,  # noqa: F401  (declares the kinds)
    forms,
    held_accounts,
)
from dotmac_expenses import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_expenses.card_feed import FEED_POINT
from dotmac_expenses.card_settings import (
    CARD_BANK_FEED,
    CARD_CATEGORIES,
    CARD_EXPLAIN_DAYS,
    CARD_HOLDER_DAYS,
    CARD_RATE_ACCOUNT,
    CARD_WAITING_ACCOUNT,
    MONTH_CARD_LATE,
    MONTH_CARD_LINES,
    SAME_AMOUNT,
    SAME_AMOUNT_DAYS,
)
from dotmac_expenses.claim_ground import CLAIM_GROUND
from dotmac_expenses.contracts import ExpensesError
from dotmac_expenses.costs import ClaimCosts, ClaimVehicleCosts
from dotmac_expenses.findings import ADVANCE_APPROVALS, CLAIM_APPROVALS, LIMITS
from dotmac_expenses.inbox import PROCESSES
from dotmac_expenses.models import (
    TENANT_TABLES,
    CardLine,
    CashAdvance,
    CompanyCard,
    ExpenseCategory,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpensePolicy,
    ExpensePolicyRule,
)
from dotmac_expenses.money_settings import (
    ADVANCE_ACCOUNT,
    CLAIM_EXPIRY_DAYS,
    CLAIM_VAT,
    OWED_ACCOUNT,
    PROPOSED_BANK,
    SECONDARY_APPROVER,
    SECONDARY_FROM,
    VAT_ACCOUNT,
)
from dotmac_expenses.month import (
    CARD_LATE_MONTH_ITEMS,
    CARD_MONTH_ITEMS,
    MONTH_CLAIMS,
    MONTH_ITEMS,
)
from dotmac_expenses.receipt_access import RECEIPTS_OF_LINES, RECEIPTS_OF_RECEIVED
from dotmac_expenses.record_buttons import wire
from dotmac_expenses.steps import STEPS
from dotmac_expenses.waits import CARDS_WAITING  # noqa: F401  installs them
from dotmac_expenses.web import PAGE_WORDS, RECEIPT_USE, SURFACE

_FILES = LocalizedText("expenses.section_files", "Receipts")
_GROUP = LocalizedText("expenses.group_settings", "Expenses")
_PAGE = LocalizedText("expenses.page_settings", "Expenses")
_SECTION = LocalizedText("expenses.section_money", "Money")


_NAMES = {
    name: f"{step.label}: {model.__kind__.name}"
    for model in (ExpenseClaim, CashAdvance, ExpensePolicy, CompanyCard, CardLine)
    for name, step in zip(
        names_of("expenses", model), model.__kind__.lifecycle.actions, strict=True
    )
} | STEPS


def _open(table: str, kind: str) -> MoneyTable:
    # Written by this module's own services: it has no commands yet.
    return MoneyTable(table, "open", writers=("dotmac_expenses",), kind=kind)


def _right(code: str, description: str) -> PermissionSpec:
    return PermissionSpec(code=code, description=description, default_roles=("admin",))


_CLAIM_ASKED, _ADVANCE_ASKED = PROCESSES
_DECIDES = "Who is asked to decide now reads what they decide on."
_CLAIM_READ = LetsSee(
    (
        "expenses.expense_claim.purpose",
        "expenses.expense_claim.reference",
        "expenses.expense_claim.paid_by",
        "expenses.expense_claim.currency_code",
        "expenses.expense_claim_line.expense_date",
        "expenses.expense_claim_line.description",
        "expenses.expense_claim_line.claimed_amount",
        "expenses.expense_claim_line.approved_amount",
    ),
    _DECIDES,
)
_ADVANCE_READ = LetsSee(("expenses.cash_advance.purpose",), _DECIDES)

#: The acts each of these settings checks (`SettingsField.checks`); ``()``: a
#: working choice. A key not named here has not been judged, and is reported.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "claim_liability_account_id": (),
    "advance_account_id": (),
    "proposed_bank_account_id": (),
    "claim_input_vat": (),
    "input_vat_account_id": (),
    "card_waiting_account_id": (),
    "card_rate_account_id": (),
}

module = module_manifest(
    resource(
        ExpenseClaim,
        asks_rights=rights_where_installed(other_work.FIND_RIGHT),
        lines=(
            resource(
                ExpenseClaimLine,
                sent_by=forms.new_own_line,
                removed_by=forms.remove_line,
                own_files_told=forms.own_receipt,
            ),
        ),
        sent_by=forms.new_own_claim,
        own_secrets=forms.PAY_TO_PARTS,
        sections=(LIMITS, CLAIM_APPROVALS),
        computed=(computed("paid_elsewhere", "Paid elsewhere", claim_sending.told_of),),
    ),
    resource(
        claim_records.ClaimMoney,
        changes=False,
        actions=(claim_sending.SEND_TO, claim_sending.BRING_BACK),
    ),
    resource(
        claim_records.ClaimSent,
        changes=False,
        actions=(claim_sending.PAID_THERE, claim_sending.NOT_PAID_THERE),
    ),
    resource(
        claim_records.ClaimReceived,
        changes=False,
        actions=claim_received.ACTIONS,
    ),
    resource(
        claim_records.ClaimCategoryMatch,
        changes=False,
        actions=claim_received.CATEGORY_ACTIONS,
    ),
    resource(
        CashAdvance,
        sent_by=forms.new_own_advance,
        own_secrets=forms.PAY_TO_PARTS,
        own_record=forms.own_advance,
        sections=(ADVANCE_APPROVALS,),
    ),
    resource(CompanyCard, create=forms.new_card, change=forms.change_card),
    resource(CardLine),
    resource(ExpenseCategory, create=forms.new_category),
    resource(ExpensePolicy, create=forms.new_policy),
    resource(ExpensePolicyRule, create=forms.new_rule),
    code="expenses",
    api_routers=(claim_sending.router, claim_received.router),
    command_grounds=(CLAIM_GROUND,),
    #: Books through the ledger and lists its accounts where it is there.
    # tax: a category may name the tax whose VAT on a receipt is deducted
    works_with=(
        "accounting",
        "assets",
        "banking",
        "integration",
        "projects",
        "staff_workspace",
        "tax",
        "work_orders",
    ),
    links=(
        LinkRef("dotmac_expenses.cards_banking_link:module", ("expenses", "banking")),
    ),
    extension_points=(
        # the card's lines from its bank account; nobody gives: nothing brought in
        # who sees: unsaid; bank lines are offered on the card
        ExtensionPoint(
            FEED_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("account", when="save", refusals=(ExpensesError,)),
                Ask("let_go", when="save", writes=True, refusals=(ExpensesError,)),
                Ask("money_back", when="page", refusals=(ExpensesError,)),
                Ask("spending", when="page", refusals=(ExpensesError,)),
                Ask("bring_in", when="save", writes=True, refusals=(ExpensesError,)),
            ),
        ),
        # who our own staff id names; nobody says: a received claim waits
        ExtensionPoint(
            claim_received.STAFF_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask(
                    "party_of",
                    when="save",
                    shown="asker:expenses.expense_claim_received",
                ),
            ),
        ),
    ),
    version="0.1.0a2",
    core=False,
    short_code="expenses",
    migration_prefix="ex",
    migration_branch="expenses",
    tables=(*TENANT_TABLES, *claim_records.TABLES),
    platform_tables=(),
    # Receipts use stored files, claims are numbered and approved through the
    # modules below (ADR-0024 section 16).
    # claims name people: Party owns them
    dependencies=("files", "approvals", "numbering", "party"),
    commands=tuple(_NAMES),
    audit_actions=tuple(_NAMES),
    permissions=(
        _right("expenses.claims.submit", "Submit and cancel claims and advances."),
        PermissionSpec(
            code="expenses.claims.approve",
            description="Approve or reject expense claims.",
        ),
        _right("expenses.claims.cancel", "Take back an approved claim."),
        PermissionSpec(
            code=claim_sending.SWITCH,
            description="Say which application pays staff claims.",
            default_roles=("admin",),
            opens=("expenses.claim_money.read", "expenses.claim_sent.read"),
        ),
        _right("expenses.claim_money.read", "See who pays staff claims."),
        _right("expenses.claim_sent.read", "See claims another application pays."),
        _right(
            "expenses.claim_category_match.read",
            "See which category another application's category is here.",
        ),
        # declared, or no key could be given them
        _right(
            claim_sending.READ_SCOPE,
            "Read the staff claims another application pays.",
        ),
        _right(claim_sending.FILES_SCOPE, "Take the receipts of those claims."),
        _right(
            "expenses.claim_received.read",
            "See claims another application approved for payment here.",
        ),
        _right(
            claim_received.MATCH_RIGHT,
            "Say which category another application's category is.",
        ),
        _right(
            claim_received.COMPARE_RIGHT,
            "Say whether a claim from another application is paid or refused.",
        ),
        _right(
            claim_received.READ_SCOPE,
            "Read what became of the claims sent here to be paid.",
        ),
        _right("expenses.receipts.check", "Say whether a receipt is in order."),
        _right("expenses.advances.approve", "Approve or reject cash advances."),
        _right("expenses.payments.record", "Pay claims and advances, and undo it."),
        _right("expenses.cards.read", "See company cards."),
        _right("expenses.card_line.read", "See the lines of company cards."),
        _right("expenses.cards.manage", "Keep company cards and settle their lines."),
        _right("expenses.cards.statement", "Take in card statements; books money."),
        _right("expenses.settings.read", "Read expense settings."),
        _right("expenses.settings.manage", "Change expense settings and accounts."),
    ),
    still_open=(
        OpenWork(
            "expense_claims",
            "status = 'submitted'",
            "claims waiting for approval; ended by deciding or cancelling them",
        ),
        OpenWork(
            "claim_liabilities",
            "status IN ('open', 'partially_settled') AND paid_by <> 'company_card'",
            "money owed to staff on approved claims; ended by paying or reversing",
        ),
        OpenWork(
            "expense_cash_advances",
            "status IN ('submitted', 'approved', 'paid_out')",
            "advances asked for or not yet accounted for; ended by using, repaying "
            "or cancelling them",
        ),
        OpenWork(
            "expense_card_holdings",
            "to_day IS NULL",
            "company cards somebody holds; ended by ending the holding",
        ),
        OpenWork(
            "expense_card_lines",
            "status IN ('to_explain', 'disputed')",
            "card spending nobody has explained; ended by claiming or matching it",
        ),
    ),
    money_tables=(
        _open("claim_liabilities", "money"),
        _open("claim_liability_lines", "money"),
        _open("claim_liability_settlements", "money"),
        _open("claim_settlement_reversals", "money"),
        _open("claim_liability_adjustments", "money"),
        _open("claim_liability_reversals", "money"),
        _open("expense_claims", "money"),
        _open("expense_claim_money", "money"),
        _open("expense_claim_sent", "money"),
        _open("expense_claim_to_pay_shares", "log"),
        _open("expense_claim_category_matches", "money"),
        _open("expense_claim_receiving", "log"),
        _open("expense_claims_received", "money"),
        _open("expense_claim_answer_shares", "log"),
        _open("expense_claim_lines", "money"),
        _open("expense_categories", "money"),
        _open("expense_policies", "money"),
        _open("expense_policy_rules", "money"),
        _open("expense_cash_advances", "money"),
        _open("expense_advance_uses", "money"),
        _open("expense_receipts", "log"),
        _open("expense_policy_evaluations", "log"),
        _open("expense_lifecycle_events", "log"),
        _open("historical_claim_receipts", "log"),
        _open("claim_accounting_receipts", "log"),
        _open("expense_payee_accounts", "log"),
        _open("expense_cards", "money"),
        _open("expense_card_holdings", "money"),
        _open("expense_card_lines", "money"),
        _open("expense_card_refunds", "money"),
    ),
    # "Waiting for me" is the approvals screens' own.
    contributions=(
        Contribution(PROCESS_POINT, _CLAIM_ASKED, lets_see=_CLAIM_READ),
        Contribution(PROCESS_POINT, _ADVANCE_ASKED, lets_see=_ADVANCE_READ),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        Contribution("accounting.month_open_items", CARD_MONTH_ITEMS),
        Contribution(
            "accounting.held_accounts", Partner("expenses", held_accounts.held)
        ),
        Contribution("accounting.month_open_items", CARD_LATE_MONTH_ITEMS),
        Contribution("projects.costs", Partner("expenses.claims", ClaimCosts())),
        Contribution(
            "assets.vehicle_costs",
            Partner(
                "expenses.vehicle_claims", ClaimVehicleCosts(), part="expense claims"
            ),
        ),
        Contribution(RECORD_FILES_POINT, RECEIPTS_OF_LINES),
        Contribution(RECORD_FILES_POINT, RECEIPTS_OF_RECEIVED),
        Contribution(
            FILE_USES_POINT,
            FileUse(
                code=RECEIPT_USE,
                label="Expense receipts",
                extensions=(".pdf", ".png", ".jpg", ".jpeg"),
                max_bytes=10 * 1024 * 1024,
                tenant_only=True,
            ),
        ),
    ),
    web_surfaces=(SURFACE,),
    jobs=(
        JobSpec(
            code="expenses.claims_refused",
            handler="dotmac_expenses.claim_sending:job",
            plane="tenant",
            interval_seconds=300,
            description="Take back the approval of a claim finance refused.",
            mode="own_session",
        ),
        JobSpec(
            code="expenses.claims_received",
            handler="dotmac_expenses.claim_received:job",
            plane="tenant",
            interval_seconds=300,
            description="Make, hand in and answer claims another application sent.",
            mode="own_session",
        ),
        JobSpec(
            code="expenses.card_leavers",
            handler="dotmac_expenses.cards_jobs:card_leavers_job",
            plane="tenant",
            interval_seconds=86400,
            description="End a card holding on its holder's last working day.",
        ),
        JobSpec(
            code="expenses.expire_claims",
            handler="dotmac_expenses.claim_expiry:expire_claims_job",
            plane="tenant",
            interval_seconds=86400,
            description="Give a claim that waited too long back to its maker.",
            # one transaction a claim: each locks its approval first
            mode="own_session",
            permissions=("expenses.claims.submit",),
        ),
    ),
    lock_order=(
        "expense_cards",
        "expense_card_holdings",
        "expense_card_lines",
        "expense_card_refunds",
        "expense_cash_advances",
        "expense_claim_money",
        "expense_claim_sent",
        "expense_claim_receiving",
        "expense_claims_received",
        "expense_claim_category_matches",
        "expense_claim_answer_shares",
        "expense_claims",
        "expense_claim_lines",
        "expense_advance_uses",
        "claim_liabilities",
        "expense_policies",
    ),
    setting_domains=("expenses",),
    settings_pages=(
        SettingsPageSpec(
            code="expenses.general",
            title=_PAGE,
            group="expenses",
            fields=(
                *(
                    SettingsField(
                        str(spec.domain),
                        spec.key,
                        "text",
                        section="money",
                        checks=_SETTING_CHECKS.get(spec.key),
                    )
                    for spec in (
                        OWED_ACCOUNT,
                        ADVANCE_ACCOUNT,
                        PROPOSED_BANK,
                        CLAIM_VAT,
                        VAT_ACCOUNT,
                        CARD_WAITING_ACCOUNT,
                        CARD_RATE_ACCOUNT,
                    )
                ),
                SettingsField(
                    "expenses",
                    CARD_EXPLAIN_DAYS.key,
                    "number",
                    section="money",
                    checks=(),
                ),
                SettingsField(
                    "expenses",
                    SAME_AMOUNT_DAYS.key,
                    "number",
                    section="money",
                    checks=(),
                ),
                SettingsField(
                    "expenses",
                    SAME_AMOUNT.key,
                    "choice",
                    section="money",
                    checks=(),
                ),
                SettingsField(
                    "expenses",
                    MONTH_CARD_LINES.key,
                    "choice",
                    section="money",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    "expenses",
                    CARD_HOLDER_DAYS.key,
                    "number",
                    section="money",
                    checks=(),
                ),
                SettingsField(
                    "expenses",
                    CARD_CATEGORIES.key,
                    "text",
                    section="money",
                    checks=(),
                ),
                SettingsField(
                    "expenses",
                    MONTH_CARD_LATE.key,
                    "choice",
                    section="money",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    "expenses",
                    CARD_BANK_FEED.key,
                    "switch",
                    section="money",
                    checks=(),
                ),
                SettingsField(
                    "expenses",
                    MONTH_CLAIMS.key,
                    "choice",
                    section="money",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    "expenses",
                    SECONDARY_APPROVER.key,
                    "switch",
                    section="money",
                    guards=True,
                    checks=(("expenses.claims.approve",),),
                ),
                SettingsField(
                    "expenses",
                    SECONDARY_FROM.key,
                    "number",
                    section="money",
                    guards=True,
                    checks=(("expenses.claims.approve",),),
                ),
                SettingsField(
                    "expenses",
                    CLAIM_EXPIRY_DAYS.key,
                    "number",
                    section="money",
                    checks=(),
                ),
                *(
                    SettingsField(
                        "files",
                        f"{RECEIPT_USE}.{name}",
                        widget,
                        section="files",
                        checks=(),
                    )
                    for name, widget in (
                        ("extensions", "list_of_values"),
                        ("max_bytes", "number"),
                        ("csv_refuse_formulas", "switch"),
                        ("csv_encodings", "list_of_values"),
                        ("purge", "switch"),
                    )
                ),
            ),
            sections=(
                SettingsSection("money", _SECTION),
                SettingsSection("files", _FILES),
            ),
            search=("expense", "claim", "advance"),
            read="expenses.settings.read",
            manage="expenses.settings.manage",
        ),
    ),
    settings_groups=(SettingsGroup("expenses", _GROUP, order=89),),
    words=(_GROUP, _PAGE, _SECTION, _FILES, *PAGE_WORDS, *audit_words(_NAMES)),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        PARTY_PERSON_CATALOG_V1.name,
        # a2: every claim liability command runs in `execute_once`.
        IDEMPOTENCY_LEDGER_V1.name,
        TENANT_SETTINGS_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        APPROVAL_PROCESSES_V1.name,
    ),
)

wire(module)

__all__ = ["module"]

offer_example(
    RuleExample(
        "expenses.claim_approved",
        "Claim approved: make a task to pay it",
        "expense_claim",
        "status",
        "task",
        event_value="approved",
        values=(("title", "Pay the claim"),),
    )
)
