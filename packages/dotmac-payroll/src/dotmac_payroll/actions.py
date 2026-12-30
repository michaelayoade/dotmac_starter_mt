"""What each declared action of a run, payslip or loan runs: the module's own
functions, and the actions that move no status but ask questions."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.exceptions import ConflictError, NotFoundError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.record_actions import GivenFile, Step
from dotmac_kernel.record_kind import action
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import select
from sqlalchemy.orm import Session, object_session

from dotmac_payroll import pay, run_form, service, settlement_books
from dotmac_payroll.models import (
    PayrollCalculation,
    PayrollLiability,
    PayrollLiabilityAdjustment,
    PayrollLiabilitySettlement,
    PayrollPayment,
    PayrollSettlementReversal,
)
from dotmac_payroll.payment_actions import paid_from, paid_from_choices
from dotmac_payroll.ports import ACCOUNT_CHECKS, PAYSLIP_DOCUMENTS
from dotmac_payroll.records import (
    ComponentSource,
    Loan,
    LoanDue,
    LoanRepayment,
    MonthFigures,
    PayAccount,
    PayPart,
    Payslip,
)

_REFUSALS = (
    service.PayrollNotFound,
    service.PayrollConflict,
    service.PayrollRuleViolation,
)


def _rule(run: Callable[..., None]) -> Callable[..., tuple[()]]:
    def rule(locked: Any, record: Any, value: Any, now: Any) -> tuple[()]:
        try:
            run(
                object_session(record),
                record,
                value,
                tenant_id=record.tenant_id,
                actor=UUID(locked.actor_id),
                now=now,
            )
        except _REFUSALS as exc:
            raise ConflictError(str(exc), code="blocked") from exc
        return ()

    return rule


def _approve(db: Any, run: Any, value: Any, **who: Any) -> None:
    pay.approve(db, tenant_id=who["tenant_id"], actor=who["actor"], run_id=run.id)


def _check(db: Any, run: Any, value: Any, **who: Any) -> None:
    pay.check_run(db, tenant_id=who["tenant_id"], actor=who["actor"], run_id=run.id)


def _check_offered(locked: Any, run: Any) -> str | None:
    return pay.check_has_a_use(run.created_by_id) or None


def _post(db: Any, run: Any, value: Any, **who: Any) -> None:
    pay.post(db, tenant_id=who["tenant_id"], actor=who["actor"], run_id=run.id)


def _cancel(db: Any, run: Any, value: Any, **who: Any) -> None:
    pay.cancel_run(
        db,
        tenant_id=who["tenant_id"],
        actor=who["actor"],
        run_id=run.id,
        reason=value.reason,
    )


def _reverse(db: Any, slip: Any, value: Any, **who: Any) -> None:
    pay.reverse_payslip(
        db,
        tenant_id=who["tenant_id"],
        actor=who["actor"],
        payslip_id=slip.id,
        reason=value.reason,
    )


def _approve_loan(db: Any, loan: Any, value: Any, **who: Any) -> None:
    pay.approve_loan(
        db, tenant_id=who["tenant_id"], actor=who["actor"], loan_id=loan.id
    )


def _pay_out(db: Any, loan: Any, value: Any, **who: Any) -> None:
    booked = db.info.get(pay.BOOKED_BY_BANK, set())
    write = pay.pay_out_loan
    if loan.id in booked:
        booked.discard(loan.id)
        write = pay.mark_loan_paid
    write(
        db,
        tenant_id=who["tenant_id"],
        actor=who["actor"],
        loan_id=loan.id,
        on=value.values["paid_on"],
        reference=str(value.values["reference"]),
    )


def _write_off(db: Any, loan: Any, value: Any, **who: Any) -> None:
    pay.write_off_loan(
        db,
        tenant_id=who["tenant_id"],
        actor=who["actor"],
        loan_id=loan.id,
        reason=value.reason,
    )


def _withdraw_approval(db: Any, loan: Any, value: Any, **who: Any) -> None:
    pay.withdraw_loan_approval(
        db, tenant_id=who["tenant_id"], actor=who["actor"], loan_id=loan.id
    )


def _take_back_write_off(db: Any, loan: Any, value: Any, **who: Any) -> None:
    pay.take_back_write_off(
        db,
        tenant_id=who["tenant_id"],
        actor=who["actor"],
        loan_id=loan.id,
        reason=value.reason,
    )


def _take_back_pay_out(db: Any, loan: Any, value: Any, **who: Any) -> None:
    pay.take_back_pay_out(
        db,
        tenant_id=who["tenant_id"],
        actor=who["actor"],
        loan_id=loan.id,
        reason=value.reason,
    )


def _take_back_repayment(db: Any, loan: Any, value: Any, **who: Any) -> None:
    pay.take_back_hand_repayment(
        db,
        tenant_id=who["tenant_id"],
        actor=who["actor"],
        loan_id=loan.id,
        reason=value.reason,
    )


def _drop(db: Any, loan: Any, value: Any, **who: Any) -> None:
    pay.drop_loan(db, tenant_id=who["tenant_id"], actor=who["actor"], loan_id=loan.id)


# A posted run, a payslip taken back and a loan's moves write more than their
# own record. What they change is locked with it, in payroll's one order; what
# they put in the books is written after the status (`carried`).


def _figures_of(db: Session, tenant_id: UUID, slip_ids: Sequence[UUID]) -> set[UUID]:
    """The month figures posting uses or a reversal gives back: those linked to
    the payslips, and any confirmed for the same person and period."""
    linked = select(MonthFigures.id).where(
        MonthFigures.tenant_id == tenant_id, MonthFigures.payslip_id.in_(slip_ids)
    )
    same = (
        select(MonthFigures.id)
        .join(
            Payslip,
            (Payslip.tenant_id == MonthFigures.tenant_id)
            & (Payslip.employee_ref == MonthFigures.employee_ref)
            & (Payslip.period_start == MonthFigures.period_start)
            & (Payslip.period_end == MonthFigures.period_end),
        )
        .where(MonthFigures.tenant_id == tenant_id, Payslip.id.in_(slip_ids))
    )
    return {*db.scalars(linked), *db.scalars(same)}


def _of_run(db: Session, tenant_id: UUID, run_id: UUID) -> Mapping[type, Any]:
    """Posting releases the run's payslips and takes its loan instalments."""
    slips = db.scalars(
        select(Payslip.id)
        .join(PayrollCalculation, PayrollCalculation.id == Payslip.calculation_id)
        .where(Payslip.tenant_id == tenant_id, PayrollCalculation.run_id == run_id)
    ).all()
    loans = db.scalars(
        select(LoanDue.loan_id).where(
            LoanDue.tenant_id == tenant_id, LoanDue.payslip_id.in_(slips)
        )
    ).all()
    return {
        Payslip: slips,
        Loan: set(loans),
        MonthFigures: _figures_of(db, tenant_id, slips),
    }


