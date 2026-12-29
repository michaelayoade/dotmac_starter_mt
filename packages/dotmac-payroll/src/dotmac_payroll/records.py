"""What pay is made of beside the structures: rates by date, each person's
agreed amounts and bank account; and what became of each payslip and loan."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any
from uuid import UUID, uuid4

import sqlalchemy as sa
from dotmac_kernel import table_words
from dotmac_kernel.audit_columns import audited
from dotmac_kernel.audit_record import person_asking
from dotmac_kernel.datasets import Use
from dotmac_kernel.doctype import (
    EVERYONE_WITH_THE_RIGHT,
    Record,
    action,
    choice,
    day,
    existing,
    flag,
    kept,
    lets_go,
    link,
    moment,
    none,
    quantity,
    reference,
    secret,
    shown_to,
    steps,
    text,
    whole,
)
from dotmac_kernel.doctype import kind as declare_kind
from dotmac_kernel.doctype import (
    reference as no_link,
)
from dotmac_kernel.models import Base, Party, Tenant
from dotmac_kernel.namespaces import schema_table_args
from dotmac_kernel.needs import must
from dotmac_kernel.party_held import holds, ignored, says
from dotmac_kernel.signed_in import STAFF
from dotmac_kernel.write_rules import never_deleted
from sqlalchemy.orm import Mapped, mapped_column

from dotmac_payroll.models import (
    SCHEMA,
    EmployeePayAssignment,
    PayComponent,
    PayrollPayment,
    PayrollRun,
    PayStructure,
    PayStructureRevision,
)

_PAGE = Use.LIST | Use.PAGE
_FOUND = _PAGE | Use.SEARCH | Use.FILTER
_WRITTEN = Use.CREATE | Use.CHANGE


class Method(StrEnum):
    PERCENT = "percent"
    BANDS = "bands"


class Source(StrEnum):
    RATE = "rate"
    LOANS = "loans"
    UNUSED_LEAVE = "unused_leave"
    LEAVE_PAID = "leave_paid"
    HOURS = "hours"


def _plain(code: str, name: str, **more: Any) -> Any:
    return declare_kind(
        code,
        name,
        lifecycle=none("by date"),
        sees=EVERYONE_WITH_THE_RIGHT,
        no_export="Salary data",
        no_import="Salary data",
        read=f"payroll.{code}.read",
        change=f"payroll.{code}.change",
        **more,
    )


class PayRate(Record):
    """PAYE, pension and the others: what, from when, on which components."""

    __tablename__ = "pay_rates"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "code", "from_day", name="uq_pay_rates_from"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "pay_rate",
        "Pay rate",
        title="code",
        must=(must("percent", when=(("method", "is", "percent"),)),),
        ends=kept("Salaries are worked out and paid by it."),
    )

    code: Mapped[str] = text("Code", 40, uses=_FOUND | Use.CREATE)
    from_day: Mapped[date] = day("From", uses=_PAGE | Use.CREATE)
    method: Mapped[str] = choice("How", Method, uses=_PAGE | _WRITTEN)
    percent: Mapped[Decimal | None] = quantity("Percent", uses=_PAGE | _WRITTEN)
    #: Component codes, separated by commas. Empty: every earning.
    base_codes: Mapped[str | None] = text("On components", 400, uses=_PAGE | _WRITTEN)
    less_codes: Mapped[str | None] = text("Less components", 400, uses=_PAGE | _WRITTEN)
    #: 12 when the bands are for a year and pay is monthly; 1 when per period.
    periods_a_year: Mapped[int] = whole("Periods in the bands", uses=_PAGE | _WRITTEN)
    #: A rate with reliefs is refused until its reliefs are filled in.
    takes_reliefs: Mapped[bool] = flag("Has reliefs", False, uses=_PAGE | _WRITTEN)
    #: Follows pay of an earlier period that is taken back.
    is_tax: Mapped[bool] = flag("Is tax on pay", False, uses=_PAGE | _WRITTEN)


class Relief(StrEnum):
    FIXED = "fixed"
    PERCENT = "percent"
    HIGHER = "higher"
    LOWER = "lower"


class PayRelief(Record):
    """What is taken off the base before the bands of one rate, from its date.
    Amounts are for the same span as the bands (usually a year)."""

    __tablename__ = "pay_reliefs"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "rate_code", "from_day", "name", name="uq_pay_reliefs_name"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "pay_relief",
        "Relief",
        title="name",
        # higher and lower take the two
        must=(
            must("amount", when=(("method", "is_not", "percent"),)),
            must("percent", when=(("method", "is_not", "fixed"),)),
        ),
        ends=kept("Salaries are worked out and paid by it."),
    )

    rate_code: Mapped[str] = text("Rate", 40, uses=_FOUND | _WRITTEN)
    from_day: Mapped[date] = day("Rate from", uses=_PAGE | _WRITTEN)
    name: Mapped[str] = text("Name", 120, uses=_FOUND | _WRITTEN)
    method: Mapped[str] = choice("How", Relief, uses=_PAGE | _WRITTEN)
    amount: Mapped[Decimal | None] = quantity("Fixed amount", uses=_PAGE | _WRITTEN)
    percent: Mapped[Decimal | None] = quantity("Percent", uses=_PAGE | _WRITTEN)
    #: The named base of the percentage: component codes. Empty: every earning.
    base_codes: Mapped[str | None] = text("Of components", 400, uses=_PAGE | _WRITTEN)


class PayRateBand(Record):
    __tablename__ = "pay_rate_bands"
    __table_args__ = (schema_table_args(SCHEMA),)
    __kind__ = _plain(
        "pay_rate_band",
        "Rate band",
        title="percent",
        ends=kept("Salaries are worked out and paid by it."),
    )

    rate_code: Mapped[str] = text("Rate", 40, uses=_FOUND | _WRITTEN)
    from_day: Mapped[date] = day("Rate from", uses=_PAGE | _WRITTEN)
    #: The band runs from the one below up to here; empty: and above.
    up_to: Mapped[Decimal | None] = quantity("Up to", uses=_PAGE | _WRITTEN)
    percent: Mapped[Decimal] = quantity("Percent", uses=_PAGE | _WRITTEN)


class ComponentSource(Record):
    """Components whose amount is worked out: from a rate, or from loans."""

    __tablename__ = "component_sources"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id", "component_code", name="uq_component_sources_code"
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "component_source",
        "Worked-out component",
        title="component_code",
        ends="ended_on",
    )

    component_code: Mapped[str] = text("Component", 80, uses=_FOUND | _WRITTEN)
    source: Mapped[str] = choice("From", Source, uses=_PAGE | _WRITTEN)
    rate_code: Mapped[str | None] = text("Rate", 40, uses=_PAGE | _WRITTEN)
    ended_on: Mapped[date | None] = day("Ended", uses=_PAGE)


class MonthStatus(StrEnum):
    PROPOSED = "proposed"
    CONFIRMED = "confirmed"
    USED = "used"


class MonthFigures(Record):
    """A person's month of days and hours, before and after payroll says yes."""

    __tablename__ = "month_figures"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "employee_ref",
            "period_start",
            name="uq_month_figures_person",
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = declare_kind(
        "month_figures",
        "Month's days and hours",
        read="payroll.month_figures.read",
        change="payroll.month_figures.change",
        sees=EVERYONE_WITH_THE_RIGHT,
        title="period_start",
        no_export="Salary data",
        no_import="Salary data",
        ends=kept("What somebody's pay was worked out from."),
        lifecycle=steps(
            "status",
            start="proposed",
            running=("proposed", "confirmed"),
            # posting marks them used and a reversal takes that back
            open={"payslip_id": ("*",)},
            actions=(
                action(
                    "confirm",
                    "Confirm",
                    right="payroll.month_figures.confirm",
                    from_states=("proposed",),
                    to="confirmed",
                    bulk=True,
                    decides=True,
                    undone_by="reopen",
                ),
                action(
                    "confirm_none",
                    "Confirm no hours",
                    right="payroll.month_figures.confirm",
                    from_states=("proposed",),
                    to="confirmed",
                    decides=True,
                    undone_by="reopen",
                ),
                action(
                    "reopen",
                    "Reopen",
                    right="payroll.month_figures.confirm",
                    from_states=("confirmed",),
                    to="proposed",
                    undone_by="confirm",
                ),
            ),
        ),
    )

    employee_ref: Mapped[str] = text("Person", 240, uses=_FOUND)
    period_start: Mapped[date] = day("From", uses=_PAGE | Use.FILTER)
    period_end: Mapped[date] = day("Until", uses=_PAGE)
    counted_days: Mapped[int] = whole("Days of the month", uses=_PAGE)
    present_days: Mapped[Decimal] = quantity("Present", uses=_PAGE)
    absent_days: Mapped[Decimal] = quantity("Absent", uses=_PAGE)
    unpaid_days: Mapped[Decimal] = quantity("Unpaid", uses=_PAGE)
    hours: Mapped[Decimal] = quantity("Hours", uses=_PAGE)
    reasons: Mapped[str | None] = text("Why", 1000, uses=Use.PAGE)
    status: Mapped[str] = choice("Status", MonthStatus, uses=_PAGE | Use.FILTER)
    confirmed_by: Mapped[UUID | None] = no_link(
        "Confirmed by", why="who did it, kept as history"
    )
    confirmed_at: Mapped[datetime | None] = moment("Confirmed", uses=Use.PAGE)
    payslip_id: Mapped[UUID | None] = no_link(
        "Payslip", why="the payslip that used them, kept as history"
    )


