"""Tenant-only module declaration for payroll."""

from importlib import import_module
from typing import Any, cast

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Contribution,
    ExtensionPoint,
    Partner,
)
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import JobSpec, TaskSpec
from dotmac_kernel.message_texts import MESSAGE_TEXTS_POINT
from dotmac_kernel.modules import MoneyTable
from dotmac_kernel.notice_road import NOTICE_DECLARATIONS_POINT
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    APP_KEY_GUARD_V1,
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    OUTBOX_RELAY_V1,
    ROAD_ONLY_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
from dotmac_kernel.record_actions import actions_of, gives_file, names_of
from dotmac_kernel.report_declarations import (
    REPORTS_POINT,
    ReportDefinition,
    ReportShape,
    Total,
)
from dotmac_kernel.settings_pages import (
    SettingsField,
    SettingsGroup,
    SettingsPageSpec,
    SettingsSection,
)
from dotmac_kernel.viewer_rights import rights_where_installed
from dotmac_kernel.waiting import WORK_POINT
from dotmac_kernel.web_surfaces import (
    LocalizedText,
)
from dotmac_kernel.wording import audit_words

from dotmac_payroll import (
    actions,
    amounts,
    carried,
    compare,
    held_accounts,
    loan_form,
    month_figures,
    office,
    own_work,
    pay,
    pay_forms,
    payment_actions,
    payment_list,
    run_form,
    setup,
    statutory,
    web,
)
from dotmac_payroll import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_payroll.books import catalogue_data
from dotmac_payroll.draft_job import NOTICE, TEXT
from dotmac_payroll.models import (
    TENANT_TABLES,
    EmployeePayAssignment,
    PayComponent,
    PayrollPayment,
    PayrollRun,
    PayStructure,
    PayStructureRevision,
)
from dotmac_payroll.month import MONTH_DEDUCTIONS, MONTH_ITEMS, MONTH_RUNS
from dotmac_payroll.ports import (
    ACCOUNT_CHECKS,
    DAYS_SOURCES,
    FINAL_LEAVE,
    LEAVE_ENCASHED,
    LEAVERS,
    PAYMENT_GUARDS,
    PAYROLL_BANK,
    PAYSLIP_DOCUMENTS,
    PAYSLIP_ROADS,
    PERSON_NUMBERS,
    AccountChecks,
    DaysSource,
    FinalLeave,
    LeaveEncashed,
    Leavers,
    PaymentGuard,
    PayslipDocuments,
    PayslipRoad,
    PersonNumbers,
)
from dotmac_payroll.records import (
    RECORD_MODELS,
    ROW_MODELS,
    AgreedAmount,
    ComponentSource,
    Loan,
    MonthFigures,
    PayAccount,
    PayPart,
    Payslip,
)
from dotmac_payroll.references import (
    OPEN_POINT,
    PAID_BY_REFERENCE,
    REFERENCE_POINT,
    BookReference,
)
from dotmac_payroll.service import PayrollRuleViolation
from dotmac_payroll.settings import (
    ABSENT_UNPAID,
    DIFFERENCE_MONTHS,
    DIFFERS_PERCENT,
    DOMAIN,
    DRAFT_DAY,
    LEAVE_DAY_CALENDAR,
    LEAVER_LOANS_TO_NET,
    LOAN_LIMIT,
    MAIL_DAYS,
    MINUS_MONTHS,
    NEEDS_PENSION_NUMBER,
    NEEDS_TAX_NUMBER,
    OWN_FIGURES_ELSE,
    OWN_LOAN_MONTHS,
    OWN_LOAN_MOST,
    OWN_LOAN_PERCENT,
    PAY_UNUSED_LEAVE,
    SECOND_ACCOUNT,
    SECOND_PERSON,
    TAKE_BACK,
    TAKE_BACK_INSTALMENTS,
    TELL_PAYSLIP,
    WORKING_DAYS_PAY,
)

