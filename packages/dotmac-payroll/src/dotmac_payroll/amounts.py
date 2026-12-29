"""What a payslip pays, on its own page and for those who may see payslips."""

from __future__ import annotations

from decimal import Decimal
from functools import partial
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.doctype_resource import OwnDetail, OwnDo, OwnTable
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import DEFAULT_ROUNDING
from dotmac_kernel.records import EntriesSection, Entry, EntryLink
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import select

from dotmac_payroll import differences, pay
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollLiability,
    PayrollRun,
)
from dotmac_payroll.records import (
    Loan,
    PayAccount,
    PayCorrectionDone,
    PayPaidByHand,
    PayPaidByHandBack,
    PayPart,
    Payslip,
    PayTakeBack,
    PayToldByHand,
)


def own_payslip(ctx: ListContext, record_id: UUID) -> OwnDetail:
    """The person's own: lines, totals and what was paid. The caller has
    already found the payslip to be theirs and posted."""
    slip = ctx.db.get(Payslip, record_id)
    if slip is None or slip.tenant_id != ctx.tenant_id:
        return OwnDetail()
    calculation = ctx.db.get(PayrollCalculation, slip.calculation_id)
    if calculation is None:
        return OwnDetail()
    net = ctx.db.scalar(
        select(PayrollLiability).where(
            PayrollLiability.tenant_id == ctx.tenant_id,
            PayrollLiability.calculation_id == calculation.id,
            PayrollLiability.liability_key == "employee-net-pay",
        )
    )
    paid = Decimal(0) if net is None else pay.paid_amount(ctx.db, ctx.tenant_id, net.id)

    def money(value: Decimal) -> str:
        return f"{value:,.2f} {calculation.currency_code}"

    lines = differences.page_lines(ctx.db, ctx.tenant_id, slip.id, calculation.id)
    return OwnDetail(
        figures=(
            ("Days", slip.days_note),
            ("Gross", money(calculation.gross_amount)),
            ("Deductions", money(calculation.deduction_amount)),
            ("Net", money(calculation.net_amount)),
            ("Paid", money(paid)),
        ),
        tables=(
            OwnTable(
                "Payslip lines",
                ("Line", "Kind", "Amount"),
                tuple(
                    (name, kind.replace("_", " ").capitalize(), money(amount))
                    for _, name, kind, amount, _ in lines
                ),
            ),
        ),
    )


