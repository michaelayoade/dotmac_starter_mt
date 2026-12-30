"""Tenant-only module declaration for tax."""

from typing import Any, cast

from dotmac_kernel.contributions import (
    Absence,
    Ask,
    Check,
    Contribution,
    ExtensionPoint,
    LetsSee,
    Partner,
)
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.doctype_resource import module_manifest, resource
from dotmac_kernel.jobs import TaskSpec
from dotmac_kernel.modules import LinkRef, MoneyTable
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.prerequisites import (
    IDEMPOTENCY_LEDGER_V1,
    MODULE_DATABASE_ROLES_V1,
    ROAD_ONLY_V1,
    TENANT_AUDIT_LOG_V1,
    TENANT_SCOPE_CATALOG_V1,
    TENANT_SETTINGS_V1,
)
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
from dotmac_kernel.web_surfaces import LocalizedText
from dotmac_kernel.wording import audit_words

from dotmac_tax import changes, forms, held_accounts, return_steps, returns, sent
from dotmac_tax import money_checks as _money_checks  # noqa: F401  registers them
from dotmac_tax import record_kinds as _record_kinds  # noqa: F401
from dotmac_tax.bank import BANK_POINT
from dotmac_tax.books import catalogue_data
from dotmac_tax.evidence import KEPT_EVIDENCE
from dotmac_tax.held import HELD_POINT
from dotmac_tax.models import (
    TENANT_TABLES,
    StatutoryReportBox,
    StatutoryReportDefinition,
    TaxAuthority,
    TaxCategoryCode,
    TaxCode,
    TaxFilingObligation,
    TaxJurisdiction,
    TaxPayment,
    TaxReturn,
    TaxRule,
)
from dotmac_tax.month import MONTH_ITEMS
from dotmac_tax.names import COMMANDS as _COMMANDS
from dotmac_tax.open_work import STILL_OPEN
from dotmac_tax.periods import TAX_JOBS
from dotmac_tax.positions import FiscalPosition, FiscalPositionMap
from dotmac_tax.proofs import PROOF
from dotmac_tax.references import (
    OPEN_POINT,
    PAID_BY_REFERENCE,
    REFERENCE_POINT,
    BookReference,
    references,
)
from dotmac_tax.report_pages import (
    ASSET_YEARS_POINT,
    DATASETS,
    EXPORT,
    READ,
    SURFACE,
    WITHHELD_POINT,
)
from dotmac_tax.sent import own_filed_standing
from dotmac_tax.settings import (
    CHARGED_OVER,
    DOMAIN,
    MONTH_RETURN,
    OWN_VAT_FILED_UNTIL,
    RETURNS_FILED_FROM,
    RETURNS_FILED_HERE,
    SPECS,
    TREATMENT_SPECS,
    TREATMENT_WARNING_DAYS,
)
from dotmac_tax.treatments import (
    TREATMENT_ENDING_POINT,
    TREATMENT_JOBS,
    CustomerTaxTreatment,
    counts,
    holders_of,
    proof_file_told,
)

#: Checks on whoever saves the page: changed with the settings area's own right.
_GUARDED = frozenset(["return_needs_approval", "treatment_proof_required"])

#: The acts a setting checks (`SettingsField.checks`); ``()``: a working choice.
_SETTING_CHECKS: dict[str, tuple[tuple[str, ...], ...]] = {
    "return_needs_approval": (("tax.return.file",),),
    "return_second_person": (("tax.return.change", "tax.return.approve"),),
    "treatment_proof_required": (("tax.customer_treatment.change",),),
    "exempt_price_without_tax": (),
    "treatment_tell_customer": (),
}

_TITLE = LocalizedText("tax.settings", "Tax")


def _right(code: str, description: str, *opens: str) -> PermissionSpec:
    """Administrator only by default: nobody gets more than today."""
    return PermissionSpec(
        code=f"tax.{code}",
        description=description,
        default_roles=("admin",),
        opens=tuple(f"tax.{item}" for item in opens),
    )