_TITLE = LocalizedText("payroll.settings", "Salaries")
_GROUP = LocalizedText("payroll.settings.group", "Pay")
_SECTION = LocalizedText("payroll.settings.run", "Salaries")
_LOANS_SECTION = LocalizedText("payroll.settings.loans", "Loans to staff")


_AUDIT = {
    pay.AUDIT_PROPOSED: "Salary run proposed",
    pay.AUDIT_APPROVED: "Salary run approved",
    pay.AUDIT_CHECKED: "Salary run checked",
    pay.AUDIT_POSTED: "Salary run posted",
    pay.AUDIT_REVERSED: "Payslip reversed",
    pay.AUDIT_PAID: "Salary payment recorded",
    pay.AUDIT_LOAN: "Staff loan changed",
    pay.AUDIT_SETUP: "Pay setup changed",
    pay.AUDIT_ACCOUNT: "Salary account approved",
    pay.AUDIT_OWN_ACCOUNT: "Approved own change",
    pay.AUDIT_OWN_APPROVED: "Salary run approved by themselves",
    pay.AUDIT_OWN_LOAN: "Loan approved by themselves",
    pay.AUDIT_OWN_WRITE_OFF: "Loan written off by themselves",
    pay.AUDIT_OWN_TAKE_BACK: "Loan taken back by themselves",
}


def _nobody(code: str, description: str) -> PermissionSpec:
    """Salary data: held by no role until an administrator gives it."""
    return PermissionSpec(code, description, default_roles=(code,), sensitive=True)


_SETUP_KINDS = (
    ("pay_component", "pay components"),
    ("pay_structure", "pay structures"),
    ("pay_structure_version", "pay structure versions"),
    ("pay_assignment", "who is on which pay structure"),
)

_PERMISSIONS = (
    _nobody(web.READ, "See salary runs and everybody's payslips."),
    _nobody(web.PROPOSE, "Propose and cancel salary runs."),
    _nobody(web.APPROVE, "Approve salary runs."),
    _nobody(web.POST, "Post salary runs."),
    _nobody(web.PAY, "Pay salaries, in the bank file or by hand."),
    _nobody(web.REVERSE, "Reverse a payslip."),
    _nobody("payroll.statutory.pay", "Pay statutory deductions."),
    _nobody(
        "payroll.payment.take_back",
        "Take back a statutory payment, or salaries noted by mistake.",
    ),
    _nobody("payroll.payslip.read", "See payslips in lists and records."),
    _nobody("payroll.month_figures.read", "See each month's days and hours."),
    _nobody("payroll.month_figures.change", "Work out a month's days and hours."),
    _nobody("payroll.month_figures.confirm", "Confirm them for pay."),
    _nobody("payroll.pay_part.read", "See the parts in which pay is paid."),
    _nobody(web.LOAN_READ, "See staff loans."),
    _nobody(web.LOAN_CHANGE, "Make staff loans."),
    _nobody(web.LOAN_APPROVE, "Approve staff loans."),
    _nobody(web.LOAN_PAY, "Record loan payments."),
    _nobody(web.LOAN_WRITE_OFF, "Write off what a staff loan still owes."),
    # whoever held the one right for pay setup holds these: its role is named
    # beside each, so an upgrade needs nobody to give anything again
    *(
        PermissionSpec(
            f"payroll.{kind}.{verb}",
            f"{word} {what}.",
            default_roles=(f"payroll.{kind}.{verb}", f"payroll.setup.{verb}"),
            sensitive=True,
        )
        for verb, word in (("read", "See"), ("change", "Change"))
        for kind, what in _SETUP_KINDS
    ),
    _nobody(statutory.READ, "Make files for tax authorities and funds."),
    _nobody(statutory.NUMBERS, "Put staff tax and pension numbers in those files."),
    _nobody("payroll.pay_agreement.read", "See agreed pay."),
    _nobody("payroll.pay_agreement.change", "Change agreed pay."),
    _nobody("payroll.pay_account.read", "See salary accounts."),
    _nobody("payroll.pay_account.change", "Change salary accounts."),
    _nobody("payroll.pay_account.show", "Show salary account numbers."),
    _nobody("payroll.pay_account.approve", "Approve where a person's salary is paid."),
)