def _of_slip(db: Session, tenant_id: UUID, slip_id: UUID) -> Mapping[type, Any]:
    """Taking a payslip back changes what it owes, the payments that had settled
    any of it, and the loans it took from."""
    owed = db.scalars(
        select(PayrollLiability.id)
        .join(Payslip, Payslip.calculation_id == PayrollLiability.calculation_id)
        .where(
            PayrollLiability.tenant_id == tenant_id,
            Payslip.id == slip_id,
            PayrollLiability.settlement_mode != "internal_recovery",
        )
    ).all()
    payments = db.scalars(
        select(PayrollLiabilitySettlement.payment_id).where(
            PayrollLiabilitySettlement.tenant_id == tenant_id,
            PayrollLiabilitySettlement.liability_id.in_(owed),
            PayrollLiabilitySettlement.payment_id.is_not(None),
        )
    ).all()
    loans = db.scalars(
        select(LoanRepayment.loan_id).where(
            LoanRepayment.tenant_id == tenant_id,
            LoanRepayment.payslip_id == slip_id,
            LoanRepayment.reverses_id.is_(None),
        )
    ).all()
    return {
        PayrollPayment: set(payments),
        PayrollLiability: owed,
        Loan: set(loans),
        MonthFigures: _figures_of(db, tenant_id, [slip_id]),
    }


RUN_STEPS = {
    "check": Step(blocked=_check_offered, rule=_rule(_check)),
    "approve": Step(rule=_rule(_approve)),
    "post": Step(
        rule=_rule(_post),
        writes=(Payslip, PayrollLiability, PayPart, LoanRepayment, MonthFigures),
        also=_of_run,
        then=True,
    ),
    "cancel": Step(rule=_rule(_cancel)),
}


def _no_pdf(locked: Any, slip: Any) -> str | None:
    if slip.released != "yes":
        return "There is a PDF once the run is posted."
    if not active_contributions(PAYSLIP_DOCUMENTS):
        return "Payslip documents are not set up."
    return None


