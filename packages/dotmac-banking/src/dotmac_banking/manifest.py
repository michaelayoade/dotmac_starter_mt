"""Tenant-only module declaration for banking."""

from collections.abc import Mapping
from decimal import Decimal
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.exceptions import ConflictError, ForbiddenError
from dotmac_kernel.jobs import JobSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef, MoneyTable, OpenWork
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    APP_RESTORES_V1,
    MODULE_DATABASE_ROLES_V1,
    ROAD_ONLY_V1,
    TENANT_SCOPE_CATALOG_V1,
)
from dotmac_kernel.public_probes import ReadinessCheck
from dotmac_kernel.rates import day_rate
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.record_kind import ActionField
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.records import EntriesSection
from dotmac_kernel.report_declarations import (
    REPORTS_POINT,
    ReportDefinition,
    ReportShape,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.taken_back import switched_off
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import (
    LocalizedText,
    TemplatePackage,
    WebPage,
    WebSurfaceContribution,
)
from dotmac_kernel.wording import audit_words
from sqlalchemy import select

from dotmac_banking import accounts as _account_rules  # noqa: F401
from dotmac_banking import cash_accounts, names
from dotmac_banking import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_banking import record_kinds as _record_kinds  # noqa: F401
from dotmac_banking.account_changes import (
    CHANGE_LEDGER,
    CHANGE_NUMBER,
    change_ledger_action,
    change_number_action,
    compared_action,
)
from dotmac_banking.bank_entries import PARTNER as BANK_ENTRIES
from dotmac_banking.capability_contracts import CONTRACTS as _ASKED_FOR
from dotmac_banking.cash_accounts import listed_at_start
from dotmac_banking.customer_accounts import (
    CHANGED_ACTION,
    NOTICE,
    TEXTS,
    UNTOLD_ACTION,
    offer_action,
    offer_opens_with,
    stop_action,
)
from dotmac_banking.customer_accounts import RIGHT as CUSTOMER_DETAILS
from dotmac_banking.dashboard import BANKING
from dotmac_banking.dashboard import SURFACE as DASHBOARD_SURFACE
from dotmac_banking.day_view import day_section
from dotmac_banking.filelines import (
    BANK_FILE_LINES,
    BANK_PAYMENTS,
    BANK_PAYMENTS_FEED,
)
from dotmac_banking.forms import (
    book_transfer_button,
    change_account,
    change_bank,
    create_account,
    create_bank,
    create_observation,
    create_transfer,
    withdraw_observation_button,
)
from dotmac_banking.invoice_accounts import PARTNER as INVOICE_ACCOUNTS
from dotmac_banking.ledger_accounts import ACCOUNT_REFUSALS, LEDGER_USES
from dotmac_banking.ledger_compare import (
    COMPARED_BALANCES,
    account_section,
    reconciliation_section,
)
from dotmac_banking.matching import match_line, suggestions_section, turn_down_line
from dotmac_banking.models import (
    CONFIRM_BY_HAND,
    TENANT_TABLES,
    AccountConfirmation,
    BankAccount,
    BankFile,
    BankFileLine,
    BankInstitution,
    BankStatement,
    BankStatementLine,
    BankTransfer,
    BookingRule,
    CashAccountObservation,
    MatchDecision,
    Payee,
    Reconciliation,
)
from dotmac_banking.month import LEDGER_ITEMS, MONTH_ITEMS
from dotmac_banking.outside import (
    FILE_MAKER,
    OUTSIDE,
    connection_options,
    tie_account,
    untie_account,
)
from dotmac_banking.paid_into import EXPECTED_MONEY, ledger_account_of
from dotmac_banking.paid_into import PARTNER as PAID_INTO
from dotmac_banking.paying import PAYMENT_SOURCES, PaymentSource
from dotmac_banking.private_lines import (
    NO_LIST,
    PRIVATE_READ,
    confirmation_filter,
    line_filter,
    observation_filter,
    private_totals,
    statement_filter,
)
from dotmac_banking.proofs import PROOF
from dotmac_banking.takes import takes
from dotmac_banking.web import router, template_dir

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(
    [
        "bank_file_days",
        "month_ledger_differs",
        "month_reconciliation",
        "suspicious_match_days",
    ]
)

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "bank_file_days": (("banking.bank_file.make",),),
    "bank_file_needs_name_check": (("banking.bank_file.make",),),
    "month_ledger_differs": (("accounting.period.close",),),
    "month_reconciliation": (("accounting.period.close",),),
    "reconciliation_second_person": (
        ("banking.reconciliation.prepare", "banking.reconciliation.approve"),
    ),
    "suspicious_match_days": (("banking.statement.match",),),
    "exact_matching": (),
    "match_window_days": (),
    "file_charge_percent": (),
    "unplaced_after_days": (),
}