_STEPPED = (PayrollRun, Payslip, Loan, MonthFigures)
#: The commands of `payment_commands`, which imports this module.
_PAYMENT_COMMANDS = {
    "payroll.payment.record": "Payroll payment recorded",
    "payroll.payment.take_back": "Payroll payment taken back",
    "payroll.payment.part_back": "Salary returned",
    # `loan_commands`
    "payroll.loan.repay": "Loan repayment recorded",
    "payroll.loan.told_by_hand": "Told by hand of a take-back of pay",
    "payroll.loan.take_back_told": "Telling by hand taken back",
}

_SERVICE = "the payroll service"
_PAY = "salary pay (pay.py)"
_LOANS = "staff loans (pay.py)"
_PAYMENTS = "payroll's payments (settlement_books.py)"
_MONTH = "the month's figures (month_figures.py)"
#: Who writes each table that holds money, in the one order their rows are
#: locked: payments, the run and what it worked out, what is owed and paid,
#: then loans. "log": added to and not rewritten.
_WRITTEN = (
    ("payroll_payments", "money", (_PAYMENTS,)),
    ("payroll_runs", "money", (_SERVICE,)),
    ("payroll_calculations", "money", (_SERVICE,)),
    ("payroll_calculation_lines", "money", (_SERVICE,)),
    ("payslips", "money", (_PAY,)),
    ("payslip_terms", "money", (_PAY,)),
    ("pay_differences", "money", (_PAY,)),
    ("pay_take_backs", "money", (_PAY,)),
    ("pay_corrections_done", "log", (_PAY,)),
    ("pay_paid_by_hand", "log", (_PAY,)),
    ("pay_paid_by_hand_back", "log", (_PAY,)),
    ("pay_told_by_hand", "log", (_PAY,)),
    ("payroll_liabilities", "money", (_SERVICE,)),
    ("payroll_liability_adjustments", "log", (_SERVICE,)),
    ("pay_parts", "money", (_PAY,)),
    ("payroll_liability_settlements", "money", (_SERVICE, _PAYMENTS)),
    ("payroll_settlement_reversals", "log", (_SERVICE, _PAYMENTS)),
    ("month_figures", "money", (_MONTH,)),
    ("loans", "money", (_LOANS,)),
    ("loan_dues", "money", (_LOANS,)),
    ("loan_repayments", "log", (_LOANS,)),
)
#: Settings that hold an amount: no command writes them yet.
#: Written through payroll's commands only (py_0008 closes them).
_ROAD = (
    "payroll_payments",
    "payroll_liability_settlements",
    "payroll_settlement_reversals",
)

_AMOUNT_SETTINGS = (
    ("pay_structure_rules", "pay setup"),
    ("pay_rates", "pay setup"),
    ("pay_rate_bands", "pay setup"),
    ("pay_reliefs", "pay setup"),
    ("agreed_amounts", "agreed pay"),
)
_NO_AMOUNT = (
    "pay_components",
    "pay_structures",
    "pay_structure_revisions",
    "pay_rule_bases",
    "employee_pay_assignments",
    "component_sources",
    "pay_accounts",
)
_MONEY_TABLES = (
    *(
        MoneyTable(table, "road", kind=kind)
        if table in _ROAD
        else MoneyTable(table, "open", writers=writers, kind=kind)
        for table, kind, writers in _WRITTEN
    ),
    *(
        MoneyTable(table, "open", writers=(writer,), kind="money")
        for table, writer in _AMOUNT_SETTINGS
    ),
    *(
        MoneyTable(
            table,
            "reference",
            reason="Setup without an amount; no command writes it.",
            kind="reference",
        )
        for table in _NO_AMOUNT
    ),
)
_STEP_NAMES = tuple(name for model in _STEPPED for name in names_of("payroll", model))
_REPORTS = (
    payment_list.REPORT,
    # over posted runs; a currency is never added to another
    ReportDefinition(
        "payroll.by_component",
        "Pay by component",
        ReportShape(
            "payroll.deduction_lines",
            group_by=("component_kind", "component_name"),
            totals=(Total("amount"),),
        ),
    ),
    ReportDefinition(
        "payroll.by_department",
        "Pay by department",
        ReportShape(
            "payroll.deduction_lines",
            group_by=("department", "component_kind"),
            totals=(Total("amount"),),
        ),
    ),
    ReportDefinition(
        "payroll.by_month",
        "Pay by month",
        ReportShape(
            "payroll.deduction_lines",
            group_by=("period_start", "component_kind"),
            totals=(Total("amount"),),
        ),
    ),
    ReportDefinition(
        "payroll.by_person",
        "Pay by person",
        ReportShape(
            "payroll.deduction_lines",
            group_by=("person_name", "staff_number", "component_kind"),
            totals=(Total("amount"),),
            apart="person_ref",
            apart_beside=("person_name",),
        ),
    ),
)