def pdf_file(ctx: ListContext, slip_id: UUID, values: Mapping[str, Any]) -> GivenFile:
    """The payslip as issued; the same document each time."""
    try:
        name, body = active_contributions(PAYSLIP_DOCUMENTS)[0].pdf(ctx, slip_id)
    except _REFUSALS as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    return GivenFile(name, "application/pdf", body)


SLIP_STEPS = {
    "reverse": Step(
        rule=_rule(_reverse),
        writes=(
            PayrollPayment,
            PayrollLiability,
            PayrollLiabilityAdjustment,
            PayrollSettlementReversal,
            LoanRepayment,
            MonthFigures,
        ),
        also=_of_slip,
        then=True,
    ),
    "pdf": Step(blocked=_no_pdf),
}
LOAN_STEPS = {
    "approve": Step(rule=_rule(_approve_loan), then=True),
    "pay_out": Step(rule=_rule(_pay_out), then=True),
    "write_off": Step(rule=_rule(_write_off), then=True),
    "drop": Step(rule=_rule(_drop)),
    "take_back_write_off": Step(rule=_rule(_take_back_write_off), then=True),
    "withdraw_approval": Step(rule=_rule(_withdraw_approval), then=True),
    "take_back_pay_out": Step(rule=_rule(_take_back_pay_out), then=True),
    "take_back_repayment": Step(
        rule=_rule(_take_back_repayment), writes=(LoanRepayment,), then=True
    ),
}


# ── actions that move no status ─────────────────────────────────────────────


def _field(name: str, label: str, kind: str = "text", **how: Any) -> ActionField:
    return ActionField(
        name, T(f"payroll.field.{name}", label), kind, required=True, **how
    )


def _money(values: Mapping[str, Any], name: str) -> Decimal:
    try:
        return Decimal(str(values[name]))
    except (InvalidOperation, KeyError):
        raise ConflictError("Say an amount.", code="blocked") from None


def _own(run: Callable[..., Any]) -> Callable[..., None]:
    def command(
        ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
    ) -> None:
        try:
            found = UUID(str(record_id))
        except ValueError:
            raise NotFoundError("The record is not there.") from None
        try:
            run(ctx, found, values)
        except _REFUSALS as exc:
            raise ConflictError(str(exc), code="blocked") from exc

    return command


def _who(ctx: ListContext) -> dict[str, Any]:
    return {"tenant_id": ctx.tenant_id, "actor": UUID(ctx.actor_id)}


def _repay(ctx: ListContext, loan_id: UUID, values: Mapping[str, Any]) -> None:
    # Imported here: the command names the manifest, which imports this module.
    from dotmac_payroll import loan_commands

    loan_commands.repay(
        ctx,
        loan_id,
        principal=_money(values, "repaid"),
        interest=_money(values, "repaid_interest"),
        reference=str(values["reference"]),
    )


def _told_by_hand(ctx: ListContext, loan_id: UUID, values: Mapping[str, Any]) -> None:
    from dotmac_payroll import loan_commands

    loan_commands.tell_by_hand(
        ctx,
        loan_id,
        day=date.fromisoformat(str(values["told_on"])),
        how=str(values["told_how"]),
    )


def _take_back_told(ctx: ListContext, loan_id: UUID, values: Mapping[str, Any]) -> None:
    from dotmac_payroll import loan_commands

    loan_commands.take_back_telling(ctx, loan_id, reason=str(values["why"]))


def _overpaid(ctx: ListContext, slip_id: UUID, values: Mapping[str, Any]) -> None:
    pay.claim_overpaid(
        ctx.db,
        payslip_id=slip_id,
        amount=_money(values, "amount"),
        gross=_money(values, "gross"),
        months=int(str(values["months"])),
        first_day=date.fromisoformat(str(values["first_day"])),
        reason=str(values["why"]),
        other_pay=bool(values.get("other_pay")),
        **_who(ctx),
    )


def _overpaid_shows(ctx: ListContext, record_id: str) -> list[tuple[T, str]]:
    """Before the claim is made: what a take-back of the month already asks."""
    slip = ctx.db.get(Payslip, UUID(record_id))
    if slip is None or slip.tenant_id != ctx.tenant_id:
        return []
    said = pay.take_back_said(ctx.db, ctx.tenant_id, slip)
    return [(T("payroll.field.already_taken", "Already"), said)] if said else []