class AgreedAmount(Record):
    """A person's contract amount for one component, from a date."""

    __tablename__ = "agreed_amounts"
    __table_args__ = (
        sa.UniqueConstraint(
            "tenant_id",
            "employee_ref",
            "component_code",
            "from_day",
            name="uq_agreed_amounts_from",
        ),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "pay_agreement",
        "Agreed pay",
        title="component_code",
        unrecorded=("amount", "contract_reference"),
        ends=kept("Salaries are worked out and paid by it."),
    )

    # chosen from a list when made (pay_forms), never typed
    component_code: Mapped[str] = text("Component", 80, uses=_FOUND)
    employee_ref: Mapped[str] = text("Person", 80, uses=Use.FILTER)
    amount: Mapped[Decimal] = quantity("Amount", uses=_PAGE | _WRITTEN)
    from_day: Mapped[date] = day("From", uses=_PAGE | _WRITTEN)
    contract_reference: Mapped[str | None] = text("Contract", 80, uses=_PAGE | _WRITTEN)


class PayAccount(Record):
    """Where a person's salary goes."""

    __tablename__ = "pay_accounts"
    __table_args__ = (
        sa.UniqueConstraint("tenant_id", "employee_ref", name="uq_pay_accounts_person"),
        schema_table_args(SCHEMA),
    )
    __kind__ = _plain(
        "pay_account",
        "Salary account",
        title="account_name",
        unrecorded=("account_name", "bank_code"),
        shown=(
            shown_to(
                STAFF,
                account="employee_ref",
                fields=("account_name", "bank_code", "number_approved_at"),
                changes=("account_name", "bank_code"),
                secrets=("number_secret_sealed",),
                named="My salary account",
            ),
        ),
        ends=kept("Salaries are worked out and paid by it."),
    )

    employee_ref: Mapped[str] = text("Person", 80, uses=_FOUND)
    account_name: Mapped[str] = text("Name on account", 160, uses=_PAGE | _WRITTEN)
    bank_code: Mapped[str] = text("Bank code", 20, uses=_PAGE | _WRITTEN)
    number_secret_sealed: Mapped[Any] = secret(
        "Account number", changed="number_changed_at", show="payroll.pay_account.show"
    )
    number_changed_at: Mapped[datetime | None] = moment(
        "Account number changed", uses=Use.PAGE
    )
    #: Set by every change of where the money goes; nothing is paid from the
    #: bank file until somebody else approves it.
    number_changed_by: Mapped[UUID | None] = no_link(
        "Changed by", why="who did it, kept as history"
    )
    number_approved_at: Mapped[datetime | None] = moment("Approved", uses=Use.PAGE)
    number_approved_by: Mapped[UUID | None] = no_link(
        "Approved by", why="who did it, kept as history"
    )