_PERMISSIONS = (
    _right("position.read", "See fiscal positions."),
    _right("position.change", "Make and change fiscal positions.", "position.read"),
    _right("payment.read", "See tax payments."),
    _right("payment.change", "Record tax payments.", "payment.read"),
    _right("payment.reverse", "Take back tax payments.", "payment.read"),
    _right("settings.manage", "See and change tax settings."),
    _right("authority.read", "See tax authorities."),
    _right("authority.change", "Make and change authorities.", "authority.read"),
    _right("jurisdiction.read", "See tax jurisdictions."),
    _right(
        "jurisdiction.change", "Make and change jurisdictions.", "jurisdiction.read"
    ),
    _right("category_code.read", "See which taxes a category carries."),
    _right(
        "category_code.change",
        "Say which taxes a category carries.",
        "category_code.read",
    ),
    _right("code.read", "See tax codes."),
    _right("code.change", "Make, change and end taxes.", "code.read"),
    _right("rule.read", "See tax rates."),
    _right("rule.change", "Publish tax rates.", "rule.read"),
    _right("return_layout.read", "See the layouts of tax returns."),
    _right(
        "return_layout.change",
        "Lay out tax returns and their periods.",
        "return_layout.read",
    ),
    _right("filing_period.read", "See filing periods."),
    _right("filing_period.change", "Note what paid a period.", "filing_period.read"),
    _right("return.read", "See tax returns."),
    _right("return.change", "Prepare tax returns.", "return.read"),
    _right("return.approve", "Approve tax returns.", "return.read"),
    _right("return.file", "File tax returns and note the answer.", "return.read"),
    PermissionSpec(
        code=READ, description="See the tax reports.", default_roles=("admin",)
    ),
    PermissionSpec(
        code=EXPORT,
        description="Take the tax reports out in a file.",
        default_roles=("admin",),
        opens=(READ,),
    ),
)


def _ready(name: str, label: str, *columns: str) -> ReportDefinition:
    code = f"tax.{name}"
    return ReportDefinition(code, label, ReportShape(code, columns=columns))


#: Ready-made registers: an organisation may change, hide or put back each.
_REPORTS = (
    _ready(
        "liability",
        "Tax owed by period",
        "return",
        "from",
        "to",
        "due",
        "state",
        "amount",
        "payment",
        "difference",
        "late_days",
    ),
    _ready(
        "filed",
        "Tax register",
        "date",
        "tax",
        "side",
        "document",
        "base",
        "amount",
        "period",
        "filed_as",
        "brought_forward",
        "held",
    ),
)


def _button(code: str, label: str, right: str, run: Any, *ask: ActionField) -> Any:
    return record_action(
        code,
        LocalizedText(f"tax.action_{code}", label),
        right,
        run,
        ask=ask,
        confirm=LocalizedText(f"tax.confirm_{code}", label),
    )


def _record_payment(ctx: Any, record_id: str, values: Any) -> None:
    from dotmac_tax.payments import record_button

    record_button(ctx, record_id, values)


def _reverse_payment(ctx: Any, record_id: str, values: Any) -> None:
    from dotmac_tax.payments import reverse_button

    reverse_button(ctx, record_id, values)


def _service_types(ctx: Any) -> list[tuple[str, str]]:
    keeper = references()
    return [] if keeper is None else keeper.service_types(ctx)


def _accounts(ctx: Any) -> list[tuple[str, LocalizedText]]:
    from dotmac_tax.payments import account_options

    return [
        (one, LocalizedText("tax.bank_account", name))
        for one, name in account_options(ctx)
    ]


def _open(ctx: Any, record_id: Any) -> Any:
    from dotmac_tax.payments import opening_values

    return opening_values(ctx, record_id)


def _money_field(name: str, label: str, required: bool = False) -> ActionField:
    return ActionField(
        name,
        LocalizedText(f"tax.pay.{name}", label),
        kind="number",
        required=required,
    )


#: Forms and buttons go by the functions of ``service``; there is no other road.
def _missing_section(ctx: Any, record_id: str, *, limit: int, offset: int) -> Any:
    from dotmac_tax.setup import missing_section

    return missing_section(ctx, record_id, limit=limit, offset=offset)


def _noted_section(ctx: Any, record_id: str, *, limit: int, offset: int) -> Any:
    # the payments import this module
    from dotmac_tax.payments import noted_section

    return noted_section(ctx, record_id, limit=limit, offset=offset)