_RESOURCES = (
    *(
        resource(  # type: ignore[type-var]
            model,
            actions={ComponentSource: actions.SOURCE_ACTIONS}.get(model, ()),
        )
        for model in RECORD_MODELS
        if model not in (AgreedAmount, PayAccount, MonthFigures)
    ),
    resource(
        cast(Any, MonthFigures),
        changes=False,
        actions=(month_figures.WORK_OUT,),
        computed=(month_figures.NAME, own_work.MONTH, month_figures.SINCE_PAY),
    ),
    resource(
        cast(Any, AgreedAmount),
        create=pay_forms.make_agreement,
        ask=pay_forms.AGREEMENT_ASK,
        computed=(pay_forms.NAME,),
    ),
    resource(
        cast(Any, PayAccount),
        create=pay_forms.make_account,
        ask=pay_forms.ACCOUNT_ASK,
        actions=actions.ACCOUNT_ACTIONS,
        computed=(actions.NAME_STATUS, own_work.ACCOUNT),
        secret_written=actions.check_written,
    ),
    resource(
        cast(Any, PayrollRun),
        asks_rights=rights_where_installed("payroll.run.pay"),
        create=run_form.make,
        ask=run_form.ASK,
        changes=False,
        sections=compare.SECTIONS,
        computed=(own_work.RUN, own_work.CHECKED_BY),
        others_decide={"approve": pay.run_of_mine},
    ),
    resource(
        cast(Any, Payslip),
        actions=actions.SLIP_ACTIONS,
        sections=(amounts.SECTION,),
        computed=(loan_form.PERSON,),
        own_record=amounts.own_payslip,
        own_do=amounts.OWN_DO,
    ),
    resource(
        cast(Any, Loan),
        create=loan_form.make,
        ask=loan_form.ASK,
        changes=False,
        actions=actions.LOAN_ACTIONS,
        computed=(*loan_form.COLUMNS, own_work.LOAN),
        sections=(amounts.TAKE_BACK,),
        sent_by=loan_form.from_own,
        sends_when=loan_form.sends,
        own_record=loan_form.own_loan,
        others_decide={"approve": pay.loan_of_mine},
    ),
    resource(cast(Any, PayPart), actions=actions.PART_ACTIONS),
    resource(
        cast(Any, PayComponent),
        create=setup.add_component,
        ask=setup.COMPONENT_ASK,
        changes=False,
        actions=setup.COMPONENT_ACTIONS,
    ),
    resource(
        cast(Any, PayStructure),
        create=setup.add_structure,
        ask=setup.STRUCTURE_ASK,
        changes=False,
        sections=setup.STRUCTURE_SECTIONS,
    ),
    resource(
        cast(Any, PayStructureRevision),
        create=setup.add_version,
        ask=setup.VERSION_ASK,
        changes=False,
        actions=setup.VERSION_ACTIONS,
        computed=setup.VERSION_COLUMNS,
        sections=setup.VERSION_SECTIONS,
    ),
    resource(
        cast(Any, EmployeePayAssignment),
        create=setup.add_assignment,
        ask=setup.ASSIGNMENT_ASK,
        changes=False,
        actions=setup.ASSIGNMENT_ACTIONS,
        computed=setup.ASSIGNMENT_COLUMNS,
        sections=setup.ASSIGNMENT_SECTIONS,
    ),
    resource(
        cast(Any, PayrollPayment),
        asks_rights=rights_where_installed("payroll.run.pay"),
        create=payment_actions.make,
        ask=payment_actions.ASK,
        changes=False,
        actions=payment_actions.ACTIONS,
        sees_all=web.READ,
        own=payment_actions.statutory_only,
    ),
)