@sa.event.listens_for(PayAccount, "before_insert")
@sa.event.listens_for(PayAccount, "before_update")
def _approval_is_asked_again(mapper: Any, connection: Any, target: Any) -> None:
    state: Any = sa.inspect(target)
    where = ("number_secret_sealed", "bank_code", "account_name")
    if any(state.attrs[name].history.has_changes() for name in where):
        session = state.session
        said = None if session is None else person_asking(session)
        target.number_changed_by = None if said is None else UUID(said)
        target.number_approved_at = None
        target.number_approved_by = None


# ── written by the module's own functions ───────────────────────────────────

_MONEY = sa.Numeric(20, 6)
_MOMENT = sa.DateTime(timezone=True)


class _Row(Base):
    __abstract__ = True

    id: Mapped[UUID] = mapped_column(sa.Uuid(), primary_key=True, default=uuid4)
    tenant_id: Mapped[UUID] = mapped_column(
        sa.Uuid(),
        sa.ForeignKey(Tenant.__table__.c.id, ondelete="CASCADE"),
        nullable=False,
    )


def _to(table: str, column: str, target: str) -> sa.ForeignKeyConstraint:
    return sa.ForeignKeyConstraint(
        ["tenant_id", column],
        [f"{SCHEMA}.{target}.tenant_id", f"{SCHEMA}.{target}.id"],
        ondelete="RESTRICT",
        name=f"fk_{table}_{column}",
    )


def _of(table: str, *more: sa.schema.SchemaItem) -> Any:
    return (
        sa.UniqueConstraint("tenant_id", "id", name=f"uq_{table}_tenant_id_id"),
        *more,
        schema_table_args(SCHEMA),
    )


def _paid_after(ctx: Any, record_id: str, values: Any) -> Any:
    """What stands for later months, shown before a payslip is taken back."""
    from dotmac_payroll.later_months import paid_after

    return paid_after(ctx, record_id, values)


class Payslip(_Row):
    """One person's pay for one period. The amounts are the calculation's."""

    __tablename__ = "payslips"
    __table_args__ = _of(
        "payslips",
        sa.UniqueConstraint("tenant_id", "calculation_id", name="uq_payslips_calc"),
        _to("payslips", "calculation_id", "payroll_calculations"),
        _to("payslips", "run_id", "payroll_runs"),
        sa.CheckConstraint("status IN ('made','reversed')", name="ck_payslips_status"),
        _to("payslips", "corrects_id", "payslips"),
        sa.Index("ix_payslips_person", "tenant_id", "employee_ref", "period_start"),
    )

    calculation_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    employee_ref: Mapped[str] = mapped_column(sa.String(240), nullable=False)
    period_start: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    period_end: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    days_note: Mapped[str] = mapped_column(sa.Text(), nullable=False)
    #: Set on a final pay only: the last day, and the leave days it pays.
    final_day: Mapped[date | None] = mapped_column(sa.Date())
    leave_days: Mapped[Decimal | None] = mapped_column(sa.Numeric(20, 6))
    #: Days approved to be paid while employed that this payslip carries.
    encashed_days: Mapped[Decimal | None] = mapped_column(sa.Numeric(20, 6))
    run_id: Mapped[UUID] = link("payroll_run", "Run")
    status: Mapped[str] = mapped_column(
        sa.String(12), nullable=False, default="made", server_default="made"
    )
    #: "yes" once its run is posted: only then does the person see it.
    released: Mapped[str] = mapped_column(
        sa.String(3), nullable=False, default="no", server_default="no"
    )
    #: The reversed payslip this one is the named correction of.
    corrects_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    reason: Mapped[str | None] = mapped_column(sa.Text())
    reversed_at: Mapped[datetime | None] = mapped_column(_MOMENT)
    reversed_by: Mapped[UUID | None] = no_link(
        "Reversed by", why="who did it, kept as history"
    )
    reversal_reason: Mapped[str | None] = mapped_column(sa.Text())


class PayPart(_Row):
    """A part of one payslip's pay, paid once."""

    __tablename__ = "pay_parts"
    __table_args__ = _of(
        "pay_parts",
        _to("pay_parts", "liability_id", "payroll_liabilities"),
        sa.CheckConstraint("amount > 0", name="ck_pay_parts_amount"),
    )

    liability_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    amount: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    #: The settlement that paid it; empty while unpaid.
    settlement_id: Mapped[UUID | None] = no_link(
        "Settlement", why="the payment as written, kept as history"
    )
    made_at: Mapped[datetime] = mapped_column(_MOMENT, nullable=False)