def _figures_right(ctx: ListContext, loan_id: UUID, values: Mapping[str, Any]) -> None:
    pay.figures_set_right(
        ctx.db, loan_id=loan_id, words=str(values["how_set_right"]), **_who(ctx)
    )


def _paid_by_hand(ctx: ListContext, slip_id: UUID, values: Mapping[str, Any]) -> None:
    pay.note_paid_by_hand(
        ctx.db, payslip_id=slip_id, reference=str(values["reference"]), **_who(ctx)
    )


def _paid_by_hand_back(
    ctx: ListContext, slip_id: UUID, values: Mapping[str, Any]
) -> None:
    pay.take_back_paid_by_hand(
        ctx.db, payslip_id=slip_id, reason=str(values["why"]), **_who(ctx)
    )


def _paid_by_hand_shows(ctx: ListContext, record_id: str) -> list[tuple[T, str]]:
    return [(T("payroll.field.books_nothing", "Books"), pay.BOOKS_NOTHING)]


def _split(ctx: ListContext, part_id: UUID, values: Mapping[str, Any]) -> None:
    pay.split_part(
        ctx.db, part_id=part_id, amount=_money(values, "split_amount"), **_who(ctx)
    )


def _hand(ctx: ListContext, part_id: UUID, values: Mapping[str, Any]) -> None:
    payment_id = uuid4()
    settlement_books.record_salaries(
        ctx,
        payment_id,
        [part_id],
        paid_from(values["paid_from"]),
        date.fromisoformat(str(values["paid_day"])),
        str(values["reference"]),
        True,
        f"hand:{payment_id}",
    )


def _back(ctx: ListContext, part_id: UUID, values: Mapping[str, Any]) -> None:
    pay.take_back(
        ctx,
        part_id,
        str(values["why"]),
        date.fromisoformat(str(values["came_back"])),
    )


def _approve_account(
    ctx: ListContext, account_id: UUID, values: Mapping[str, Any]
) -> None:
    pay.approve_account(ctx.db, account_id=account_id, **_who(ctx))


def _ask_checks(db: Any, tenant_id: UUID, account_id: UUID, by: UUID) -> None:
    for source in active_contributions(ACCOUNT_CHECKS):
        source.ask(db, tenant_id, account_id, by)  # type: ignore[attr-defined]


def check_written(ctx: ListContext, account_id: UUID, name: str) -> None:
    """A new account number is asked about at once, where anybody answers."""
    if ctx.actor_id:
        try:
            _ask_checks(ctx.db, ctx.tenant_id, account_id, UUID(ctx.actor_id))
        except _REFUSALS:
            # the number is kept; the approver sees "not checked"
            return


def _check_name(ctx: ListContext, account_id: UUID, values: Mapping[str, Any]) -> None:
    _ask_checks(ctx.db, ctx.tenant_id, account_id, UUID(ctx.actor_id))


def _name_status(
    db: Any, scope: Any, ids: Sequence[Any], viewer: Any
) -> dict[Any, str]:
    sources = active_contributions(ACCOUNT_CHECKS)
    return {
        account_id: (
            sources[0].status(db, scope.tenant_id, account_id)  # type: ignore[attr-defined]
            if sources
            else "not checked"
        )
        for account_id in ids
    }


NAME_STATUS = computed("name_check", "Name check", _name_status)


def _account_shown(ctx: ListContext, account_id: UUID) -> Mapping[str, str]:
    """What an approval is of: the page carries it, and a change since it was
    shown refuses the press."""
    row = ctx.db.get(PayAccount, account_id)
    if row is None or row.tenant_id != ctx.tenant_id:
        return {}
    return {
        "number": str(row.number_changed_at),
        "name": row.account_name or "",
        "bank": row.bank_code or "",
    }


ACCOUNT_ACTIONS = (
    action(
        "check_name",
        T("payroll.action.check_name", "Check name"),
        "payroll.pay_account.approve",
        _own(_check_name),
        confirm=T("payroll.action.check_name.effect", "The bank is asked."),
    ),
    action(
        "approve_account",
        T("payroll.action.approve_account", "Approve account"),
        "payroll.pay_account.approve",
        _own(_approve_account),
        covers=_account_shown,
        confirm=T(
            "payroll.action.approve_account.effect",
            "Salary can be paid into this account.",
        ),
    ),
)