_RESOURCES = (
    resource(
        FiscalPosition,
        lines=(resource(FiscalPositionMap),),
        computed=(computed("holders", "Customers holding it", holders_of),),
    ),
    resource(
        CustomerTaxTreatment,
        files_told=proof_file_told,
        computed=(computed("counts", "Applied", counts),),
    ),
    resource(
        cast(Any, TaxAuthority),
        create=forms.create_authority,
        change=forms.change_authority,
    ),
    resource(
        cast(Any, TaxJurisdiction),
        create=forms.create_jurisdiction,
        change=forms.change_jurisdiction,
    ),
    resource(
        cast(Any, TaxCode),
        create=forms.create_code,
        change=forms.change_code,
        actions=(
            _button(
                "switch_off",
                "Switch off",
                "tax.code.change",
                forms.switch_off,
                ActionField(
                    "last_day",
                    LocalizedText("tax.switch_off.last_day", "Last day it applies"),
                    kind="date",
                ),
            ),
            _button(
                "classify",
                "Say what something is for this tax",
                "tax.rule.change",
                changes.classify,
                ActionField(
                    "subject_kind",
                    LocalizedText("tax.classify.kind", "What"),
                    kind="select",
                    options=(
                        ("party", LocalizedText("tax.party", "A party")),
                        ("supply", LocalizedText("tax.supply", "A supply")),
                        ("place", LocalizedText("tax.place", "A place")),
                    ),
                ),
                ActionField("subject", LocalizedText("tax.classify.ref", "Which")),
                ActionField(
                    "category", LocalizedText("tax.classify.category", "Category")
                ),
                ActionField("from", LocalizedText("tax.from", "From"), kind="date"),
                ActionField("basis", LocalizedText("tax.classify.basis", "Why")),
            ),
        ),
    ),
    resource(
        cast(Any, TaxRule),
        create=forms.publish_rule,
        changes=False,
        actions=(
            _button(
                "change_rate",
                "Change from a day",
                "tax.rule.change",
                changes.change_rate,
                ActionField(
                    "value", LocalizedText("tax.rate_value", "New rate or amount")
                ),
                ActionField("from", LocalizedText("tax.from", "From"), kind="date"),
                ActionField("why", LocalizedText("tax.why", "Why")),
            ),
        ),
    ),
    resource(
        cast(Any, TaxReturn),
        kept_files=KEPT_EVIDENCE,
        actions=(
            record_action(
                "record_payment",
                LocalizedText("tax.record_payment", "Record the payment"),
                "tax.payment.change",
                _record_payment,
                ask=(
                    ActionField(
                        "day", LocalizedText("tax.pay.day", "Paid on"), kind="date"
                    ),
                    ActionField(
                        "bank_account",
                        LocalizedText("tax.pay.bank", "From"),
                        kind="select",
                        options=_accounts,
                        required=True,
                    ),
                    _money_field("amount", "Tax"),
                    _money_field("penalty", "Penalty"),
                    _money_field("interest", "Interest"),
                    ActionField(
                        "reference",
                        LocalizedText("tax.pay.reference", "Reference"),
                        required=False,
                    ),
                    ActionField(
                        "how",
                        LocalizedText("tax.pay.how", "How"),
                        kind="select",
                        options=(
                            ("paid", LocalizedText("tax.pay.how_paid", "It is paid")),
                            (
                                "reference",
                                LocalizedText(
                                    "tax.pay.how_reference", "Get a reference to pay"
                                ),
                            ),
                        ),
                    ),
                    ActionField(
                        "service_type",
                        LocalizedText("tax.pay.agency", "Agency, from our list"),
                        kind="select",
                        options=_service_types,
                        required=False,
                    ),
                ),
                now=_open,
                confirm=LocalizedText(
                    "tax.record_payment.confirm",
                    "It is booked in the ledger and shown to the bank matching.",
                ),
            ),
            record_action(
                "correct",
                LocalizedText("tax.correct_return", "File a new version"),
                "tax.return.change",
                returns.correct_return,
                ask=(
                    ActionField(
                        "why",
                        LocalizedText("tax.correct_return.why", "Why it was wrong"),
                    ),
                ),
            ),
        ),
    ),
    resource(
        cast(Any, StatutoryReportDefinition),
        create=returns.create_layout,
        change=returns.change_layout,
        sections=(
            EntriesSection(
                "accounts",
                LocalizedText("tax.layout.accounts", "Accounts still to set"),
                _missing_section,
                read="tax.return_layout.read",
            ),
        ),
        lines=(
            resource(
                cast(Any, StatutoryReportBox),
                create=returns.create_box,
                change=returns.change_box,
            ),
        ),
    ),
    resource(
        cast(Any, TaxFilingObligation),
        actions=(
            record_action(
                "make_return",
                LocalizedText("tax.make_return", "Make the return"),
                "tax.return.change",
                returns.make_return,
                confirm=LocalizedText(
                    "tax.make_return.confirm",
                    "A draft return is made from the register.",
                ),
            ),
        ),
    ),
    resource(
        cast(Any, TaxPayment),
        sections=(
            EntriesSection(
                "bank",
                LocalizedText("tax.payment.bank", "At the bank"),
                _noted_section,
                read="tax.payment.read",
            ),
        ),
        actions=(
            record_action(
                "take_back",
                LocalizedText("tax.reverse_payment", "Take back"),
                "tax.payment.reverse",
                _reverse_payment,
                ask=(ActionField("why", LocalizedText("tax.why", "Why")),),
                confirm=LocalizedText(
                    "tax.reverse_payment.confirm",
                    "The entry is reversed and the tax is open again.",
                ),
            ),
        ),
    ),
    resource(
        cast(Any, TaxCategoryCode), create=forms.create_category_code, changes=False
    ),
)