class Loan(_Row):
    __tablename__ = "loans"
    __table_args__ = _of(
        "loans",
        sa.ForeignKeyConstraint(
            ["tenant_id", "borrower_party_id"],
            [f"{Party.__table__.fullname}.tenant_id", f"{Party.__table__.fullname}.id"],
            ondelete="RESTRICT",
            name="fk_loans_borrower",
        ),
        sa.Index("ix_loans_borrower", "tenant_id", "borrower_party_id"),
        sa.CheckConstraint("principal > 0 AND months > 0", name="ck_loans_terms"),
        _to("loans", "over_payslip_id", "payslips"),
        _to("loans", "corrected_payslip_id", "payslips"),
    )

    employee_ref: Mapped[str] = mapped_column(sa.String(240), nullable=False)
    purpose: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    currency_code: Mapped[str] = mapped_column(sa.String(3), nullable=False)
    principal: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    #: "none", "flat" or "reducing", fixed on the loan.
    interest: Mapped[str] = mapped_column(sa.String(12), nullable=False)
    yearly_percent: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    months: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    first_day: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    status: Mapped[str] = mapped_column(sa.String(16), nullable=False)
    made_by: Mapped[UUID] = no_link("Made by", why="who did it, kept as history")
    approved_by: Mapped[UUID | None] = no_link(
        "Approved by", why="who did it, kept as history"
    )
    paid_out_on: Mapped[date | None] = mapped_column(sa.Date())
    paid_out_reference: Mapped[str | None] = mapped_column(sa.String(200))
    #: The part that is not asked for again; who, when and why.
    written_off: Mapped[Decimal] = mapped_column(
        _MONEY, nullable=False, default=Decimal(0), server_default="0"
    )
    written_off_on: Mapped[date | None] = mapped_column(sa.Date())
    written_off_by: Mapped[UUID | None] = no_link(
        "Written off by", why="who did it, kept as history"
    )
    written_off_reason: Mapped[str | None] = mapped_column(sa.String(400))
    #: How often a write-off was taken back: a later one is a new document.
    write_offs_undone: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, default=0, server_default="0"
    )
    #: Set when the loan is a payslip that paid too much, taken back.
    over_payslip_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    #: How much of that payslip's gross was wrong.
    over_gross: Mapped[Decimal | None] = mapped_column(_MONEY)
    #: The payslip whose tax followed it.
    corrected_payslip_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    #: How long it has waited. Empty on a loan made before this was kept.
    created_at: Mapped[datetime | None] = mapped_column(
        _MOMENT, default=lambda: datetime.now(UTC), server_default=sa.func.now()
    )
    #: The borrower's party, where the person is one of ours: what lets them see
    #: the loan as their own.
    borrower_party_id: Mapped[UUID | None] = mapped_column(sa.Uuid())


@sa.event.listens_for(Loan, "before_insert")
def _whose_loan(mapper: Any, connection: Any, target: Any) -> None:
    if target.borrower_party_id is None:
        try:
            target.borrower_party_id = UUID(str(target.employee_ref))
        except ValueError:
            target.borrower_party_id = None


class LoanDue(_Row):
    """What a payslip proposes to take; it counts only once the run is posted."""

    __tablename__ = "loan_dues"
    __table_args__ = _of(
        "loan_dues",
        _to("loan_dues", "loan_id", "loans"),
        _to("loan_dues", "payslip_id", "payslips"),
        sa.UniqueConstraint("tenant_id", "payslip_id", "loan_id", name="uq_loan_dues"),
    )

    loan_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    payslip_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    principal: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    interest: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)


class PayslipTerms(_Row):
    """What one payslip was worked out with (``worked.Terms``): amounts, rates,
    ways of counting and quantities. Written once, with the payslip."""

    __tablename__ = "payslip_terms"
    __table_args__ = _of(
        "payslip_terms",
        _to("payslip_terms", "payslip_id", "payslips"),
        sa.UniqueConstraint("tenant_id", "payslip_id", name="uq_payslip_terms"),
    )

    payslip_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    worked_with: Mapped[dict[str, Any]] = mapped_column(sa.JSON(), nullable=False)


class PayDifference(_Row):
    """What a payslip pays of an earlier month whose days changed after it was
    paid. It counts only while that payslip stands in a posted run."""

    __tablename__ = "pay_differences"
    __table_args__ = _of(
        "pay_differences",
        _to("pay_differences", "payslip_id", "payslips"),
        sa.UniqueConstraint(
            "tenant_id", "payslip_id", "period_start", name="uq_pay_differences"
        ),
    )

    #: The payslip that pays it.
    payslip_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    #: The month the difference is of.
    period_start: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    period_end: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    #: ``[component id, code, name, kind, amount]``.
    lines: Mapped[list[Any]] = mapped_column(sa.JSON(), nullable=False)
    #: The part of the month that was paid, and that is due.
    part_paid: Mapped[Decimal] = mapped_column(sa.Numeric(20, 6), nullable=False)
    part_due: Mapped[Decimal] = mapped_column(sa.Numeric(20, 6), nullable=False)
    #: ``[kind, id, words]`` of the approved changes that name why.
    changes: Mapped[list[Any]] = mapped_column(sa.JSON(), nullable=False)