_ACCOUNT_CHANGE = "banking.account.change"
# switching off takes money going out away: nothing may stand in its way
_PAYEE = resource(
    Payee,
    always_off=True,
    taken_back=switched_off("Change or switch off a payee on its own page."),
)
_RULE = resource(BookingRule, always_off=True)
#: Both hold money and have steps: their forms are the module's own (forms.py).
_BANK = resource(BankInstitution, create=create_bank, change=change_bank)
_CHANGE_REASON = ActionField(
    "why", LocalizedText("banking.account.why", "Reason"), required=True
)
_ACCOUNT = resource(
    BankAccount,
    create=create_account,
    change=change_account,
    actions=(
        record_action(
            "tie_feed",
            LocalizedText("banking.account.tie_feed", "Tie to a bank feed"),
            _ACCOUNT_CHANGE,
            tie_account,
            ask=(
                ActionField(
                    "connection",
                    LocalizedText("banking.account.feed_connection", "Connection"),
                    kind="select",
                    options=connection_options,
                    required=True,
                ),
            ),
        ),
        record_action(
            "untie_feed",
            LocalizedText("banking.account.untie_feed", "Untie the bank feed"),
            _ACCOUNT_CHANGE,
            untie_account,
            confirm=LocalizedText(
                "banking.account.untie_confirm",
                "Lines stop arriving for this account. What came in stays. Lines "
                "that still come wait at the connection until it is tied again.",
            ),
        ),
        record_action(
            "change_ledger",
            LocalizedText("banking.account.change_ledger", "Change the ledger account"),
            CHANGE_LEDGER,
            change_ledger_action,
            ask=(
                ActionField(
                    "ledger_account",
                    LocalizedText("banking.account.ledger_account", "Ledger account"),
                    required=True,
                ),
                _CHANGE_REASON,
            ),
        ),
        record_action(
            "change_number",
            LocalizedText("banking.account.change_number", "Change the account number"),
            CHANGE_NUMBER,
            change_number_action,
            ask=(
                ActionField(
                    "new_number",
                    LocalizedText("banking.account.new_number", "Account number"),
                    "password",
                    required=True,
                ),
                _CHANGE_REASON,
            ),
        ),
        record_action(
            "offer_to_customers",
            LocalizedText(
                "banking.account.offer_to_customers",
                "Customers may transfer to this account",
            ),
            CUSTOMER_DETAILS,
            offer_action,
            now=offer_opens_with,
            ask=(
                ActionField(
                    "name_read",
                    LocalizedText(
                        "banking.account.name_read",
                        "Account name customers read",
                    ),
                    required=True,
                ),
                ActionField(
                    "bank_read",
                    LocalizedText(
                        "banking.account.bank_read", "Bank name customers read"
                    ),
                    required=True,
                ),
                ActionField(
                    "code_read",
                    LocalizedText(
                        "banking.account.code_read",
                        "Bank code customers read",
                    ),
                    required=False,
                ),
                _CHANGE_REASON,
            ),
        ),
        record_action(
            "stop_offering",
            LocalizedText(
                "banking.account.stop_offering", "Stop telling customers this account"
            ),
            CUSTOMER_DETAILS,
            stop_action,
            ask=(_CHANGE_REASON,),
        ),
        record_action(
            "compared_with_bank",
            LocalizedText("banking.account.compared", "Compared with the bank"),
            "banking.bank_file.make",
            compared_action,
            ask=(
                ActionField(
                    "day",
                    LocalizedText("banking.account.compared_day", "Up to"),
                    "date",
                    required=True,
                ),
                ActionField(
                    "looked",
                    LocalizedText(
                        "banking.account.compared_looked",
                        "I also looked at what still waits to go out at the bank",
                    ),
                    "checkbox",
                    required=True,
                ),
            ),
            confirm=LocalizedText(
                "banking.account.compared_confirm",
                "You say every payment from this account up to that day, and every "
                "file handed to the bank and not carried out yet, is known here. "
                "Bank files can then be made after a restore.",
            ),
        ),
    ),
    sections=(
        EntriesSection(
            "ledger",
            LocalizedText("banking.account.ledger", "Against the ledger"),
            account_section,
            read="banking.reconciliation.prepare",
        ),
    ),
)