_POSITION_TABLES = (
    FiscalPosition.__tablename__,
    FiscalPositionMap.__tablename__,
    CustomerTaxTreatment.__tablename__,
)


#: What makes a return and a classification, by name.
_MADE_BY = {
    "statutory_reports": (
        "tax.filing_period.make_return",
        "tax.return.correct",
        "tax.tax_return.amend",
    ),
    "tax_subject_classifications": (
        "tax.code.classify",
        "tax.customer_treatment.create",
        "tax.customer_treatment.change",
    ),
}


def _money_tables() -> tuple[MoneyTable, ...]:
    """Payments go by their commands; the rest is written by the tax service."""
    return tuple(
        MoneyTable(table, "road", kind="money")
        if table == "tax_payments"
        else MoneyTable(
            table,
            "open",
            writers=_MADE_BY.get(table, ("the tax service",)),
            kind="money",
        )
        for table in TENANT_TABLES
    ) + tuple(
        MoneyTable(
            table,
            "reference",
            reason="Which tax or account is taken; no amount.",
            kind="reference",
        )
        for table in _POSITION_TABLES
    )


_LAYOUT_STEPS = names_of("tax", StatutoryReportDefinition)

module = module_manifest(
    *_RESOURCES,
    code="tax",
    links=(LinkRef("dotmac_tax.customer_had_link:module", ("tax", "customers")),),
    keeps_money=True,
    still_open=STILL_OPEN,
    version="0.1.0a7",
    works_with=(
        "accounting",
        "billing",
        "compliance_reporting",
        "customers",
        "payables",
        "payments",
        "reporting",
    ),
    contributions=(
        Contribution("accounting.posting_books", Partner("tax", catalogue_data)),
        Contribution("accounting.month_open_items", MONTH_ITEMS),
        # VAT that travels with daily totals: sent from billing's days, put in
        # the register where the books are
        Contribution(
            "billing.vat_facts",
            Partner("tax", sent._Sent()),
            lets_see=LetsSee(
                ("tax.tax_code.code",),
                "Billing names each tax of an invoice by its word.",
                kept=True,
            ),
        ),
        Contribution("accounting.vat_register", Partner("tax", sent._Register())),
        Contribution("accounting.held_accounts", Partner("tax", held_accounts.held)),
        Contribution("compliance_reporting.proofs", PROOF),
        Contribution("payments.reference_subjects", PAID_BY_REFERENCE),
        *(Contribution(REPORTS_POINT, item) for item in _REPORTS),
    ),
    core=False,
    dependencies=("durable_timers",),
    short_code="tax",
    migration_prefix="tx",
    migration_branch="tax",
    tables=(*TENANT_TABLES, *_POSITION_TABLES),
    lock_order=(
        "statutory_report_definitions",
        "tax_returns",
        "tax_filing_obligations",
        "tax_return_lines",
        "statutory_reports",
        "statutory_report_values",
        "statutory_report_lines",
        "tax_return_events",
        "tax_payments",
        "tax_return_file_replacements",
        *_POSITION_TABLES,
    ),
    money_tables=_money_tables(),
    commands=(*_COMMANDS, *names_of("tax", TaxReturn), *_LAYOUT_STEPS),
    audit_actions=(*_COMMANDS, *names_of("tax", TaxReturn), *_LAYOUT_STEPS),
    words=audit_words(_COMMANDS),
    extension_points=(
        ExtensionPoint(
            BANK_POINT,
            Partner,
            asks=(
                Ask("options", when="save"),
                Ask("account", when="save", shown="nothing"),
                Ask("noted", when="save", shown="asker:tax.payment"),
                Ask("standing", when="save", shown="asker:tax.payment"),
                Ask("held", when="save", writes="locks", shown="asker:tax.payment"),
                Ask("out", when="save", writes=True, shown="nothing"),
                Ask("back", when="save", writes=True, shown="nothing"),
            ),
        ),
        # what may still be open is asked at OPEN_POINT, switched off or not
        ExtensionPoint(
            REFERENCE_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(
                Ask("make", when="save", writes=True),
                Ask("waiting", when="save"),
                Ask("service_types", when="page"),
                Ask("due", when="job"),
                Ask("work", when="job", writes=True),
                Ask("book", when="job", writes=True),
            ),
        ),
        # why a period can't be filed yet; asked also while the giver is off
        ExtensionPoint(
            sent.FILING_BLOCKERS,
            Check,
            absent=Absence.STILL_ASKED,
            asks=(Ask("ask", when="save", shown="asker:tax.return"),),
        ),
        ExtensionPoint(
            HELD_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(Ask("held", when="page"),),
            shown_by="tax.filed",
        ),
        # a warning only: with nobody to tell, nothing is told
        ExtensionPoint(
            TREATMENT_ENDING_POINT,
            Partner,
            absent=Absence.LEFT_OUT,
            asks=(Ask("tell", when="job", writes=True, shown="nothing"),),
        ),
        ExtensionPoint(
            OPEN_POINT,
            Partner,
            absent=Absence.STILL_ASKED,
            asks=(Ask("waiting", when="save", shown="asker:tax.tax_return"),),
        ),
        ExtensionPoint(
            WITHHELD_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("withheld", when="page"),),
            shown_by="tax.withheld_from_us",
        ),
        ExtensionPoint(
            ASSET_YEARS_POINT,
            Partner,
            single=True,
            absent=Absence.LEFT_OUT,
            asks=(Ask("rows", when="page"),),
            shown_by="tax.asset_years",
        ),
    ),
    permissions=_PERMISSIONS,
    datasets=DATASETS,
    jobs=(*TAX_JOBS, *TREATMENT_JOBS),
    tasks=(
        TaskSpec(
            code="book_reference",
            handler="dotmac_tax.references:book_reference",
            args_model=BookReference,
            safe_to_repeat=True,  # a booked one is left as it is
            permissions=("tax.payment.change",),
            description="Book a payment reference the provider says was paid.",
        ),
    ),
    web_surfaces=(SURFACE,),
    requires=(
        TENANT_SCOPE_CATALOG_V1.name,
        MODULE_DATABASE_ROLES_V1.name,
        TENANT_SETTINGS_V1.name,
        TENANT_AUDIT_LOG_V1.name,
        IDEMPOTENCY_LEDGER_V1.name,
        ROAD_ONLY_V1.name,
    ),
    setting_domains=(str(DOMAIN),),
    settings_groups=(SettingsGroup("tax", _TITLE, order=58),),
    settings_pages=(
        SettingsPageSpec(
            code="tax.returns",
            standing=own_filed_standing,
            title=_TITLE,
            group="tax",
            fields=(
                *(
                    SettingsField(
                        str(DOMAIN),
                        spec.key,
                        "switch",
                        section="returns",
                        checks=_SETTING_CHECKS.get(spec.key),
                        guards=spec.key in _GUARDED,
                    )
                    for spec in SPECS
                ),
                SettingsField(
                    str(DOMAIN),
                    MONTH_RETURN.key,
                    "choice",
                    section="returns",
                    checks=(("accounting.period.close",),),
                    guards=True,
                ),
                SettingsField(
                    str(DOMAIN),
                    CHARGED_OVER.key,
                    "text",
                    section="returns",
                    checks=(("payables.supplier_bill.book",),),
                ),
                SettingsField(
                    str(DOMAIN),
                    RETURNS_FILED_HERE.key,
                    "switch",
                    section="returns",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    RETURNS_FILED_FROM.key,
                    "text",
                    section="returns",
                    checks=(),
                ),
                SettingsField(
                    str(DOMAIN),
                    OWN_VAT_FILED_UNTIL.key,
                    "text",
                    section="returns",
                    checks=(),
                ),
                *(
                    SettingsField(
                        str(DOMAIN),
                        spec.key,
                        "switch",
                        section="customers",
                        checks=_SETTING_CHECKS.get(spec.key),
                        guards=spec.key in _GUARDED,
                    )
                    for spec in TREATMENT_SPECS
                ),
                SettingsField(
                    str(DOMAIN),
                    TREATMENT_WARNING_DAYS.key,
                    "text",
                    section="customers",
                    checks=(),
                ),
            ),
            sections=(
                SettingsSection(
                    "returns", LocalizedText("tax.settings_returns", "Returns")
                ),
                SettingsSection(
                    "customers", LocalizedText("tax.settings_customers", "Customers")
                ),
            ),
            read="tax.settings.manage",
            manage="tax.settings.manage",
        ),
    ),
)

return_steps.wire(module)

__all__ = ["module"]