def _amounts(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    slip = ctx.db.get(Payslip, UUID(record_id))
    if slip is None or slip.tenant_id != ctx.tenant_id:
        return []
    calculation = ctx.db.get(PayrollCalculation, slip.calculation_id)
    run = ctx.db.get(PayrollRun, slip.run_id)
    if calculation is None or run is None:
        return []
    said = [("gross", "Gross pay", calculation.gross_amount)]
    said += [
        # A final pay says how every line was reached.
        (key, f"{name} ({how})" if slip.final_day and how else name, amount)
        for key, name, _, amount, how in differences.page_lines(
            ctx.db, ctx.tenant_id, slip.id, calculation.id
        )
    ]
    said.append(("net", "Net pay", calculation.net_amount))
    places = run.minor_units
    words = [
        (key, f"{name}: {run.currency_code} {amount:,.{places}f}")
        for key, name, amount in said
    ]
    if slip.final_day or any(
        said in slip.days_note
        for said in ("; difference for ", "; a loan instalment ", "; taken back for ")
    ):
        # Days, and leave or a difference not paid, so that nobody misses it.
        words.insert(0, ("days", slip.days_note))
    entries = [Entry(key, run.created_at, "", text) for key, text in words]
    # The parts it is paid in; each is split, paid or taken back on its record.
    entries += [
        Entry(
            str(part.id),
            part.made_at,
            "",
            f"{run.currency_code} {part.amount:,.{places}f}: "
            f"{'paid' if part.settlement_id else 'to pay'}",
            link=EntryLink(kind="pay_part", id=str(part.id)),
        )
        for part in ctx.db.scalars(
            select(PayPart)
            .join(
                PayrollLiability,
                (PayrollLiability.id == PayPart.liability_id)
                & (PayrollLiability.tenant_id == PayPart.tenant_id),
            )
            .where(
                PayPart.tenant_id == ctx.tenant_id,
                PayrollLiability.calculation_id == calculation.id,
            )
            .order_by(PayPart.made_at, PayPart.id)
        )
    ]
    entries += [
        Entry(str(note.id), note.noted_at, "", _by_hand_words(ctx, note, back))
        for note, back in ctx.db.execute(
            select(PayPaidByHand, PayPaidByHandBack)
            .outerjoin(
                PayPaidByHandBack,
                (PayPaidByHandBack.note_id == PayPaidByHand.id)
                & (PayPaidByHandBack.tenant_id == PayPaidByHand.tenant_id),
            )
            .where(
                PayPaidByHand.tenant_id == ctx.tenant_id,
                PayPaidByHand.employee_ref == slip.employee_ref,
                PayPaidByHand.period_start == slip.period_start,
            )
            .order_by(PayPaidByHand.number)
        )
    ]
    return entries[offset : offset + limit]


def _by_hand_words(
    ctx: ListContext, note: PayPaidByHand, back: PayPaidByHandBack | None
) -> str:
    day = partial(company_day, ctx.db, ctx.tenant_id)
    said = (
        f"Paid by hand after leaving, noted {day(note.noted_at):%Y-%m-%d}: "
        f"{note.currency_code} {note.amount:,.2f}, reference {note.reference}. "
    )
    if back is None:
        return said + pay.BOOKS_NOTHING
    return said + f"Taken back {day(back.taken_at):%Y-%m-%d}: {back.reason}"


SECTION = EntriesSection(
    "amounts",
    LocalizedText("payroll.section.amounts", "Amounts"),
    _amounts,
    read="payroll.payslip.read",
)


def _taken_back(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> list[Entry]:
    """What a take-back of pay is made of: the month, the days, and every line
    paid too much, with the pension and tax the office sets right itself."""
    row = ctx.db.scalar(
        select(PayTakeBack).where(
            PayTakeBack.tenant_id == ctx.tenant_id,
            PayTakeBack.loan_id == UUID(record_id),
        )
    )
    if row is None:
        return []
    paid = (
        (row.part_paid * row.days_counted)
        .quantize(Decimal("0.01"), rounding=DEFAULT_ROUNDING)
        .normalize()
    )
    due = (
        (row.part_due * row.days_counted)
        .quantize(Decimal("0.01"), rounding=DEFAULT_ROUNDING)
        .normalize()
    )
    said = [
        f"{row.period_start:%B %Y}: {paid:f} of {row.days_counted} days paid, "
        f"{due:f} due ({'; '.join(words for _, _, words in row.changes)})"
    ]
    said += [
        f"{name}: {Decimal(amount):,.2f} paid too much"
        + ("" if kind == "earning" else " (not taken back by the program)")
        if Decimal(amount) > 0
        else f"{name}: {-Decimal(amount):,.2f} too little"
        for _component, _code, name, kind, amount in row.lines
    ]
    said += [
        f"Pension and tax {'turned back' if done.turned_back else 'set right'} "
        f"{company_day(ctx.db, ctx.tenant_id, done.done_at):%Y-%m-%d}: {done.words}"
        for done in ctx.db.scalars(
            select(PayCorrectionDone)
            .where(
                PayCorrectionDone.tenant_id == ctx.tenant_id,
                PayCorrectionDone.loan_id == row.loan_id,
            )
            .order_by(PayCorrectionDone.done_at)
        )
    ]
    said += _told_lines(ctx, row.loan_id)
    return [
        Entry(str(number), ctx.now, "", text)
        for number, text in enumerate(said[offset : offset + limit], offset)
    ]


def _told_lines(ctx: ListContext, loan_id: UUID) -> list[str]:
    """Who was not told and why, and every word said by hand."""
    lines = [
        f"Told by hand on {note.day:%Y-%m-%d}: {note.words}"
        if note.kind == "told"
        else "Telling by hand taken back "
        f"{company_day(ctx.db, ctx.tenant_id, note.said_at):%Y-%m-%d}: {note.words}"
        for note in ctx.db.scalars(
            select(PayToldByHand)
            .where(
                PayToldByHand.tenant_id == ctx.tenant_id,
                PayToldByHand.loan_id == loan_id,
            )
            .order_by(PayToldByHand.number)
        )
    ]
    loan = ctx.db.get(Loan, loan_id)
    if (
        loan is not None
        and loan.status == "paid_out"
        and pay.owed(ctx.db, loan) > 0
        and not pay.told(ctx.db, loan)
    ):
        why = pay.why_not_told(ctx.db, loan)
        lines.insert(0, f"Not told yet: {why}. Nothing is taken from pay.")
    return lines


TAKE_BACK = EntriesSection(
    "too_much",
    LocalizedText("payroll.section.too_much", "Pay paid too much"),
    _taken_back,
    read="payroll.loan.read",
)


def _no_account(ctx: ListContext) -> bool:
    return (
        ctx.db.scalar(
            select(PayAccount.id).where(
                PayAccount.tenant_id == ctx.tenant_id,
                PayAccount.employee_ref == ctx.actor_id,
            )
        )
        is None
    )


def _add_account(ctx: ListContext) -> None:
    """Empty, for the person to fill on "My salary account"; nothing is paid
    into it until somebody with the right approves what they gave."""
    if _no_account(ctx):
        ctx.db.add(
            PayAccount(
                tenant_id=ctx.tenant_id,
                employee_ref=ctx.actor_id,
                account_name="",
                bank_code="",
            )
        )
        ctx.db.flush()


OWN_DO = (
    OwnDo("add_salary_account", "Add my salary account", _add_account, _no_account),
)