def _match_button(ctx: Any, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    match_line(ctx, UUID(str(record_id)), str(values.get("codes") or ""))


def _turn_down(ctx: Any, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    turn_down_line(ctx, UUID(str(record_id)), str(values.get("codes") or ""))


def _offer_again(ctx: Any, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    # the commands import this module
    from dotmac_banking.commands import offer_suggestions_again

    key = Key("form", ctx.key or f"offer_again:{record_id}")
    offer_suggestions_again(ctx, UUID(str(record_id)), key=key)


def _not_double(ctx: Any, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    # the commands import this module
    from dotmac_banking.commands import confirm_statement_line

    key = Key("form", ctx.key or f"not_double:{record_id}")
    confirm_statement_line(ctx, UUID(str(record_id)), key=key)


def _double_of(ctx: Any, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    # the commands import this module
    from dotmac_banking.commands import same_statement_line

    key = Key("form", ctx.key or f"same:{record_id}")
    same_statement_line(ctx, UUID(str(record_id)), key=key)


def _rules(ctx: Any) -> list[tuple[str, LocalizedText]]:
    rows = ctx.db.execute(
        select(BookingRule.id, BookingRule.name)
        .where(BookingRule.tenant_id == ctx.tenant_id, BookingRule.active.is_(True))
        .order_by(BookingRule.name)
    ).all()
    return [
        (str(one), LocalizedText("banking.line.rule_name", name)) for one, name in rows
    ]


def _book_by_rule(ctx: Any, record_id: UUID | str, values: Mapping[str, Any]) -> None:
    # the commands import this module
    from dotmac_banking.commands import BookLine, book_and_match

    rate = values.get("rate") or None
    value = BookLine(
        UUID(str(record_id)),
        UUID(str(values["rule"])),
        None if rate is None else Decimal(str(rate)),
        str(values.get("else_why") or "").strip(),
        str(values.get("rate_reason") or "").strip(),
    )
    key = Key("form", ctx.key or f"book:{record_id}")
    book_and_match(ctx, value, key=key)


def _book_to_account(
    ctx: Any, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    """Make the entry from the line and match it, without a rule."""
    from dotmac_banking.commands import BookLine, book_and_match

    # who may name an account here is who may write it into a rule
    if not ctx.can("banking.statement.match"):
        raise ForbiddenError("You do not have the right to match lines.")
    rate = values.get("rate") or None
    value = BookLine(
        UUID(str(record_id)),
        None,
        None if rate is None else Decimal(str(rate)),
        str(values.get("else_why") or "").strip(),
        str(values.get("rate_reason") or "").strip(),
        str(values.get("ledger_account") or "").strip(),
    )
    book_and_match(ctx, value, key=Key("form", ctx.key or f"account:{record_id}"))


def _line_opens_with(ctx: Any, record_id: Any) -> dict[str, Any]:
    """The company's rate of the line's day, filled in; empty where the account
    is in the company's currency or there is no rate that may be used."""
    line = ctx.db.get(BankStatementLine, UUID(str(record_id)))
    rate = ""
    if line is not None and line.tenant_id == ctx.tenant_id:
        statement = ctx.db.get(BankStatement, line.statement_id)
        try:
            found = day_rate(
                ctx.db, ctx.tenant_id, statement.currency_code, line.transaction_date
            )
        except ConflictError:
            found = None  # booking says why
        rate = "" if found is None else found.rate
    return {"rule": "", "rate": rate, "else_why": "", "rate_reason": ""}


_LINE = resource(
    BankStatementLine,
    sees_all=NO_LIST,
    sees_all_recorded=PRIVATE_READ,
    own=statement_filter,
    actions=(
        record_action(
            "match",
            LocalizedText("banking.line.match", "Match"),
            "banking.statement.match",
            _match_button,
            ask=(
                ActionField(
                    "codes",
                    LocalizedText(
                        "banking.line.match_codes",
                        "Codes of the suggestions (empty: the one clear answer)",
                    ),
                    required=False,
                ),
            ),
        ),
        record_action(
            "turn_down",
            LocalizedText("banking.line.turn_down", "It is not that"),
            "banking.statement.match",
            _turn_down,
            ask=(
                ActionField(
                    "codes",
                    LocalizedText(
                        "banking.line.turn_down_codes",
                        "Codes to turn down (empty: the one clear answer)",
                    ),
                    required=False,
                ),
            ),
        ),
        record_action(
            "offer_again",
            LocalizedText(
                "banking.line.offer_again", "Offer the turned-down ones again"
            ),
            "banking.statement.match",
            _offer_again,
            confirm=LocalizedText(
                "banking.line.offer_again_confirm",
                "What was turned down for this line is suggested again.",
            ),
        ),
        record_action(
            "book_by_rule",
            LocalizedText("banking.line.book_by_rule", "Book by a rule"),
            "banking.statement.match",
            _book_by_rule,
            now=_line_opens_with,
            ask=(
                ActionField(
                    "rule",
                    LocalizedText("banking.line.rule", "Rule"),
                    kind="select",
                    options=_rules,
                ),
                ActionField(
                    "rate",
                    LocalizedText("banking.line.rate", "Rate (another currency)"),
                    kind="number",
                    required=False,
                ),
                ActionField(
                    "rate_reason",
                    LocalizedText("banking.line.rate_reason", "Why another rate"),
                    required=False,
                ),
                ActionField(
                    "else_why",
                    LocalizedText(
                        "banking.line.else_why", "This line is something else: why"
                    ),
                    required=False,
                ),
            ),
        ),
        record_action(
            "book_to_account",
            LocalizedText("banking.line.book_to_account", "Book to an account"),
            "banking.booking_rule.change",
            _book_to_account,
            ask=(
                ActionField(
                    "ledger_account",
                    LocalizedText("banking.account.ledger_account", "Ledger account"),
                    required=True,
                ),
                ActionField(
                    "rate",
                    LocalizedText("banking.line.rate", "Rate (another currency)"),
                    kind="number",
                    required=False,
                ),
                ActionField(
                    "rate_reason",
                    LocalizedText("banking.line.rate_reason", "Why another rate"),
                    required=False,
                ),
                ActionField(
                    "else_why",
                    LocalizedText(
                        "banking.line.else_why", "This line is something else: why"
                    ),
                    required=False,
                ),
            ),
        ),
        record_action(
            "not_double",
            LocalizedText("banking.line.not_double", "It is not the same"),
            "banking.statement.match",
            _not_double,
            confirm=LocalizedText(
                "banking.line.not_double_confirm", "Both lines are money."
            ),
        ),
        record_action(
            "same",
            LocalizedText("banking.line.same", "It is the same"),
            "banking.statement.match",
            _double_of,
            confirm=LocalizedText(
                "banking.line.same_confirm",
                "The other line counts; this one is counted no more.",
            ),
        ),
    ),
)
_STATEMENT = resource(
    BankStatement,
    asks_rights=rights_where_installed("banking.bank_payment.all_private"),
    lines=(_LINE,),
    sections=(
        EntriesSection(
            "day",
            LocalizedText("banking.statement.day", "The day"),
            day_section,
            read="banking.statement_line.read",
        ),
        EntriesSection(
            "suggestions",
            LocalizedText("banking.statement.suggestions", "What open lines may be"),
            suggestions_section,
            read="banking.statement_line.read",
        ),
    ),
)
_MATCH = resource(MatchDecision)
_TRANSFER = resource(
    BankTransfer,
    create=create_transfer,
    changes=False,
    ask=(
        ActionField(
            "rate_reason",
            LocalizedText("banking.transfer.rate_reason", "Why another rate"),
            required=False,
        ),
    ),
    actions=(
        record_action(
            "book",
            LocalizedText("banking.transfer.book", "Book it"),
            "banking.transfer.change",
            book_transfer_button,
            confirm=LocalizedText(
                "banking.transfer.book_confirm",
                "It is booked in the ledger between the two accounts.",
            ),
        ),
    ),
)
_SEEN = resource(
    CashAccountObservation,
    sees_all=NO_LIST,
    sees_all_recorded=PRIVATE_READ,
    own=observation_filter,
    create=create_observation,
    changes=False,
    actions=(
        record_action(
            "withdraw",
            LocalizedText("banking.observation.withdraw", "Withdraw"),
            "banking.statement.match",
            withdraw_observation_button,
            ask=(ActionField("why", LocalizedText("banking.why", "Why")),),
            confirm=LocalizedText(
                "banking.observation.withdraw_confirm",
                "For money that never came or went, or was noted twice.",
            ),
        ),
    ),
)
_RECONCILIATION = resource(
    Reconciliation,
    sections=(
        EntriesSection(
            "ledger",
            LocalizedText("banking.reconciliation.ledger", "Against the ledger"),
            reconciliation_section,
            read="banking.reconciliation.prepare",
        ),
    ),
)
_FILE = resource(
    BankFile,
    sections=(
        EntriesSection(
            "takes",
            LocalizedText("banking.bank_file.takes", "Taken to the bank"),
            takes,
            read="banking.bank_file.read",
        ),
        EntriesSection(
            "private",
            LocalizedText("banking.bank_file.private", "Private lines"),
            private_totals,
            read="banking.bank_file.read",
        ),
    ),
)
_CONFIRMATION = resource(
    AccountConfirmation,
    sees_all=NO_LIST,
    sees_all_recorded=PRIVATE_READ,
    own=confirmation_filter,
)
_FILE_LINE = resource(
    BankFileLine, sees_all=NO_LIST, sees_all_recorded=PRIVATE_READ, own=line_filter
)

_ACTIONS = {
    name: name
    for model in (
        BankInstitution,
        BankAccount,
        BankStatement,
        MatchDecision,
        Reconciliation,
        BankTransfer,
        BankFileLine,
        AccountConfirmation,
    )
    for name in names_of("banking", model)
}
_WORDS = {**_ACTIONS, **names.COMMANDS}
#: Recorded by account_changes, not by a command.
_CHANGED = {
    "banking.account.ledger_account_changed": "Ledger account changed",
    "banking.account.number_changed": "Account number changed",
    CHANGED_ACTION: "Where customers pay changed",
    names.COMPARED_WITH_BANK: "Account compared with the bank",
    UNTOLD_ACTION: "No administrator could be told where customers pay changed",
    "banking.private_lines.read": "Private lines read",
}
_NO_AMOUNT = "names and codes, no figures of money"
_SETTINGS = "banking.settings.manage"
#: Ready-made: ours against the bank's, account by account.
_RECONCILIATIONS = ReportDefinition(
    "banking.reconciliations",
    "Bank reconciliation",
    ReportShape(
        "banking.reconciliation",
        columns=(
            "account_id",
            "as_of",
            "status",
            "cash_closing_balance",
            "statement_closing_balance",
            "difference",
        ),
    ),
)
_TITLE = LocalizedText("banking.settings", "Banking")
_SECTION = LocalizedText("banking.settings_statements", "Statements and bank files")


def _road(table: str, kind: str = "money") -> MoneyTable:
    return MoneyTable(table, "road", kind=kind)


def _right(code: str, description: str, *opens: str) -> PermissionSpec:
    """Who may change something may also open its page."""
    return PermissionSpec(
        code=code, description=description, default_roles=("admin",), opens=opens
    )


_SEE = ("banking.statement.read", "banking.statement_line.read")


def _feed(application: str) -> list[Any]:
    from dotmac_banking.statement_feed import feed_contract

    return [feed_contract(application)]


module = module_manifest(
    _PAYEE,
    _RULE,
    _BANK,
    _ACCOUNT,
    _STATEMENT,
    _MATCH,
    _TRANSFER,
    _SEEN,
    _RECONCILIATION,
    _FILE,
    _FILE_LINE,
    _CONFIRMATION,
    code="banking",
    version="0.1.0a1",
    core=False,
    short_code="banking",
    keeps_money=True,
    still_open=(
        OpenWork(
            "bank_file_lines",
            "status IN ('waiting', 'unknown')",
            "payments in a file the bank may have; ended by marking each paid "
            "or not paid",
        ),
        OpenWork(
            "bank_statement_lines",
            "is_matched IS NOT TRUE AND check_state <> 'double'",
            "bank lines not matched; ended by matching them",
        ),
        OpenWork(
            "reconciliations",
            "status = 'prepared'",
            "reconciliations waiting; ended by approving or refusing them",
        ),
    ),
    migration_prefix="bk",
    migration_branch="banking",
    tables=TENANT_TABLES,
    links=(LinkRef("dotmac_banking.reports_link:module", ("banking", "reporting")),),
    readiness_checks=(
        ReadinessCheck("banking.ledger_accounts_are_cash", listed_at_start),
    ),
    web_surfaces=(
        WebSurfaceContribution(
            code="files",
            facet="staff_admin",
            routers=(router,),
            pages=(
                WebPage(
                    "private_lines",
                    LocalizedText("banking.page.private_lines", "Private lines"),
                ),
            ),
            supported_ui_contract_versions=frozenset({1}),
            templates=TemplatePackage(namespace="banking", root=template_dir()),
        ),
        DASHBOARD_SURFACE,
    ),
    column_catalogues=(BANKING.catalogue,),
    datasets=(BANK_FILE_LINES,),
    file_kinds=(BANK_PAYMENTS,),
    file_feeds=(BANK_PAYMENTS_FEED,),
    extension_points=(
        ExtensionPoint(
            PAYMENT_SOURCES,
            PaymentSource,
            key="source_kind",
            absent=Absence.STILL_ASKED,
            asks=(
                Ask("waiting", when="save", shown="own_right"),
                Ask("read", when="save", shown="own_right"),
                Ask(
                    "paid",
                    when="save",
                    writes=True,
                    refusals=(ValueError,),
                    shown="own_right",
                ),
                Ask("paid_together", when="save", writes=True, shown="own_right"),
            ),
            names={"right": "right", "private_lines": "right"},
        ),
        # a switched-off keeper still holds its accounts: silence would let them
        # be booked by hand
        ExtensionPoint(
            LEDGER_USES,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("target", when="save"),),
        ),
        ExtensionPoint(
            EXPECTED_MONEY,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("target", when="save"),),
        ),
        ExtensionPoint(
            ACCOUNT_REFUSALS,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("target", when="save"),),
        ),
        # a switched-off giver's money is still compared
        ExtensionPoint(
            COMPARED_BALANCES,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("compared", when="page"),),
        ),
        ExtensionPoint(
            OUTSIDE,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("connected", when="save"),
                Ask("connections", when="page"),
                Ask("tie", when="save", writes=True),
                Ask("check_of", when="save"),
                Ask("ask", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            FILE_MAKER,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("choices", when="page"),
                Ask("take", when="save", writes=True),
                Ask("make", when="save", writes=True),
            ),
        ),
    ),
    money_tables=(
        MoneyTable(
            "bank_institutions",
            "open",
            writers=(
                "create_bank_institution",
                "update_bank_institution",
                "the bank's form",
            ),
            kind="money",
        ),
        MoneyTable(
            "bank_accounts",
            "open",
            writers=(
                "create_bank_account",
                "update_bank_account",
                "the account's form",
                "compared_action",
            ),
            kind="money",
        ),
        MoneyTable("payees", "reference", reason=_NO_AMOUNT, kind="reference"),
        MoneyTable("booking_rules", "reference", reason=_NO_AMOUNT, kind="reference"),
        MoneyTable(
            "match_policies",
            "open",
            writers=("create_match_policy",),
            kind="money",
        ),
        _road("bank_statements"),
        _road("bank_statement_lines"),
        _road("cash_account_observations"),
        _road("bank_transfers"),
        _road("match_decisions"),
        _road("match_allocations"),
        _road("reconciliations"),
        _road("bank_files"),
        _road("bank_file_lines"),
        MoneyTable(
            "account_confirmations", "reference", reason=_NO_AMOUNT, kind="reference"
        ),
        MoneyTable("bank_file_takes", "open", writers=("take_bank_file",), kind="log"),
        MoneyTable(
            "payment_claims",
            "open",
            writers=("claim_by_hand", "release_by_hand", "the bank file's commands"),
            kind="money",
        ),
    ),
    lock_order=names.LOCK_ORDER,
    jobs=(
        JobSpec(
            code="banking.exact_matching",
            handler="dotmac_banking.matching:exact_matching_job",
            plane="tenant",
            interval_seconds=3600,
            description="Match by reference, if switched on.",
            permissions=("banking.statement.match",),
        ),
    ),
    works_with=(
        "accounting",
        # the bank a payment came into is said to billing (D-608)
        "billing",
        "compliance_reporting",
        "integration",
        "money_flows",
        "payroll",
        "reporting",
        "tax",
        "template_studio",
    ),
    contributions=(
        Contribution(
            "integration.capability_contracts", Partner("banking", (_ASKED_FOR, {}))
        ),
        Contribution(
            "integration.capability_contracts", Partner("banking.feed", _feed)
        ),
        Contribution(NOTICE_DECLARATIONS_POINT, NOTICE),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in TEXTS),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        Contribution("accounting.month_open_items", LEDGER_ITEMS),
        Contribution(
            "accounting.held_accounts", Partner("banking", cash_accounts.held)
        ),
        Contribution("compliance_reporting.proofs", PROOF),
        Contribution("billing.payment_accounts", INVOICE_ACCOUNTS),
        Contribution("money_flows.bank_entries", BANK_ENTRIES),
        Contribution(
            "billing.paid_into",
            PAID_INTO,
            lets_see=LetsSee(
                (
                    "banking.bank_account.account_code",
                    "banking.bank_account.account_name",
                    "banking.bank_account.currency_code",
                ),
                "To name the bank money came into. Never a number or balance.",
                kept=True,
            ),
        ),
        Contribution(
            "accounting.destination_accounts", Partner("banking", ledger_account_of)
        ),
        Contribution(REPORTS_POINT, _RECONCILIATIONS),
    ),
    commands=tuple(_WORDS),
    audit_actions=(*_WORDS, *_CHANGED),
    setting_domains=("banking",),
    words=(*audit_words({**_WORDS, **_CHANGED}), _TITLE, _SECTION),
    settings_groups=(SettingsGroup("banking", _TITLE, order=59),),
    settings_pages=(
        SettingsPageSpec(
            code="banking.statements",
            title=_TITLE,
            group="banking",
            fields=tuple(
                SettingsField(
                    "banking",
                    key,
                    widget,
                    section="statements",
                    guards=(key == "bank_file_needs_name_check") or key in _GUARDED,
                    checks=_SETTING_CHECKS.get(key),
                )
                for key, widget in (
                    ("exact_matching", "switch"),
                    ("suspicious_match_days", "number"),
                    ("match_window_days", "number"),
                    ("file_charge_percent", "number"),
                    ("unplaced_after_days", "number"),
                    ("reconciliation_second_person", "switch"),
                    ("bank_file_needs_name_check", "switch"),
                    ("bank_file_days", "number"),
                    ("month_reconciliation", "choice"),
                    ("month_ledger_differs", "choice"),
                )
            ),
            sections=(SettingsSection("statements", _SECTION),),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    permissions=(
        _right(_SETTINGS, "See and change banking's settings."),
        _right("banking.cash_observation.read", "See money seen elsewhere."),
        _right(
            "banking.cash_observation.change",
            "Note money seen elsewhere.",
            "banking.cash_observation.read",
        ),
        _right("banking.account.show_number", "See a full bank account number."),
        _right(
            CUSTOMER_DETAILS,
            "Say which accounts customers may transfer to, and what they read.",
            "banking.account.read",
        ),
        _right(
            "banking.account.change_ledger",
            "Change a bank account's ledger account.",
            "banking.account.read",
        ),
        _right(
            "banking.account.change_number",
            "Change a bank account's number.",
            "banking.account.read",
        ),
        _right("banking.account_confirmation.read", "See accounts confirmed by hand."),
        # nobody holds it until given: it stands in for the bank's own answer
        PermissionSpec(
            code=CONFIRM_BY_HAND,
            description="Confirm a payee's account by hand where no check exists.",
            default_roles=(CONFIRM_BY_HAND,),
            sensitive=True,
        ),
        # nobody holds it until given: opening one again shows its lines
        PermissionSpec(
            code="banking.account.privacy",
            description="Make a bank account private, or open it again.",
            default_roles=("banking.account.privacy",),
            sensitive=True,
        ),
        _right("banking.statement.import", "Import bank statements.", *_SEE),
        _right(
            "banking.statement.match",
            "Match bank lines and undo matches.",
            *_SEE,
            "banking.match.read",
        ),
        _right("banking.reconciliation.prepare", "Prepare reconciliations.", *_SEE),
        _right(
            "banking.match.take_back",
            "Take back a line booked by a rule.",
            *_SEE,
            "banking.match.read",
        ),
        _right("banking.reconciliation.approve", "Approve reconciliations.", *_SEE),
        _right("banking.bank_file.read", "See bank payment files."),
        _right("banking.bank_payment.read", "See the lines of bank files."),
        PermissionSpec(
            code=NO_LIST,
            description="See every private payment line in lists. Given to nobody.",
            held_by_nobody=True,
        ),
        _right(
            "banking.bank_file.make",
            "Make bank payment files.",
            "banking.bank_file.read",
            "banking.bank_payment.read",
            "banking.account_confirmation.read",
        ),
        _right(
            "banking.bank_file.confirm",
            "Say the bank paid a line of a file.",
            "banking.bank_file.read",
            "banking.bank_payment.read",
            "banking.account_confirmation.read",
        ),
        _right(
            "banking.bank_file.release",
            "Say the bank did not pay a line of a file.",
            "banking.bank_file.read",
            "banking.bank_payment.read",
            "banking.account_confirmation.read",
        ),
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        ROAD_ONLY_V1.name,
        # a bank file asks which restores there were
        APP_KEY_GUARD_V1.name,
        APP_RESTORES_V1.name,
    ),
)

__all__ = ["module"]