class PayTakeBack(_Row):
    """Why a loan takes pay back: days of a paid month that turned out not to
    be due. It counts only while its loan is paid out (approved); what was paid
    too much in pension and tax stands here for the office."""

    __tablename__ = "pay_take_backs"
    __table_args__ = _of(
        "pay_take_backs",
        _to("pay_take_backs", "loan_id", "loans"),
        _to("pay_take_backs", "payslip_id", "payslips"),
        sa.UniqueConstraint("tenant_id", "loan_id", name="uq_pay_take_backs"),
    )

    loan_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    #: The payslip that paid too much.
    payslip_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    period_start: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    period_end: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    #: ``[component id, code, name, kind, amount too much]``, every line that
    #: differs, pension and tax among them.
    lines: Mapped[list[Any]] = mapped_column(sa.JSON(), nullable=False)
    part_paid: Mapped[Decimal] = mapped_column(sa.Numeric(20, 6), nullable=False)
    part_due: Mapped[Decimal] = mapped_column(sa.Numeric(20, 6), nullable=False)
    days_counted: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    changes: Mapped[list[Any]] = mapped_column(sa.JSON(), nullable=False)
    #: Hours paid too much, of pay by the hour: the message says them.
    hours: Mapped[Decimal] = mapped_column(
        sa.Numeric(20, 6), nullable=False, default=Decimal(0), server_default="0"
    )


class PayToldByHand(_Row):
    """A person's word that the borrower of a take-back was told, where the
    system could not reach them; or that the word is taken back. Added to,
    never changed: the latest row is what stands."""

    __tablename__ = "pay_told_by_hand"
    __table_args__ = _of(
        "pay_told_by_hand",
        _to("pay_told_by_hand", "loan_id", "loans"),
        sa.UniqueConstraint(
            "tenant_id", "loan_id", "number", name="uq_pay_told_by_hand"
        ),
    )

    loan_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    number: Mapped[int] = mapped_column(sa.Integer(), nullable=False)
    #: ``told`` or ``back``.
    kind: Mapped[str] = mapped_column(sa.String(8), nullable=False)
    #: The day they were told; none on a row that takes it back.
    day: Mapped[date | None] = mapped_column(sa.Date())
    #: How they were told, or why the word is taken back.
    words: Mapped[str] = mapped_column(sa.String(400), nullable=False)
    said_by: Mapped[UUID] = no_link("Said by", why="who did it, kept as history")
    said_at: Mapped[datetime] = mapped_column(_MOMENT, nullable=False)


class PayCorrectionDone(_Row):
    """The office's word that pension and tax of one take-back were set right."""

    __tablename__ = "pay_corrections_done"
    __table_args__ = _of(
        "pay_corrections_done",
        _to("pay_corrections_done", "loan_id", "loans"),
        sa.UniqueConstraint(
            "tenant_id", "loan_id", "turned_back", name="uq_pay_corrections_done"
        ),
    )

    loan_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    #: The take-back was withdrawn after all, and the correction with it.
    turned_back: Mapped[bool] = mapped_column(
        sa.Boolean(), nullable=False, default=False, server_default=sa.false()
    )
    words: Mapped[str] = mapped_column(sa.String(400), nullable=False)
    done_by: Mapped[UUID] = no_link("Done by", why="who did it, kept as history")
    done_at: Mapped[datetime] = mapped_column(_MOMENT, nullable=False)


class PayPaidByHand(_Row):
    """What was due of a month, that no run pays, noted as paid outside
    payroll. The month is followed no further."""

    __tablename__ = "pay_paid_by_hand"
    __table_args__ = _of(
        "pay_paid_by_hand",
        sa.UniqueConstraint(
            "tenant_id",
            "employee_ref",
            "period_start",
            "number",
            name="uq_pay_paid_by_hand",
        ),
    )

    employee_ref: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    period_start: Mapped[date] = mapped_column(sa.Date(), nullable=False)
    #: From 1: a note taken back leaves room for the next.
    number: Mapped[int] = mapped_column(
        sa.Integer(), nullable=False, default=1, server_default="1"
    )
    #: What was due when it was noted.
    amount: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    currency_code: Mapped[str] = mapped_column(sa.String(3), nullable=False)
    reference: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    noted_by: Mapped[UUID] = no_link("Noted by", why="who did it, kept as history")
    noted_at: Mapped[datetime] = mapped_column(_MOMENT, nullable=False)


class PayPaidByHandBack(_Row):
    """A note of a payment by hand taken back: it was a mistake, or the money
    did not arrive. The note stays; the month is followed again."""

    __tablename__ = "pay_paid_by_hand_back"
    __table_args__ = _of(
        "pay_paid_by_hand_back",
        sa.UniqueConstraint("tenant_id", "note_id", name="uq_pay_paid_by_hand_back"),
    )

    note_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    reason: Mapped[str] = mapped_column(sa.String(400), nullable=False)
    taken_by: Mapped[UUID] = no_link("Taken back by", why="who did it, kept as history")
    taken_at: Mapped[datetime] = mapped_column(_MOMENT, nullable=False)


class LoanRepayment(_Row):
    """Money really withheld or paid. A mistake gets an opposite row."""

    __tablename__ = "loan_repayments"
    __table_args__ = _of(
        "loan_repayments",
        _to("loan_repayments", "loan_id", "loans"),
        _to("loan_repayments", "payslip_id", "payslips"),
        _to("loan_repayments", "reverses_id", "loan_repayments"),
        sa.UniqueConstraint(
            "tenant_id", "reverses_id", name="uq_loan_repayments_reverses"
        ),
    )

    loan_id: Mapped[UUID] = mapped_column(sa.Uuid(), nullable=False)
    payslip_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    reverses_id: Mapped[UUID | None] = mapped_column(sa.Uuid())
    principal: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    interest: Mapped[Decimal] = mapped_column(_MONEY, nullable=False)
    reference: Mapped[str] = mapped_column(sa.String(200), nullable=False)
    recorded_by: Mapped[UUID] = no_link(
        "Recorded by", why="who did it, kept as history"
    )
    recorded_at: Mapped[datetime] = mapped_column(_MOMENT, nullable=False)