def _end_source(ctx: ListContext, source_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(ComponentSource, source_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id or row.ended_on is not None:
        raise ConflictError("This has an end already.", code="blocked")
    row.ended_on = date.fromisoformat(str(values["end_day"]))


def _use_source_again(
    ctx: ListContext, source_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(ComponentSource, source_id, with_for_update=True)
    if row is None or row.tenant_id != ctx.tenant_id or row.ended_on is None:
        raise ConflictError("This has not ended.", code="blocked")
    row.ended_on = None


SOURCE_ACTIONS = (
    action(
        "end",
        T("payroll.action.end_source", "End"),
        "payroll.component_source.change",
        _own(_end_source),
        ask=(_field("end_day", "Last day", "date"),),
    ),
    action(
        "use_again",
        T("payroll.action.use_again", "Use again"),
        "payroll.component_source.change",
        _own(_use_source_again),
        confirm=T("payroll.action.use_again.effect", "It is used again."),
    ),
)
LOAN_ACTIONS = (
    action(
        "repay",
        T("payroll.action.repay", "Record repayment"),
        "payroll.loan.pay",
        _own(_repay),
        ask=(
            _field("repaid", "Amount", "number", value_type="decimal"),
            _field("repaid_interest", "Interest", "number", value_type="decimal"),
            _field("reference", "Reference", max_length=200),
        ),
    ),
    action(
        "figures_right",
        T("payroll.action.figures_right", "Pension and tax set right"),
        "payroll.loan.change",
        _own(_figures_right),
        ask=(_field("how_set_right", "How they were set right", "textarea"),),
    ),
    action(
        "told_by_hand",
        T("payroll.action.told_by_hand", "Told by hand"),
        "payroll.loan.approve",
        _own(_told_by_hand),
        ask=(
            _field("told_on", "The day they were told", "date"),
            _field("told_how", "How they were told", "textarea", max_length=400),
        ),
    ),
    action(
        "take_back_told",
        T("payroll.action.take_back_told", "Take back: told by hand"),
        "payroll.loan.approve",
        _own(_take_back_told),
        ask=(_field("why", "Reason", "textarea", max_length=400),),
    ),
)
SLIP_ACTIONS = (
    action(
        "correct",
        T("payroll.action.correct", "Correct"),
        "payroll.run.propose",
        _own(run_form.correct),
        ask=run_form.CORRECT_ASK,
    ),
    action(
        "overpaid",
        T("payroll.action.overpaid", "Take back overpaid pay"),
        "payroll.loan.change",
        _own(_overpaid),
        ask=(
            _field("amount", "Amount", "number", value_type="decimal"),
            _field("gross", "Gross that was wrong", "number", value_type="decimal"),
            _field("months", "Payslips", "number", value_type="integer"),
            _field("first_day", "First taken", "date"),
            _field("why", "Reason", "textarea"),
            ActionField(
                "other_pay",
                T(
                    "payroll.field.other_pay",
                    "Not the pay a take-back of this month already asks for",
                ),
                "checkbox",
            ),
        ),
        shows=_overpaid_shows,
    ),
    action(
        "paid_by_hand",
        T("payroll.action.paid_by_hand", "Paid by hand, after leaving"),
        "payroll.run.pay",
        _own(_paid_by_hand),
        ask=(_field("reference", "Reference", max_length=200),),
        shows=_paid_by_hand_shows,
    ),
    action(
        "paid_by_hand_back",
        T("payroll.action.paid_by_hand_back", "Take back paid by hand"),
        "payroll.run.pay",
        _own(_paid_by_hand_back),
        ask=(_field("why", "Reason", "textarea"),),
    ),
)
PART_ACTIONS = (
    action(
        "split",
        T("payroll.action.split", "Pay in parts"),
        "payroll.run.pay",
        _own(_split),
        ask=(_field("split_amount", "Amount", "number", value_type="decimal"),),
    ),
    action(
        "hand",
        T("payroll.action.hand", "Paid by hand"),
        "payroll.run.pay",
        _own(_hand),
        ask=(
            _field("paid_from", "Bank account", "select", options=paid_from_choices),
            _field("paid_day", "Day paid", "date"),
            _field("reference", "Reference", max_length=200),
        ),
    ),
    action(
        "back",
        T("payroll.action.back", "Take back"),
        "payroll.run.pay",
        _own(_back),
        ask=(
            _field("came_back", "Day", "date"),
            _field("why", "Reason", "textarea"),
        ),
    ),
)
