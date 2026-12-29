"""A staff loan is made from its list: what it asks, what making it runs, and
the columns the loan list answers about the person."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

from dotmac_kernel import role_rights
from dotmac_kernel.dataset_query import computed
from dotmac_kernel.display import company_currency, company_day
from dotmac_kernel.doctype_resource import OwnDetail, OwnTable
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ActionField, ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.money import registered_currency
from dotmac_kernel.settings_resolver import resolve
from dotmac_kernel.waiting import MINE, MyTeam, WorkItem, WorkRows
from dotmac_kernel.web_surfaces import LocalizedText as T
from sqlalchemy import func, select

from dotmac_payroll import pay, service
from dotmac_payroll.records import Loan, LoanRepayment, Payslip
from dotmac_payroll.settings import OWN_LOAN_MONTHS, OWN_LOAN_MOST, OWN_LOAN_PERCENT

_REFUSALS = (
    service.PayrollNotFound,
    service.PayrollConflict,
    service.PayrollRuleViolation,
)


class _People:
    """The persons a loan or pay may be for, searched by name, so that nobody
    falls out of the list."""

    #: Drawn before a search; the rest are found by name.
    _FIRST = 50

    def _rows(
        self, ctx: ListContext, *where: Any, limit: int = _FIRST
    ) -> list[tuple[str, str]]:
        found = role_rights.employed_people(ctx.db, ctx.tenant_id)
        rows = ctx.db.execute(
            found.where(*where).order_by(Party.display_name, Party.id).limit(limit)
        )
        return [(str(row[0]), row[1]) for row in rows]

    def __call__(self, ctx: ListContext) -> list[tuple[str, str]]:
        return self._rows(ctx)

    def named(self, ctx: ListContext, values: Sequence[str]) -> list[tuple[str, str]]:
        wanted = []
        for value in values:
            try:
                wanted.append(UUID(value))
            except ValueError:
                continue
        return self._rows(ctx, Party.id.in_(wanted)) if wanted else []

    def find(self, ctx: ListContext, words: str) -> list[tuple[str, str]]:
        said = words.strip().lower()
        name = func.lower(Party.display_name)
        return self._rows(ctx, name.contains(said, autoescape=True))

    def more(self, ctx: ListContext) -> bool:
        return len(self._rows(ctx, limit=self._FIRST + 1)) > self._FIRST


_people = _People()


def _ways(ctx: ListContext) -> list[tuple[str, str]]:
    return [("none", "None"), ("flat", "Flat"), ("reducing", "On what is left")]


def _ask(name: str, label: str, kind: str = "text", **how: Any) -> ActionField:
    return ActionField(
        name, T(f"payroll.field.{name}", label), kind, required=True, **how
    )


ASK = (
    _ask("borrower", "Person", "select", options=_people),
    _ask("what_for", "For", max_length=200),
    _ask("pay_currency", "Currency", max_length=3),
    _ask("amount_lent", "Amount", "number", value_type="decimal"),
    _ask("interest_way", "Interest", "select", options=_ways),
    _ask("percent_a_year", "Percent a year", "number", value_type="decimal"),
    _ask("month_count", "Months", "number", value_type="integer"),
    _ask("first_due", "First taken", "date"),
)


def make(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    currency = registered_currency(str(values["pay_currency"]).strip().upper())
    if currency is None:
        raise ConflictError("Enter a currency code.", code="blocked")
    borrower = str(values["borrower"])
    if not _people.named(ctx, [borrower]):
        raise ConflictError("Choose a person.", code="blocked")
    try:
        row = pay.make_loan(
            ctx.db,
            tenant_id=ctx.tenant_id,
            actor=UUID(ctx.actor_id),
            employee_ref=borrower,
            purpose=str(values["what_for"]),
            currency=currency,
            principal=Decimal(str(values["amount_lent"])),
            interest=str(values["interest_way"]),
            yearly_percent=Decimal(str(values["percent_a_year"] or 0)),
            months=int(str(values["month_count"])),
            first_day=date.fromisoformat(str(values["first_due"])),
        )
    except (InvalidOperation, ValueError):
        raise ConflictError("Say the amount and the months.", code="blocked") from None
    except _REFUSALS as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    return row.id


def sends(ctx: ListContext) -> bool:
    """Whether a person of the staff may ask for a loan here."""
    return bool(resolve(ctx.db, OWN_LOAN_MOST, tenant_id=ctx.tenant_id)) and bool(
        _people.named(ctx, [ctx.actor_id])
    )


def from_own(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """The person's own request: a new loan like any other, which whoever
    approves loans approves and staff pay out. Terms are the company's."""
    db, tenant_id = ctx.db, ctx.tenant_id
    if not sends(ctx):
        raise ConflictError("Loans are not asked for here.", code="blocked")
    currency = registered_currency(company_currency(db, tenant_id))
    if currency is None:
        raise ConflictError("The company has no currency set.", code="blocked")
    # two requests at once would each be within the limit
    db.get(Party, UUID(ctx.actor_id), with_for_update=True)
    mine = db.scalars(
        select(Loan).where(
            Loan.tenant_id == tenant_id,
            Loan.employee_ref == ctx.actor_id,
            Loan.status != "dropped",
        )
    ).all()
    if any(loan.status == "draft" for loan in mine):
        raise ConflictError("A request of yours waits for its answer.", code="blocked")
    try:
        amount = Decimal(str(values["principal"]))
        months = int(str(values["months"]))
    except (KeyError, InvalidOperation, ValueError):
        raise ConflictError("Say the amount and the months.", code="blocked") from None
    most = int(resolve(db, OWN_LOAN_MOST, tenant_id=tenant_id))
    longest = int(resolve(db, OWN_LOAN_MONTHS, tenant_id=tenant_id))
    owing = sum((pay.owed(db, loan) for loan in mine), Decimal(0))
    if not amount.is_finite() or amount <= 0 or owing + amount > most:
        raise ConflictError(
            f"At most {most} may be owed, and you owe {owing:f}.", code="blocked"
        )
    if not 0 < months <= longest:
        raise ConflictError(f"At most {longest} instalments.", code="blocked")
    percent = Decimal(int(resolve(db, OWN_LOAN_PERCENT, tenant_id=tenant_id)))
    today = company_day(db, tenant_id, ctx.now)
    first_day = (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    if pay.last_day_set(db, tenant_id, ctx.actor_id):
        raise ConflictError("Your last day is set: ask payroll.", code="blocked")
    if not pay.takes_loans(db, tenant_id, ctx.actor_id, first_day, currency.code):
        raise ConflictError(
            "Your pay takes no loan instalments: ask payroll.", code="blocked"
        )
    try:
        row = pay.make_loan(
            db,
            tenant_id=tenant_id,
            actor=UUID(ctx.actor_id),
            employee_ref=ctx.actor_id,
            purpose=str(values.get("purpose") or ""),
            currency=currency,
            principal=amount,
            interest="reducing" if percent else "none",
            yearly_percent=percent,
            months=months,
            # the first instalment is taken from next month's pay
            first_day=first_day,
            loan_id=record_id,
        )
    except _REFUSALS as exc:
        raise ConflictError(str(exc), code="blocked") from exc
    return row.id


def own_loan(ctx: ListContext, record_id: UUID) -> OwnDetail:
    """What is left, and what each payslip took. Theirs already."""
    loan = ctx.db.get(Loan, record_id)
    if loan is None or loan.tenant_id != ctx.tenant_id:
        return OwnDetail()

    def money(value: Decimal) -> str:
        return f"{value:,.2f} {loan.currency_code}"

    taken = ctx.db.execute(
        select(
            LoanRepayment.principal,
            LoanRepayment.interest,
            LoanRepayment.recorded_at,
            Payslip.period_start,
            Payslip.period_end,
        )
        .outerjoin(
            Payslip,
            (Payslip.tenant_id == LoanRepayment.tenant_id)
            & (Payslip.id == LoanRepayment.payslip_id),
        )
        .where(
            LoanRepayment.tenant_id == ctx.tenant_id,
            LoanRepayment.loan_id == loan.id,
        )
        .order_by(LoanRepayment.recorded_at, LoanRepayment.id)
    ).all()
    left = Decimal(0) if loan.status == "dropped" else pay.owed(ctx.db, loan)
    rows = tuple(
        (
            f"Payslip {first} to {last}"
            if first
            else f"Paid {company_day(ctx.db, ctx.tenant_id, at):%Y-%m-%d}",
            money(principal + interest),
        )
        for principal, interest, at, first, last in taken
    )
    note = pay.told_by_hand_note(ctx.db, loan)
    told = (
        () if note is None else ((f"Told by hand on {note.day:%Y-%m-%d}", note.words),)
    )
    return OwnDetail(
        figures=(("Still to repay", money(left)), *told),
        tables=(OwnTable("Repaid", ("From", "Amount"), rows),),
    )


def _loans(db: Any, ids: Sequence[Any]) -> list[Loan]:
    return list(db.scalars(select(Loan).where(Loan.id.in_(ids))))


def _names(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    held: dict[Any, UUID] = {}
    loans = _loans(db, ids)
    for loan in loans:
        try:
            held[loan.id] = UUID(loan.employee_ref)
        except ValueError:
            continue
    names = dict(
        db.execute(
            select(Party.id, Party.display_name).where(Party.id.in_(set(held.values())))
        ).all()
    )
    return {loan.id: names.get(held.get(loan.id), loan.employee_ref) for loan in loans}


def _payee(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    rows = db.execute(
        select(Payslip.id, Payslip.employee_ref).where(Payslip.id.in_(ids))
    ).all()
    held: dict[Any, UUID] = {}
    for key, ref in rows:
        try:
            held[key] = UUID(ref)
        except ValueError:
            continue
    names = dict(
        db.execute(
            select(Party.id, Party.display_name).where(Party.id.in_(set(held.values())))
        ).all()
    )
    return {key: names.get(held.get(key), ref) for key, ref in rows}


PERSON = computed("person_name", "Name", _payee)


def _owed(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    return {loan.id: str(pay.owed(db, loan)) for loan in _loans(db, ids)}


def _left(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    """For a loan somebody left with: their last day."""
    loans = _loans(db, ids)
    if not loans:
        return {}
    days = {
        loan.id: day for loan, _, day in pay.open_leaver_loans(db, loans[0].tenant_id)
    }
    return {loan.id: str(days[loan.id]) if loan.id in days else "" for loan in loans}


def _missed(db: Any, scope: Any, ids: Sequence[Any], viewer: Any) -> dict[Any, str]:
    found = {loan.id: pay.missed_instalments(db, loan) for loan in _loans(db, ids)}
    return {key: str(count) if count else "" for key, count in found.items()}


def _not_payable(
    ctx: ListContext, view: str, holds: Callable[[Any], bool], team: MyTeam
) -> list[WorkItem]:
    """An approved loan no money may go out for: it would otherwise wait for
    ever without a word."""
    if view != MINE:
        return []
    loans = ctx.db.scalars(
        select(Loan).where(
            Loan.tenant_id == ctx.tenant_id,
            Loan.status == "approved",
            Loan.over_payslip_id.is_(None),
        )
    ).all()
    found = []
    for loan in loans:
        if why := pay.why_not_payable(ctx.db, ctx.tenant_id, loan):
            found.append(
                WorkItem(
                    source=NOT_PAYABLE.code,
                    record_id=str(loan.id),
                    title=f"{loan.purpose}: not paid out, {why}",
                    kind="Staff loan",
                    held=view,
                )
            )
    return found


NOT_PAYABLE = WorkRows(
    code="payroll.loans_not_payable",
    rows=_not_payable,
    model=Loan,
    right="payroll.loan.pay",
)


COLUMNS = (
    computed("person_name", "Name", _names),
    computed("still_owed", "Still owed", _owed),
    computed("left_on", "Left on", _left),
    computed("missed", "Instalments missed", _missed),
)