#: Pay is private: the history says that these changed, never what they held.
_UNRECORDED: dict[str, tuple[str, ...]] = {
    "payslips": ("days_note", "reason", "reversal_reason"),
    "pay_parts": ("amount",),
    "loans": (
        "purpose",
        "principal",
        "yearly_percent",
        "written_off",
        "written_off_reason",
        "over_gross",
    ),
    "loan_dues": ("principal", "interest"),
    "payslip_terms": ("worked_with",),
    "pay_differences": ("lines",),
    "pay_take_backs": ("lines",),
    "pay_corrections_done": ("words",),
    "pay_paid_by_hand": ("amount", "reference"),
    "pay_paid_by_hand_back": ("reason",),
    "pay_told_by_hand": ("words",),
    "loan_repayments": ("principal", "interest", "reference"),
}
ROW_MODELS = (
    Payslip,
    PayPart,
    Loan,
    LoanDue,
    LoanRepayment,
    PayslipTerms,
    PayDifference,
    PayTakeBack,
    PayCorrectionDone,
    PayPaidByHand,
    PayPaidByHandBack,
    PayToldByHand,
)
for _model in ROW_MODELS:
    audited(private=_UNRECORDED.get(_model.__tablename__, ()))(_model)

# ── what a run, a payslip and a loan are ────────────────────────────────────
#
# Said on the tables that are there, so lists, record pages and their actions
# come from here. A status changes by these actions only, on every road.


class RunStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    FINALIZED = "finalized"
    CANCELLED = "cancelled"


class SlipStatus(StrEnum):
    MADE = "made"
    REVERSED = "reversed"


class LoanStatus(StrEnum):
    DRAFT = "draft"
    APPROVED = "approved"
    PAID_OUT = "paid_out"
    DROPPED = "dropped"


#: Forms never write these records, so no field needs locking after a step.
_OPEN = {"*": ("*",)}


def _existing_kind(
    code: str,
    name: str,
    read: str,
    change: str,
    lifecycle: Any,
    title: str,
    shown: tuple[Any, ...] = (),
    **more: Any,
) -> Any:
    return declare_kind(
        code,
        name,
        read=read,
        change=change,
        lifecycle=lifecycle,
        sees=EVERYONE_WITH_THE_RIGHT,
        title=title,
        shown=shown,
        no_export="Salary data",
        no_import="Salary data",
        **more,
    )


existing(
    PayrollRun,
    forms=True,
    declared=_existing_kind(
        "payroll_run",
        "Salary run",
        "payroll.run.read",
        "payroll.run.propose",
        steps(
            "status",
            start="draft",
            open=_OPEN,
            actions=(
                action(
                    "check",
                    "Mark as checked",
                    right="payroll.run.propose",
                    from_states=("draft",),
                    undone_by=(
                        "can't be undone, because it only records that "
                        "somebody looked the draft over"
                    ),
                ),
                action(
                    "approve",
                    "Approve",
                    right="payroll.run.approve",
                    from_states=("draft",),
                    to="approved",
                    decides=True,
                    undone_by="cancel",
                ),
                action(
                    "post",
                    "Post",
                    right="payroll.run.post",
                    from_states=("approved",),
                    to="finalized",
                    undone_by=(
                        "can't be undone, because posted pay is corrected by "
                        "reversing payslips"
                    ),
                ),
                lets_go(
                    action(
                        "cancel",
                        "Cancel",
                        right="payroll.run.propose",
                        from_states=("draft", "approved"),
                        to="cancelled",
                        reason=True,
                        undone_by="can't be undone, because a cancelled run is prepared "
                        "again as a new one",
                    )
                ),
                action(
                    "payment_list",
                    "Payment list",
                    right="payroll.pay_account.show",
                    from_states=("finalized",),
                    undone_by=(
                        "can't be undone, because it only makes a file, which "
                        "changes nothing in the run"
                    ),
                ),
            ),
        ),
        "run_ref",
        ends=kept("A run is cancelled or corrected by reversing payslips; it stays."),
    ),
    run_ref=text("Run", 160, uses=_FOUND),
    period_start=day("From", uses=_PAGE),
    period_end=day("Until", uses=_PAGE),
    currency_code=text("Currency", 3, uses=_PAGE),
    status=choice("Status", RunStatus, uses=_PAGE | Use.FILTER),
    checked_at=moment("Checked on", uses=Use.PAGE),
)

existing(
    Payslip,
    _existing_kind(
        "payslip",
        "Payslip",
        "payroll.payslip.read",
        "payroll.run.propose",
        steps(
            "status",
            start="made",
            open=_OPEN,
            actions=(
                action(
                    "reverse",
                    "Reverse",
                    right="payroll.payslip.reverse",
                    from_states=("made",),
                    to="reversed",
                    reason=True,
                    works_out=lambda *given: _paid_after(*given),
                    undone_by=(
                        "can't be undone, because a reversal is itself the correction"
                    ),
                ),
                action(
                    "pdf",
                    "PDF",
                    right="payroll.payslip.read",
                    from_states=("made",),
                    undone_by=(
                        "can't be undone, because it only makes a file, which "
                        "changes nothing in the payslip"
                    ),
                ),
            ),
        ),
        "period_start",
        shown=(
            shown_to(
                STAFF,
                account="employee_ref",
                fields=("period_start", "period_end", "status"),
                actions=("pdf",),
                does=("add_salary_account",),
                only={"released": ("yes",)},
                named="My payslips",
            ),
        ),
        ends=kept("A wrong payslip is reversed, never removed."),
    ),
    employee_ref=text("Person", 240, uses=_FOUND),
    period_start=day("From", uses=_PAGE),
    period_end=day("Until", uses=_PAGE),
    status=choice("Status", SlipStatus, uses=_PAGE | Use.FILTER),
)

