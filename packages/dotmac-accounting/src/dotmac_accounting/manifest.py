"""Installable declaration for the tenant accounting owner."""

from typing import Any, cast

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import LinkRef, MoneyTable
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.public_probes import ReadinessCheck
from dotmac_kernel.record_actions import names_of
from dotmac_kernel.record_kind import ActionField
from dotmac_kernel.record_kind import action as record_action
from dotmac_kernel.records import EntriesSection
from dotmac_kernel.settings_pages import (
    SettingsExempt,
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_accounting import (
    account_names,
    book_again,
    forms,
    kept,
    month_end,
    month_memory,
    month_signing,
    receipt_booking,
    repeats,
    uses,
)
from dotmac_accounting import (
    money_checks as _money_checks,  # noqa: F401  registers them
)
from dotmac_accounting import record_kinds as _record_kinds  # noqa: F401
from dotmac_accounting.budgets import (
    approve_budget,
    create_budget,
    put_budget_back,
    remove_budget,
)
from dotmac_accounting.bulk_post import POST_MANY
from dotmac_accounting.dashboard import FINANCE
from dotmac_accounting.dashboard import SURFACE as DASHBOARD_SURFACE
from dotmac_accounting.dimensions import create_dimension_form, create_value_form
from dotmac_accounting.exception_page import PAGE_SURFACE
from dotmac_accounting.exceptions import HEALTH_SECTION
from dotmac_accounting.hand_journals import (
    JOURNAL_TAKEN_BACK,
    create_hand_journal,
    create_hand_line,
    whole_journal,
)
from dotmac_accounting.held_accounts import HELD_ACCOUNTS
from dotmac_accounting.ledger import compose_ledger
from dotmac_accounting.ledger_settings import LEDGER_SPECS
from dotmac_accounting.models import (
    TABLES,
    Account,
    AccountCategory,
    AccountingDimension,
    AccountingDimensionValue,
    Budget,
    BudgetApproval,
    BudgetFigure,
    FiscalPeriod,
    FiscalYear,
    JournalEntry,
    JournalLine,
    JournalRepeat,
    OpeningLine,
    OpeningSet,
    OpeningWord,
    RefusedBooking,
    Revaluation,
    RevaluationRate,
    StatementLayout,
    StatementLayoutLine,
    YearClose,
)
from dotmac_accounting.module_accounts import hand_refusal
from dotmac_accounting.move_account import MOVE_ACCOUNT
from dotmac_accounting.nothing_booked import CATALOGUE as NOTHING_CATALOGUE
from dotmac_accounting.nothing_booked import LIST as NOTHING_LIST
from dotmac_accounting.notices import NOTICES, TEXTS
from dotmac_accounting.open_work import STILL_OPEN
from dotmac_accounting.period_state import PERIOD_STATES
from dotmac_accounting.posted_lines import LEDGER_LIST, POSTED_LINES
from dotmac_accounting.posted_lines import SURFACE as LEDGER_SURFACE
from dotmac_accounting.posting_jobs import POSTING_JOBS
from dotmac_accounting.posting_settings import DOMAIN as POSTING_DOMAIN
from dotmac_accounting.posting_settings import (
    HAND_ON_MODULE_ACCOUNTS,
    MONTH_APPROVALS_POINT,
    STATIC_SPECS,
    currencies_agree,
)
from dotmac_accounting.proofs import FIGURES, PROOF
from dotmac_accounting.ready_reports import READY
from dotmac_accounting.report_pages import DATASETS, EXPORT, READ, SURFACE
from dotmac_accounting.return_figures import DATA as RETURN_DATA
from dotmac_accounting.return_figures import MEASURES as RETURN_MEASURES
from dotmac_accounting.roles import DESTINATION_ACCOUNTS
from dotmac_accounting.same_entry import ANOTHER_ENTRY_ASK
from dotmac_accounting.setting_words import FIELD_WORDS
from dotmac_accounting.solved_findings import CATALOGUE as SOLVED_CATALOGUE
from dotmac_accounting.solved_findings import LIST as SOLVED_LIST
from dotmac_accounting.starting_charts import STARTING_CHART


def _right(code: str, description: str, *opens: str) -> PermissionSpec:
    """Administrator only by default: nobody gets more than today."""
    return PermissionSpec(
        code=f"accounting.{code}",
        description=description,
        default_roles=("admin",),
        opens=tuple(f"accounting.{item}" for item in opens),
    )


#: Left empty, the company's rate of the document's day is taken.
_GIVEN_RATE = ActionField(
    "given_rate",
    LocalizedText("accounting.field.given_rate", "Rate (empty: the day's)"),
    "number",
)
_RATE_REASON = ActionField(
    "rate_reason",
    LocalizedText("accounting.field.rate_reason", "Why another rate"),
)
_ACCOUNTS = ("account.read", "account_category.read")
_SETTINGS = "accounting.settings.manage"
_TITLE = LocalizedText("accounting.settings", "Accounting")
_SECTION = LocalizedText("accounting.settings_journals", "Journals")
_MONTHS = ("fiscal_year.read",)
PERIOD_CLOSED = "accounting.period.closed.v1"
#: Who books lines by role gives ``Partner(owner, catalogue_data)`` here.
BOOKS_POINT = "accounting.posting_books"
_JOURNALS = ("journal.read",)
_OPENINGS = ("opening_set.read", "opening_line.read")

_PERMISSIONS = (
    _right("settings.manage", "See and change the ledger's settings."),
    _right("account.read", "See the chart of accounts."),
    _right("account.change", "Make and change accounts.", *_ACCOUNTS),
    _right("fiscal_year.read", "See fiscal years and months."),
    _right("fiscal_year.change", "Make years and months.", *_MONTHS),
    _right("money_finding.read", "See money findings."),
    _right("journal.read", "See journals."),
    _right("journal.change", "Make and send in journals.", *_JOURNALS),
    _right("journal.approve", "Approve journals.", *_JOURNALS),
    _right("journal.post", "Post journals.", *_JOURNALS),
    _right("journal_repeat.read", "See repeating entries."),
    _right(
        "journal_repeat.change",
        "Make and stop repeating entries.",
        "journal_repeat.read",
        *_JOURNALS,
    ),
    _right("journal.reverse", "Reverse a journal made by hand.", *_JOURNALS),
    _right("total.book", "Book another application's daily total.", *_JOURNALS),
    _right("period.open", "Open a month.", *_MONTHS),
    _right("period.close", "Close a month.", *_MONTHS),
    _right("period.reopen", "Reopen or lock a month.", *_MONTHS),
    _right("period.sign", "Sign for a closed month's reports.", *_MONTHS),
    _right("statement_layout.read", "See statement layouts."),
    _right("statement_line.read", "See the lines of statement layouts."),
    _right(
        "statement_layout.change",
        "Lay out statements.",
        "statement_layout.read",
        "statement_line.read",
    ),
    _right("budget.read", "See budgets."),
    _right("budget.change", "Set budgets.", "budget.read"),
    _right("budget.approve", "Approve a year's budget.", "budget.read"),
    _right("dimension.read", "See dimensions."),
    _right("dimension_value.read", "See dimension values."),
    _right(
        "dimension.change",
        "Make dimensions and their values.",
        "dimension.read",
        "dimension_value.read",
    ),
    _right("exception.read", "See what the money checks found."),
    _right("exception.check", "Run the money checks.", "exception.read"),
    _right("opening_set.read", "See opening balances."),
    _right("opening_line.read", "See the lines of opening balances."),
    _right("opening.change", "Enter opening balances.", *_OPENINGS),
    _right("opening.book", "Book or reverse opening balances.", *_OPENINGS),
    _right("year_close.read", "See year closings."),
    _right("year.close", "Close a year, or take a closing back.", "year_close.read"),
    _right("revaluation.read", "See month-end revaluations."),
    _right("revaluation_rate.read", "See closing rates."),
    _right(
        "revaluation.run",
        "Revalue a month, or take it back.",
        "revaluation.read",
        "revaluation_rate.read",
    ),
    PermissionSpec(
        code=READ,
        description="See the ledger's reports.",
        default_roles=("admin",),
    ),
    PermissionSpec(
        code=EXPORT,
        description="Take the ledger's reports out in a file.",
        default_roles=("admin",),
        opens=(READ,),
    ),
)


def _served(model: type, *lines: type) -> Any:
    """Pages of an existing table's definition. No forms: ``service`` writes."""
    return resource(cast(Any, model), lines=tuple(_served(line) for line in lines))


_ACTIONS = tuple(
    name
    for model in (JournalEntry, FiscalPeriod, OpeningSet, YearClose, Revaluation)
    for name in names_of("accounting", model)
)
_WORDS = {
    **{name: name for name in _ACTIONS},
    "accounting.journal.make": "Make a journal",
    "accounting.total.book": "Book another application's daily total",
    "accounting.kept.book": "Book what was kept",
    "accounting.kept.reverse": "Reverse what was taken back before it was booked",
    "accounting.booking.book_again": "Book again what was not booked",
    "accounting.booking.book_again_by_itself": "Booked again by itself",
    "accounting.booking.take_out": "Take a daily total out after a restore",
    "accounting.booking.book_restored": "Book a daily total again after a restore",
}
#: History words that are no command. Each one written must be said here: the
#: history refuses a word no manifest declares, and the save with it.
_HISTORY = {
    "accounting.month_check.stopped": "Stop asking for a month-end check",
    "booking.kept_booked": "Book what was kept",
    "booking.totals_put_right": "Put daily totals right after a restore",
    "booking.total_counts": "Said whether a daily total counts",
    "booking.total_word_ended": "A word whether a daily total counts ended",
    "booking.said_in_opening": "Said a paid document is in the opening balance",
    "booking.opening_word_taken_back": (
        "Took back: a paid document is in the opening balance"
    ),
}
#: Journals and months go by their commands; the ledger writes the same tables
#: inside a document's command, so none is closed to other roads yet.
_WRITTEN_BY = ("the accounting commands", "the ledger", "the accounting service")
_LOCK_ORDER = (
    "money_check_runs",
    "money_exceptions",
    "opening_sets",
    "unsettled_payments",
    "year_closes",
    "revaluations",
    # a press locks the receipts it turns on before the months
    "received_totals",
    "fiscal_periods",
    "journal_entries",
    "journal_lines",
    "journal_line_dimensions",
    "journal_repeats",
    "month_checks_asked",
    "month_left_open",
    "month_signatures",
    "month_file_replacements",
    "posted_ledger_lines",
    "posted_ledger_dimensions",
    "period_events",
    "refused_bookings",
    # only added, by a booking
    "accounting_dimension_values",
    "opening_uses",
)

_ACCOUNT_CHANGE = "accounting.account.change"


def _said(code: str, text: str) -> LocalizedText:
    return LocalizedText(f"accounting.{code}", text)


def _button(
    code: str, label: str, right: str, run: Any, *ask: ActionField, **more: Any
) -> Any:
    return record_action(
        code,
        _said(f"action_{code}", label),
        right,
        run,
        ask=ask,
        confirm=_said(f"confirm_{code}", label),
        **more,
    )


#: Set on the accounting settings page; the account ids are set on the account.
_ON_PAGE = frozenset(
    {
        HAND_ON_MODULE_ACCOUNTS.key,
        "journal_second_person",
        "void_second_person",
        "journal_number_prefix",
        "journal_file_month_open",
        "month_opens_by_itself",
        "month_open_days_before",
        "month_close_needs_approval",
        "month_totals_control",
        "month_vat_control",
        "close_with_open_items",
        "month_tell",
        "closed_period_policy",
        "total_wait_days",
        "month_findings",
        "month_revaluation",
        "month_foreign_balances",
        "month_year_open",
        "over_budget",
        "settle_seconds",
        "resummarize_days",
        "rescan_days",
        "rescan_batch",
    }
)

_RESOURCES = (
    resource(
        cast(Any, Account),
        asks_rights=rights_where_installed(
            "accounting.account_category.change",
            "accounting.journal.change",
            "accounting.journal.post",
        ),
        create=forms.create_account,
        change=forms.change_account,
        actions=(
            _button(
                "use_for",
                "Use for",
                _SETTINGS,
                uses.use_account,
                ActionField(
                    "use",
                    _said("use", "What for"),
                    kind="select",
                    options=uses.use_options,
                ),
                ActionField(
                    "value",
                    _said("use_value", "Which (empty: all others)"),
                    required=False,
                ),
                ActionField("why", _said("why", "Why"), required=False),
            ),
            _button(
                "cash",
                "Counts as cash",
                _ACCOUNT_CHANGE,
                uses.count_as_cash,
                ActionField(
                    "counts",
                    _said("cash_counts", "Counts as cash"),
                    kind="select",
                    options=(
                        ("yes", _said("yes", "Yes")),
                        ("no", _said("no", "No")),
                    ),
                ),
            ),
            _button(
                "retire",
                "Retire",
                _ACCOUNT_CHANGE,
                uses.retire,
                ActionField("why", _said("why", "Why")),
            ),
            _button(
                "activate",
                "Use again",
                _ACCOUNT_CHANGE,
                uses.activate,
                ActionField("why", _said("why", "Why")),
            ),
            MOVE_ACCOUNT,
            STARTING_CHART,
        ),
    ),
    resource(
        cast(Any, AccountCategory),
        create=forms.create_category,
        change=forms.change_category,
    ),
    resource(
        cast(Any, FiscalYear),
        create=forms.create_year,
        changes=False,
        actions=(
            _button(
                "approve_budget",
                "Approve budget",
                "accounting.budget.approve",
                approve_budget,
                ActionField(
                    "counts_from",
                    _said("counts_from", "Counts from"),
                    kind="date",
                    required=False,
                ),
            ),
        ),
        lines=(
            resource(
                cast(Any, FiscalPeriod),
                kept_files=month_signing.KEPT_REPORTS,
                sections=(
                    EntriesSection(
                        "signed",
                        LocalizedText("accounting.period.signed", "Signed"),
                        month_signing.section,
                        read="accounting.fiscal_year.read",
                    ),
                    EntriesSection(
                        "standing",
                        LocalizedText("accounting.period.standing", "Still open"),
                        month_end.section,
                        read="accounting.fiscal_year.read",
                    ),
                ),
                actions=(
                    record_action(
                        "stop_asking",
                        _said("action_stop_asking", "Stop asking for a check"),
                        "accounting.period.close",
                        month_memory.stop_asking,
                        ask=(
                            ActionField(
                                "check",
                                _said("asked_check_field", "Check"),
                                kind="select",
                                options=month_memory.options,
                            ),
                            ActionField("why", _said("why", "Why")),
                        ),
                        confirm=_said(
                            "confirm_stop_asking",
                            "No month will be stopped by this check any more. Each "
                            "closed month still says it was not checked.",
                        ),
                    ),
                    _button(
                        "sign",
                        "Sign for the reports",
                        "accounting.period.sign",
                        month_signing.sign,
                    ),
                    _button(
                        "tax_timing",
                        "Tax on sales due from here",
                        _SETTINGS,
                        uses.tax_due_from,
                        ActionField(
                            "timing",
                            _said("tax_timing", "Due"),
                            kind="select",
                            options=(
                                ("at_issue", _said("at_issue", "When invoiced")),
                                (
                                    "on_settlement",
                                    _said("on_payment", "When paid"),
                                ),
                            ),
                        ),
                        ActionField("why", _said("why", "Why")),
                    ),
                    record_action(
                        "book_kept",
                        _said("action_book_kept", "Book what was kept"),
                        _SETTINGS,
                        kept.book_kept_action,
                        ask=(
                            ActionField(
                                "first_day",
                                _said("first_day", "From (empty: this month)"),
                                "date",
                            ),
                        ),
                        confirm=_said(
                            "confirm_book_kept",
                            "Only what never came into these books and is dated "
                            "before this day is left to the opening balance. A "
                            "taking back of an entry held here is always booked.",
                        ),
                    ),
                    _button(
                        "book_waiting",
                        "Book what waits",
                        "accounting.journal.post",
                        book_again.book_month_again,
                        first=book_again.turn,
                    ),
                    _button(
                        "tax_timing_withdraw",
                        "Take that back",
                        _SETTINGS,
                        uses.withdraw_tax_timing,
                        ActionField("why", _said("why", "Why")),
                    ),
                ),
            ),
        ),
    ),
    resource(
        cast(Any, JournalEntry),
        create=create_hand_journal,
        whole_file=whole_journal,
        file_asks=(ANOTHER_ENTRY_ASK,),
        taken_back=JOURNAL_TAKEN_BACK,
        changes=False,
        ask=(_GIVEN_RATE, _RATE_REASON),
        actions=(
            POST_MANY,
            _button(
                "repeat",
                "Repeat",
                "accounting.journal_repeat.change",
                repeats.repeat,
                ActionField(
                    "every",
                    _said("every", "Every"),
                    kind="select",
                    options=(
                        ("month", _said("month", "Month")),
                        ("quarter", _said("quarter", "Quarter")),
                        ("year", _said("year", "Year")),
                    ),
                ),
                ActionField(
                    "until", _said("until", "Until"), kind="date", required=False
                ),
            ),
        ),
        lines=(
            resource(cast(Any, JournalLine), create=create_hand_line, changes=False),
        ),
    ),
    resource(
        cast(Any, Budget),
        create=create_budget,
        change=forms.change_budget,
        actions=(
            _button("remove", "Remove", "accounting.budget.change", remove_budget),
            _button(
                "put_back", "Put back", "accounting.budget.change", put_budget_back
            ),
        ),
    ),
    _served(BudgetApproval, BudgetFigure),
    resource(
        cast(Any, JournalRepeat),
        sections=(
            EntriesSection(
                "not_made",
                LocalizedText("accounting.repeat.not_made", "Not made or waiting"),
                repeats.missed_section,
                read="accounting.journal_repeat.read",
            ),
        ),
        actions=(
            _button(
                "stop",
                "Stop repeating",
                "accounting.journal_repeat.change",
                repeats.stop,
            ),
            record_action(
                "start_again",
                _said("action_start_again", "Start again"),
                "accounting.journal_repeat.change",
                repeats.resume,
                ask=(
                    ActionField(
                        "missed",
                        _said("missed_days", "Days not made while stopped"),
                        kind="select",
                        options=(
                            ("skip", _said("skip_days", "Leave them out")),
                            ("make", _said("make_days", "Make them as drafts")),
                        ),
                    ),
                ),
                confirm=_said(
                    "confirm_start_again",
                    "The days listed as not made are left out unless you choose "
                    "to make them.",
                ),
            ),
        ),
    ),
    resource(cast(Any, StatementLayout)),
    resource(
        cast(Any, StatementLayoutLine),
        create=forms.create_statement_line,
        change=forms.change_statement_line,
    ),
    resource(
        cast(Any, AccountingDimension),
        create=create_dimension_form,
        changes=False,
    ),
    resource(
        cast(Any, AccountingDimensionValue), create=create_value_form, changes=False
    ),
    resource(
        cast(Any, OpeningSet),
        create=forms.create_opening_set,
        changes=False,
        ask=(_GIVEN_RATE, _RATE_REASON),
    ),
    resource(cast(Any, OpeningLine), create=forms.create_opening_line, changes=False),
    resource(cast(Any, YearClose), create=forms.create_year_close, changes=False),
    resource(cast(Any, Revaluation), create=forms.create_revaluation, changes=False),
    resource(
        cast(Any, RevaluationRate),
        create=forms.create_revaluation_rate,
        ask=(_GIVEN_RATE, _RATE_REASON),
        changes=False,
    ),
    resource(
        cast(Any, RefusedBooking),
        changes=False,
        actions=(
            _button(
                "book_again",
                "Book again",
                "accounting.journal.post",
                book_again.book_again,
                first=book_again.turn,
                works_out=book_again.book_again_shown,
            ),
            _button(
                "take_out",
                "Take out",
                "accounting.journal.post",
                book_again.take_out,
                first=book_again.turn,
                works_out=book_again.take_out_shown,
            ),
            record_action(
                "does_it_count",
                _said("action_does_it_count", "Does it count?"),
                "accounting.journal.post",
                book_again.does_it_count,
                first=book_again.turn,
                ask=(
                    ActionField(
                        "counts",
                        _said("counts", "Does it count?"),
                        kind="select",
                        options=(
                            ("yes", _said("counts_yes", "Yes")),
                            ("no", _said("counts_no", "No")),
                        ),
                    ),
                    ActionField(
                        "which",
                        _said("which_total", "Which total, of more than one"),
                        kind="select",
                        options=book_again.which_total,
                    ),
                    ActionField("why", _said("why", "Why")),
                ),
                confirm=_said(
                    "confirm_does_it_count",
                    "This is said for every summed total of that day and currency "
                    "on the same side; a foreign document's own total is said "
                    "alone. Nothing is posted by it.",
                ),
            ),
            record_action(
                "paid_in_opening",
                _said("action_paid_in_opening", "Invoice is in the opening balance"),
                "accounting.journal.post",
                book_again.paid_in_opening,
                first=book_again.turn,
                ask=(
                    ActionField(
                        "invoice_day",
                        _said("invoice_day", "Invoice date (the latest, if several)"),
                        "date",
                    ),
                    ActionField("why", _said("why", "Why")),
                ),
                confirm=_said(
                    "confirm_paid_in_opening",
                    "The payment is then booked against the opening balance, at "
                    "its rate. Say this only where the invoice is counted in it.",
                ),
            ),
        ),
    ),
    resource(
        cast(Any, OpeningWord),
        changes=False,
        actions=(
            record_action(
                "take_back",
                _said("action_take_back_word", "Take it back"),
                "accounting.journal.post",
                book_again.take_back_opening_word,
                ask=(ActionField("why", _said("why", "Why")),),
                confirm=_said(
                    "confirm_take_back_word",
                    "A booked payment keeps its entry. Its currency difference is "
                    "reversed and made again at the invoice's rate, on the first "
                    "open day.",
                ),
            ),
        ),
    ),
)

module = module_manifest(
    *_RESOURCES,
    code="accounting",
    keeps_money=True,
    still_open=STILL_OPEN,
    outbox_event_types=(PERIOD_CLOSED,),
    works_with=(
        "people",
        "compliance_reporting",
        "reporting",
        "procurement",
        "template_studio",
        "banking",
        "inventory",
    ),
    # a switched-off module is still asked: silence would close the month
    extension_points=(
        # who books by role says its roles; the ledger is bound with them
        ExtensionPoint(
            BOOKS_POINT,
            Partner,
            on_install=compose_ledger,
            installed_too=True,  # kept entries of a switched-off module too
            asks=(),
            shown="nothing",
        ),
        # who approves closing, reopening or locking a month (the link with
        # approvals); the switch can't be on without it
        ExtensionPoint(
            MONTH_APPROVALS_POINT,
            Partner,
            single=True,
            absent=Absence.REFUSED,
            asks=(
                Ask("ask", when="save", writes=True, shown="nothing"),
                Ask("cleared", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            month_end.OPEN_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            # a line names a record only to who holds its kind's `right`, on
            # the open month and on the lines kept at a closing; others get a
            # count
            asks=(Ask("open_in", when="save", shown="own_right"),),
        ),
        # which ledger account a bank named by its code is kept on
        ExtensionPoint(
            DESTINATION_ACCOUNTS,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("target", when="save", shown="asker:accounting.account"),),
        ),
        # and which accounts a module keeps money in: an account moves past them
        ExtensionPoint(
            HELD_ACCOUNTS,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("target", when="save"),),
        ),
    ),
    contributions=(
        Contribution("compliance_reporting.proofs", PROOF),
        Contribution("compliance_reporting.figures_open", FIGURES),
        Contribution("reporting.period_states", PERIOD_STATES),
        # a bank line booked by a person goes round no account a module keeps
        Contribution(
            "banking.ledger_account_refusals", Partner("accounting", hand_refusal)
        ),
        *(Contribution(NOTICE_DECLARATIONS_POINT, item) for item in NOTICES),
        *(Contribution(MESSAGE_TEXTS_POINT, item) for item in TEXTS),
        *READY,
        receipt_booking.CONTRIBUTION,
        account_names.CONTRIBUTION,
        *(Contribution("reporting.measures", item) for item in RETURN_MEASURES),
    ),
    version="0.1.0a5",
    links=(
        LinkRef("dotmac_accounting.approvals_link:module", ("accounting", "approvals")),
    ),
    core=False,
    keeps_books=True,
    short_code="accounting",
    migration_prefix="ac",
    migration_branch="accounting",
    tables=TABLES,
    money_tables=tuple(
        MoneyTable(
            table,
            "open",
            # the hourly job remembers a check while its module is still there
            writers=(*_WRITTEN_BY, "accounting.open_months")
            if table == "month_checks_asked"
            # only the hourly checks make an exception
            else ("accounting.money_checks",)
            if table == "money_exceptions"
            else _WRITTEN_BY,
            kind="money",
        )
        for table in TABLES
    ),
    lock_order=_LOCK_ORDER,
    commands=tuple(_WORDS),
    audit_actions=(*_WORDS, *_HISTORY),
    words=(*audit_words({**_WORDS, **_HISTORY}), _TITLE, _SECTION, *FIELD_WORDS),
    lists=(SOLVED_LIST, NOTHING_LIST, LEDGER_LIST.spec),
    column_catalogues=(
        FINANCE.catalogue,
        SOLVED_CATALOGUE,
        NOTHING_CATALOGUE,
        LEDGER_LIST.catalogue,
    ),
    health_sections=(HEALTH_SECTION,),
    permissions=_PERMISSIONS,
    datasets=(*DATASETS, POSTED_LINES, RETURN_DATA),
    web_surfaces=(SURFACE, PAGE_SURFACE, DASHBOARD_SURFACE, LEDGER_SURFACE),
    setting_domains=(str(POSTING_DOMAIN),),
    jobs=POSTING_JOBS,
    # The books' currency and the company's are one.
    readiness_checks=(ReadinessCheck("accounting.company_currency", currencies_agree),),
    # The posting settings no command governs have no page yet: said so, by name.
    settings_exempt=tuple(
        SettingsExempt(str(spec.domain), spec.key, "page_owed")
        for spec in (*STATIC_SPECS, *LEDGER_SPECS)
        if spec.owned_by is None and spec.key not in _ON_PAGE
    ),
    settings_groups=(SettingsGroup("accounting", _TITLE, order=57),),
    settings_pages=(
        SettingsPageSpec(
            code="accounting.books",
            title=_TITLE,
            group="accounting",
            fields=(
                SettingsField(
                    str(POSTING_DOMAIN),
                    HAND_ON_MODULE_ACCOUNTS.key,
                    "switch",
                    section="journals",
                    checks=(("accounting.journal.change",),),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "journal_second_person",
                    "switch",
                    section="journals",
                    checks=(
                        ("accounting.journal.change", "accounting.journal.approve"),
                    ),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "void_second_person",
                    "switch",
                    section="journals",
                    checks=(("accounting.journal.approve",),),
                    guards=True,
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "journal_number_prefix",
                    "text",
                    section="journals",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "journal_file_month_open",
                    "switch",
                    section="journals",
                    checks=(("accounting.journal.change",),),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_opens_by_itself",
                    "switch",
                    section="months",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_open_days_before",
                    "number",
                    section="months",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_close_needs_approval",
                    "switch",
                    section="months",
                    guards=True,
                    checks=(("accounting.period.close",),),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_totals_control",
                    "choice",
                    section="months",
                    guards=True,
                    checks=(("accounting.period.close",),),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_vat_control",
                    "choice",
                    section="months",
                    guards=True,
                    checks=(("accounting.period.close",),),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "close_with_open_items",
                    "switch",
                    section="months",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_tell",
                    "switch",
                    section="months",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_findings",
                    "choice",
                    section="months",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_revaluation",
                    "choice",
                    section="months",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_foreign_balances",
                    "choice",
                    section="months",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "month_year_open",
                    "choice",
                    section="months",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "closed_period_policy",
                    "choice",
                    section="months",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "total_wait_days",
                    "number",
                    section="booking",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "over_budget",
                    "choice",
                    section="budgets",
                    checks=(("procurement.purchase_request.approve",),),
                    guards=True,
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "settle_seconds",
                    "number",
                    section="booking",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "resummarize_days",
                    "number",
                    section="booking",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "rescan_days",
                    "number",
                    section="booking",
                    checks=(),
                ),
                SettingsField(
                    str(POSTING_DOMAIN),
                    "rescan_batch",
                    "number",
                    section="booking",
                    checks=(),
                ),
            ),
            sections=(
                SettingsSection("journals", _SECTION),
                SettingsSection("months", _said("settings_months", "Months")),
                SettingsSection("budgets", _said("settings_budgets", "Budgets")),
                SettingsSection("booking", _said("settings_booking", "Booking")),
            ),
            read=_SETTINGS,
            manage=_SETTINGS,
        ),
    ),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        TENANT_SETTINGS_V1.name,
    ),
)

__all__ = ["module"]