module = module_manifest(
    *_RESOURCES,
    code="payroll",
    holds_staff_money=True,
    version="0.1.0a9",
    core=False,
    # the job that asks about payment references queues what it books
    dependencies=("durable_timers",),
    works_with=(
        "accounting",
        "reporting",
        "payments",
        "staff_workspace",
        "template_studio",
    ),
    contributions=(
        Contribution("accounting.posting_books", Partner("payroll", catalogue_data)),
        *(Contribution("accounting.month_open_items", item) for item in MONTH_ITEMS),
        *(Contribution(REPORTS_POINT, item) for item in _REPORTS),
        Contribution("payments.reference_subjects", PAID_BY_REFERENCE),
        Contribution(
            "accounting.held_accounts", Partner("payroll", held_accounts.held)
        ),
        Contribution(NOTICE_DECLARATIONS_POINT, NOTICE),
        Contribution(NOTICE_DECLARATIONS_POINT, pay.TAKE_BACK_NOTICE),
        *(Contribution(MESSAGE_TEXTS_POINT, text) for text in pay.TAKE_BACK_TEXTS),
        Contribution(MESSAGE_TEXTS_POINT, TEXT),
        Contribution(WORK_POINT, loan_form.NOT_PAYABLE),
        Contribution(WORK_POINT, office.FIGURES),
        Contribution(WORK_POINT, office.TURN_BACK),
        Contribution(WORK_POINT, office.LEFT),
    ),
    short_code="payroll",
    migration_prefix="py",
    migration_branch="payroll",
    commands=(*_STEP_NAMES, *_PAYMENT_COMMANDS),
    # a repeat of these is known by the record they make
    repeat_rules=(
        ("payroll.loan.repay", "loan_repayments", "uq_loan_repayments_tenant_id_id"),
        (
            "payroll.loan.told_by_hand",
            "pay_told_by_hand",
            "uq_pay_told_by_hand_tenant_id_id",
        ),
        (
            "payroll.loan.take_back_told",
            "pay_told_by_hand",
            "uq_pay_told_by_hand_tenant_id_id",
        ),
        (
            "payroll.payment.record",
            "payroll_payments",
            "uq_payroll_payments_tenant_id_id",
        ),
        (
            "payroll.payment.part_back",
            "payroll_settlement_reversals",
            "uq_payroll_settlement_reversals_settlement",
        ),
    ),
    money_tables=_MONEY_TABLES,
    lock_order=tuple(table for table, _, _ in _WRITTEN),
    tables=(*TENANT_TABLES, *(m.__tablename__ for m in ROW_MODELS)),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        TENANT_SETTINGS_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        APP_KEY_GUARD_V1.name,
        ROAD_ONLY_V1.name,
        OUTBOX_RELAY_V1.name,
    ),
    permissions=_PERMISSIONS,
    tasks=(
        TaskSpec(
            code="book_reference",
            handler="dotmac_payroll.references:book_reference",
            args_model=BookReference,
            safe_to_repeat=True,  # a booked one is left as it is
            permissions=("payroll.statutory.pay",),
            description="Book a payment reference the provider says was paid.",
        ),
    ),
    jobs=(
        JobSpec(
            code="payroll.draft_month",
            handler="dotmac_payroll.draft_job:draft_job",
            plane="tenant",
            interval_seconds=3600,
            description="Draft the month's salary run on the day the company set.",
        ),
        JobSpec(
            code="payroll.tell_take_backs",
            handler="dotmac_payroll.draft_job:tell_take_backs_job",
            plane="tenant",
            interval_seconds=86400,
            description=(
                "Tell again, once they can be reached, who owes a take-back of "
                "pay and was not told. Its time is fixed: payroll holds money."
            ),
        ),
        JobSpec(
            code="payroll.ask_references",
            handler="dotmac_payroll.references:ask_references_job",
            plane="tenant",
            interval_seconds=900,
            description=(
                "Ask about waiting payment references and book the paid ones. "
                "Its time is fixed: payroll holds money."
            ),
            permissions=("payroll.statutory.pay",),
        ),
        JobSpec(
            code="payroll.note_again",
            handler="dotmac_payroll.settlement_books:note_again_job",
            plane="tenant",
            interval_seconds=900,
            description=(
                "Tell the bank again of a payment it has no note of. Its time is "
                "fixed: payroll holds money."
            ),
        ),
    ),
    extension_points=(
        ExtensionPoint(
            REFERENCE_POINT,
            Partner,
            asks=(
                Ask("due", when="job", shown="nothing"),
                Ask("work", when="job", writes=True, shown="nothing"),
                Ask("book", when="job", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            OPEN_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("waiting", when="save", shown="asker:payroll.payroll_payment"),),
        ),
        ExtensionPoint(DAYS_SOURCES, DaysSource, asks=(Ask("days", when="save"),)),
        ExtensionPoint(
            PAYMENT_GUARDS,
            PaymentGuard,
            absent=Absence.STILL_ASKED,
            asks=(
                Ask(
                    "standing",
                    when="save",
                    writes="locks",
                    shown="asker:payroll.pay_part",
                ),
                Ask("claim", when="save", writes=True, shown="nothing"),
                Ask("release", when="save", writes=True, shown="nothing"),
            ),
        ),
        ExtensionPoint(
            PERSON_NUMBERS,
            PersonNumbers,
            asks=(
                Ask("numbers", when="page"),
                Ask("missing", when="page"),
                Ask("changed", when="page"),
            ),
            shown_by="payroll.deduction_lines",
        ),
        ExtensionPoint(LEAVERS, Leavers, asks=(Ask("left", when="page"),)),
        ExtensionPoint(
            FINAL_LEAVE,
            FinalLeave,
            asks=(
                Ask("owed", when="save"),
                Ask("paid", when="save", writes=True),
                Ask("returned", when="save", writes=True),
            ),
        ),
        ExtensionPoint(
            LEAVE_ENCASHED,
            LeaveEncashed,
            asks=(
                Ask("owed", when="save", refusals=(PayrollRuleViolation,)),
                Ask(
                    "paid",
                    when="save",
                    writes=True,
                    refusals=(PayrollRuleViolation,),
                ),
                Ask(
                    "returned",
                    when="save",
                    writes=True,
                    refusals=(PayrollRuleViolation,),
                ),
            ),
            shown_by="payroll.payslip",
        ),
        ExtensionPoint(
            PAYSLIP_DOCUMENTS,
            PayslipDocuments,
            asks=(Ask("pdf", when="save", writes=True),),
        ),
        ExtensionPoint(PAYSLIP_ROADS, PayslipRoad, asks=(Ask("goes_to", when="page"),)),
        ExtensionPoint(
            PAYROLL_BANK,
            Partner,
            asks=(
                Ask("options", when="save"),
                Ask("account", when="save"),
                Ask("out", when="save", writes=True),
                Ask("came_in", when="save", writes=True),
                Ask("held", when="save", writes="locks"),
                Ask("back", when="save", writes=True),
                Ask("noted", when="job"),
            ),
        ),
        ExtensionPoint(
            ACCOUNT_CHECKS,
            AccountChecks,
            asks=(
                Ask("ask", when="save", writes=True, shown="nothing"),
                Ask("status", when="page", shown="asker:payroll.pay_account"),
            ),
        ),
    ),
    audit_actions=tuple(dict.fromkeys((*_AUDIT, *_STEP_NAMES, *_PAYMENT_COMMANDS))),
    datasets=(statutory.DEDUCTION_LINES, payment_list.PAYMENT_LIST),
    file_kinds=(statutory.REMITTANCE,),
    file_feeds=(statutory.REMITTANCE_FEED,),
    words=(
        *audit_words(
            {**{name: name for name in _STEP_NAMES}, **_AUDIT, **_PAYMENT_COMMANDS}
        ),
        _TITLE,
        _GROUP,
        _SECTION,
        _LOANS_SECTION,
    ),
    setting_domains=(str(DOMAIN),),
    settings_groups=(SettingsGroup("payroll", _GROUP, order=56),),
    settings_pages=(
        SettingsPageSpec(
            code="payroll.run",
            title=_TITLE,
            group="payroll",
            fields=(
                SettingsField(
                    str(DOMAIN),
                    DRAFT_DAY.key,
                    "number",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    OWN_FIGURES_ELSE.key,
                    "switch",
                    section="run",
                    guards=True,
                    checks=(("payroll.month_figures.confirm",),),
                ),
                SettingsField(
                    str(DOMAIN),
                    ABSENT_UNPAID.key,
                    "switch",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    OWN_LOAN_MOST.key,
                    "number",
                    section="loans",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    OWN_LOAN_MONTHS.key,
                    "number",
                    section="loans",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    OWN_LOAN_PERCENT.key,
                    "number",
                    section="loans",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    SECOND_PERSON.key,
                    "switch",
                    section="run",
                    checks=(("payroll.run.propose", "payroll.run.approve"),),
                ),
                SettingsField(
                    str(DOMAIN),
                    SECOND_ACCOUNT.key,
                    "switch",
                    section="run",
                    checks=(
                        ("payroll.pay_account.change", "payroll.pay_account.approve"),
                    ),
                ),
                SettingsField(
                    str(DOMAIN),
                    WORKING_DAYS_PAY.key,
                    "switch",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    LOAN_LIMIT.key,
                    "number",
                    section="loans",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    DIFFERENCE_MONTHS.key,
                    "number",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    TAKE_BACK.key,
                    "switch",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    MINUS_MONTHS.key,
                    "number",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    TAKE_BACK_INSTALMENTS.key,
                    "number",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    DIFFERS_PERCENT.key,
                    "number",
                    section="run",
                    checks=(("payroll.run.propose",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    NEEDS_TAX_NUMBER.key,
                    "switch",
                    section="run",
                    checks=(("payroll.run.propose",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    NEEDS_PENSION_NUMBER.key,
                    "switch",
                    section="run",
                    checks=(("payroll.run.propose",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    TELL_PAYSLIP.key,
                    "switch",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    MAIL_DAYS.key,
                    "number",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    PAY_UNUSED_LEAVE.key,
                    "switch",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    LEAVE_DAY_CALENDAR.key,
                    "switch",
                    section="run",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    LEAVER_LOANS_TO_NET.key,
                    "switch",
                    section="loans",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    MONTH_RUNS.key,
                    "choice",
                    section="run",
                    checks=(("payroll.run.post",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    MONTH_DEDUCTIONS.key,
                    "choice",
                    section="run",
                    checks=(("accounting.period.close",),),
                ),
            ),
            sections=(
                SettingsSection("run", _SECTION),
                SettingsSection("loans", _LOANS_SECTION),
            ),
            read="payroll.pay_rate.read",
            manage="payroll.pay_rate.change",
        ),
    ),
)

for _model, _steps in (
    (PayrollRun, actions.RUN_STEPS),
    (MonthFigures, month_figures.STEPS),
    (Payslip, actions.SLIP_STEPS),
    (Loan, actions.LOAN_STEPS),
):
    actions_of(_model, module=module, steps=_steps)
carried.wire()
# declared at start, so a fault in them stops it and not a press
import_module("dotmac_payroll.payment_commands")
import_module("dotmac_payroll.loan_commands")
gives_file(cast(Any, Payslip), "pdf", actions.pdf_file)
gives_file(cast(Any, PayrollRun), "payment_list", payment_list.run_file)

__all__ = ["module"]