existing(
    Loan,
    forms=True,
    declared=_existing_kind(
        "staff_loan",
        "Staff loan",
        "payroll.loan.read",
        "payroll.loan.change",
        steps(
            "status",
            start="draft",
            open=_OPEN,
            actions=(
                # to="": a claim for overpaid money is paid out by its approval
                action(
                    "approve",
                    "Approve",
                    right="payroll.loan.approve",
                    from_states=("draft",),
                    decides=True,
                    undone_by="withdraw_approval",
                ),
                action(
                    "pay_out",
                    "Pay out",
                    right="payroll.loan.pay",
                    from_states=("approved",),
                    to="paid_out",
                    ask={
                        "paid_on": day("Date paid"),
                        "reference": text("Reference", 200),
                    },
                    undone_by="take_back_pay_out",
                ),
                action(
                    "write_off",
                    "Write off",
                    right="payroll.loan.write_off",
                    from_states=("paid_out",),
                    reason=True,
                    undone_by="take_back_write_off",
                ),
                action(
                    "take_back_write_off",
                    "Take back the write-off",
                    right="payroll.loan.write_off",
                    from_states=("paid_out",),
                    reason=True,
                    undone_by="write_off",
                ),
                lets_go(
                    action(
                        "drop",
                        "Drop",
                        right="payroll.loan.change",
                        from_states=("draft", "approved"),
                        to="dropped",
                        undone_by="can't be undone, because a dropped loan is asked for "
                        "again",
                    )
                ),
                # to="": back to draft, or a claim ends
                action(
                    "withdraw_approval",
                    "Withdraw the approval",
                    right="payroll.loan.approve",
                    from_states=("approved", "paid_out"),
                    undone_by=(
                        "can't be undone, because a loan is approved again "
                        "and a claim is entered anew"
                    ),
                ),
                action(
                    "take_back_pay_out",
                    "Take back the pay-out and end the loan",
                    right="payroll.loan.pay",
                    from_states=("paid_out",),
                    to="dropped",
                    reason=True,
                    undone_by=(
                        "can't be undone, because the loan ends: a new one is "
                        "made instead"
                    ),
                ),
                action(
                    "take_back_repayment",
                    "Take back the last repayment",
                    right="payroll.loan.pay",
                    from_states=("paid_out",),
                    reason=True,
                    undone_by=(
                        "can't be undone, because the repayment is recorded "
                        "again instead"
                    ),
                ),
            ),
        ),
        "purpose",
        shown=(
            shown_to(
                STAFF,
                account="borrower_party_id",
                fields=(
                    "purpose",
                    "principal",
                    "months",
                    "currency_code",
                    "status",
                    "first_day",
                    "paid_out_on",
                ),
                creates=("purpose", "principal", "months"),
                named="My loans",
            ),
        ),
        ends=kept("A loan is dropped, repaid or written off; it stays."),
    ),
    employee_ref=text("Person", 240, uses=_FOUND),
    purpose=text("For", 200, uses=_FOUND),
    currency_code=text("Currency", 3, uses=_PAGE),
    principal=quantity("Amount", uses=_PAGE),
    months=whole("Months", uses=_PAGE),
    first_day=day("First taken", uses=_PAGE),
    status=choice("Status", LoanStatus, uses=_PAGE | Use.FILTER),
    paid_out_on=day("Paid out on", uses=Use.PAGE),
    paid_out_reference=text("Reference", 200, uses=Use.PAGE),
    written_off=quantity("Written off", uses=Use.PAGE),
)

existing(
    PayrollPayment,
    _existing_kind(
        "payroll_payment",
        "Payroll payment",
        "payroll.statutory.pay",
        "payroll.statutory.pay",
        none("written when paid"),
        "reference",
        ends=kept("Money that left the bank."),
        # one person's salary where one is paid
        unrecorded=("amount",),
    ),
    forms=True,
    private=("unused",),
    kind=text("Kind", 12, uses=_PAGE | Use.FILTER),
    account_ref=text("Account", 240, uses=_PAGE | Use.FILTER),
    beneficiary_ref=text("Paid to", 240, uses=_PAGE | Use.FILTER),
    paid_on=day("Paid on", uses=_PAGE | Use.FILTER),
    reference=text("Reference", 200, uses=_FOUND),
    amount=quantity("Amount", uses=_PAGE),
    status=text("Status", 12, uses=_PAGE | Use.FILTER),
)

existing(
    PayPart,
    _existing_kind(
        "pay_part",
        "Part of pay",
        "payroll.pay_part.read",
        "payroll.run.pay",
        none("paid once"),
        "amount",
        ends=kept("Salaries are worked out and paid by it."),
    ),
    amount=quantity("Amount", uses=_PAGE),
    made_at=moment("Made", uses=_PAGE),
)


def _setup_kind(code: str, name: str, title: str, **more: Any) -> Any:
    return _existing_kind(
        code,
        name,
        f"payroll.{code}.read",
        f"payroll.{code}.change",
        none("by date"),
        title,
        **more,
    )


existing(
    PayComponent,
    _setup_kind(
        "pay_component",
        "Pay component",
        "component_code",
        ends=kept("Salaries are worked out and paid by it."),
    ),
    forms=True,
    component_code=text("Code", 80, uses=_FOUND),
    name=text("Name", 240, uses=_FOUND),
    kind=text("Kind", 30, uses=_PAGE | Use.FILTER),
    status=text("Status", 20, uses=_PAGE | Use.FILTER),
)

existing(
    PayStructure,
    _setup_kind(
        "pay_structure",
        "Pay structure",
        "code",
        ends=kept("Salaries are worked out and paid by it."),
    ),
    forms=True,
    code=text("Code", 80, uses=_FOUND),
    name=text("Name", 240, uses=_FOUND),
    currency_code=text("Currency", 3, uses=_PAGE),
    status=text("Status", 20, uses=_PAGE | Use.FILTER),
)

existing(
    PayStructureRevision,
    _setup_kind(
        "pay_structure_version",
        "Pay structure version",
        "version",
        ends="effective_to",
    ),
    forms=True,
    version=whole("Version", uses=_PAGE),
    effective_from=day("From", uses=_PAGE | Use.FILTER),
    effective_to=day("Until", uses=_PAGE),
    net_payable_account_ref=text("Net pay account code", 240, uses=Use.PAGE),
)

existing(
    EmployeePayAssignment,
    _setup_kind(
        "pay_assignment",
        "Pay assignment",
        "effective_from",
        ends="effective_to",
    ),
    forms=True,
    employee_ref=text("Person", 240, uses=_FOUND),
    effective_from=day("From", uses=_PAGE | Use.FILTER),
    effective_to=day("Until", uses=_PAGE | Use.FILTER),
    source_ref=text("Reference", 240, uses=Use.PAGE),
    status=text("Status", 20, uses=_PAGE | Use.FILTER),
)

RECORD_MODELS: tuple[type, ...] = (
    PayRate,
    PayRateBand,
    PayRelief,
    ComponentSource,
    AgreedAmount,
    MonthFigures,
    PayAccount,
)
NEW_MODELS: tuple[type, ...] = (*RECORD_MODELS, *ROW_MODELS)

# Staff see the count of instalments missed on the loan list.
table_words.say(
    LoanDue,
    read=("payroll.loan.read",),
    written_by=("dotmac_payroll.pay:propose_payslip",),
    sees=table_words.STAFF,
)
# The balance on the loan list and the person's own loan page show them.
table_words.say(
    LoanRepayment,
    read=("payroll.loan.read", "payroll.loan.own"),
    written_by=(
        "payroll.loan.repay",
        "payroll.payroll_run.post",
        "payroll.payslip.reverse",
        "payroll.staff_loan.take_back_repayment",
    ),
    sees="a person the repayments of their own loan",
)
# The loan's page and the person's own loan page show the note.
table_words.say(
    PayToldByHand,
    read=("payroll.loan.read", "payroll.loan.own"),
    written_by=("payroll.loan.told_by_hand", "payroll.loan.take_back_told"),
    sees="a person the note on their own loan",
)
# the database grants no DELETE on it either (py_0021)
never_deleted("pay_told_by_hand", "a person's word that stood for a message")

# What a payslip was worked out with: the program compares and works again from
# it; no page shows the row itself.
table_words.say(
    PayslipTerms,
    written_by=("dotmac_payroll.pay:propose_payslip",),
    shown=False,
)
# On the payslip, the person's own payslip page and the printed payslip.
table_words.say(
    PayDifference,
    read=("payroll.payslip.read",),
    written_by=("dotmac_payroll.pay:propose_payslip",),
    sees="a person the differences on their own payslip",
)
# The loan's page shows what a take-back is made of, and what was set right;
# the office's work list names each take-back still to be seen to.
table_words.say(
    PayTakeBack,
    read=("payroll.loan.read", "payroll.loan.change"),
    written_by=("dotmac_payroll.pay:_draft_take_back",),
    sees=table_words.STAFF,
)
table_words.say(
    PayCorrectionDone,
    read=("payroll.loan.read",),
    written_by=("dotmac_payroll.pay:figures_set_right",),
    sees=table_words.STAFF,
)

__all__ = [
    "AgreedAmount",
    "ComponentSource",
    "Loan",
    "LoanDue",
    "PayDifference",
    "PayslipTerms",
    "LoanRepayment",
    "Method",
    "NEW_MODELS",
    "PayAccount",
    "PayPart",
    "PayRate",
    "PayRateBand",
    "Payslip",
    "RECORD_MODELS",
    "Source",
]


# who these name when two are put together or one is retired (party_held)
# while something of it is left to take back
_LOAN_LEFT = (
    "status IN ('draft', 'approved') OR (status = 'paid_out' AND principal > "
    "written_off + COALESCE((SELECT sum(r.principal) FROM "
    "mod_payroll.loan_repayments r WHERE r.tenant_id = loans.tenant_id "
    "AND r.loan_id = loans.id), 0))"
)
says(
    Loan.borrower_party_id,
    # a merge is held by a repaid one too: nothing moves it
    holds("staff loan", _LOAN_LEFT, in_merge="status <> 'dropped'"),
)


# what a merge and a retiring do with each column that may name a person
says(AgreedAmount.employee_ref, holds("agreed pay amount", "false", merge_any=True))
says(Loan.employee_ref, ignored("said by the borrower of the loan"))
says(PayAccount.employee_ref, holds("pay account", "false", merge_any=True))
says(Payslip.employee_ref, ignored("money, kept in the name it was made in"))
says(PayPaidByHand.employee_ref, ignored("money, kept in the name it was noted in"))


says(
    MonthFigures.employee_ref,
    holds("month's days and hours not yet paid", "payslip_id IS NULL"),
)


# Ids that are no key in the database, and what each one is.
for _model, _column, _said in (
    (
        PayPaidByHandBack,
        "note_id",
        reference(
            "Note", why="The paid-by-hand note that was taken back; no database key."
        ),
    ),
):
    _model.__table__.c[_column].info.update(_said.column.info)
