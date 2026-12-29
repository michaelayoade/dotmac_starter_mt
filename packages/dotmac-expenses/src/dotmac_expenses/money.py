"""Advances, and paying what is owed: once, by hand or through the bank file.

A claim is owed by its liability; an advance use and a payment are settlements
of it, so what is still to pay is worked out in one place. An advance's balance
is what was paid out less its live uses, and it is ``settled`` at zero. Every
step here books and records in the caller's save; nothing commits.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any, Protocol
from uuid import UUID, uuid4

from dotmac_approvals import KernelPeople, lock_run
from dotmac_kernel.action_preview import confirm_worked
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.booking import Entry, Line
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.contributions import installed_datasets
from dotmac_kernel.datasets import DatasetQuery, Use, Viewer
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import STAFF, ListContext
from dotmac_kernel.models import Base, Tenant
from dotmac_kernel.module_choice import left_out_holding
from dotmac_kernel.money import Money, currency
from dotmac_kernel.person_now import holders
from dotmac_kernel.record_secrets import put_secret
from dotmac_numbering import (
    DeclaredSeries,
    SeriesConfiguration,
    declare_series,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_expenses import advance_approval, claim_received, claim_sending, steps
from dotmac_expenses.advance_approval import ADVANCE_APPROVE_PERMISSION
from dotmac_expenses.booking_claims import (
    OWNER,
    Settles,
    account_of,
    book,
    book_approved_claim,
    kept_rate,
    paying_rate,
    take_back_tax,
    the_ledger,
)
from dotmac_expenses.claim_records import ClaimReceived
from dotmac_expenses.consequences import (
    build_claim_liability_adjustment_consequence,
    build_claim_settlement_consequence,
)
from dotmac_expenses.contracts import (
    ClaimStatus,
    Conflict,
    InvalidCommand,
    InvalidLifecycle,
    NotFound,
    NotPermitted,
)
from dotmac_expenses.liability import (
    adjust_claim_liability,
    claim_liability_outstanding,
    record_claim_settlement,
    reverse_claim_acceptance,
    reverse_claim_settlement,
)
from dotmac_expenses.models import (
    AdvanceUse,
    CashAdvance,
    ClaimLiability,
    ClaimLiabilityAdjustment,
    ClaimLiabilityLine,
    ClaimLiabilitySettlement,
    ClaimSettlementReversal,
    ExpenseClaim,
    PaidBy,
    PayeeAccount,
)
from dotmac_expenses.money_settings import ADVANCE_ACCOUNT
from dotmac_expenses.service import _claim, _next_number, withdraw_claim_approval

CLAIM_SOURCE = "expenses.claim_liability"
ADVANCE_SOURCE = "expenses.cash_advance"
REPAID_SOURCE = "expenses.advance_use"
PAY_PERMISSION = "expenses.payments.record"
ADVANCE_SERIES = SeriesConfiguration(
    series_code="expense.advance",
    prefix="ADV",
    include_year=True,
    reset_policy="yearly",
)
declare_series(
    lambda db, scope: (
        [DeclaredSeries("Cash advances", default=ADVANCE_SERIES)]
        if isinstance(scope, TenantScope)
        else []
    )
)


class PaidOnce(Protocol):
    """The bank's one record of who has been paid (``dotmac_banking``)."""

    @property
    def writes(self) -> tuple[type[Base], ...]:
        """The models it writes, for a press that is shown before it is done."""

    def claim(self, ctx: ListContext, kind: str, source_id: UUID, ref: str) -> None: ...
    def paid_out(
        self,
        ctx: ListContext,
        kind: str,
        source_id: UUID,
        *,
        day: date,
        amount: Money,
        ledger_account: str,
        reference: str,
        words: str,
        bank_account: str,
    ) -> None:
        """Paid by hand: what left which account, so a bank line can be matched."""
        ...

    def received(
        self,
        ctx: ListContext,
        kind: str,
        source_id: UUID,
        *,
        day: date,
        amount: Decimal,
        currency_code: str,
        ledger_account: UUID,
        reference: str,
        words: str,
        bank_account: str,
    ) -> None:
        """Money that came in by hand, so a bank line can be matched."""
        ...

    def release(
        self,
        ctx: ListContext,
        kind: str,
        source_id: UUID,
        reason: str,
        day: date,
        left: bool | None,
    ) -> None: ...
    def left_choices(
        self,
        db: Session,
        tenant_id: UUID,
        kind: str,
        source_id: UUID,
        coming_in: bool = False,
    ) -> Sequence[Any]:
        """ "Did the money leave the bank?", the proposed answer first. Empty:
        nothing was noted at the bank."""
        ...

    def accounts_to_choose(self, db: Session, tenant_id: UUID) -> Sequence[Any]:
        """The bank accounts that share a ledger account."""
        ...

    def standing(
        self, db: Session, tenant_id: UUID, kind: str, source_id: UUID
    ) -> Any: ...


#: None where no bank file is composed: then money is only paid by hand.
_paid_once: PaidOnce | None = None


def paid_once_writes() -> tuple[type[Base], ...]:
    return () if _paid_once is None else _paid_once.writes


def left_question(
    db: Session, tenant_id: UUID, kind: str, source_id: UUID
) -> Sequence[Any]:
    if _paid_once is None:
        return ()
    return _paid_once.left_choices(db, tenant_id, kind, source_id)


def reached_question(db: Session, tenant_id: UUID, use_id: UUID) -> Sequence[Any]:
    if _paid_once is None:
        return ()
    return _paid_once.left_choices(db, tenant_id, REPAID_SOURCE, use_id, True)


def bank_accounts_to_choose(db: Session, tenant_id: UUID) -> Sequence[Any]:
    return () if _paid_once is None else _paid_once.accounts_to_choose(db, tenant_id)


def _asked_left(
    ctx: ListContext, kind: str, source_id: UUID, said: bool | None
) -> None:
    if said is None and left_question(ctx.db, ctx.tenant_id, kind, source_id):
        raise InvalidCommand("Say whether the money left the bank.")


def use_paid_once(record: PaidOnce | None) -> None:
    global _paid_once
    _paid_once = record


#: ``(db, tenant_id, person_id, what, number, key)``
PaidNotice = Callable[[Session, UUID, UUID, str, str, str], None]
_paid_notice: PaidNotice | None = None


_TWICE_TOLD: list[Callable[[Session, UUID, CashAdvance], None]] = []


def use_paid_twice_notice(tell: Callable[[Session, UUID, CashAdvance], None]) -> None:
    _TWICE_TOLD[:] = [tell]


def use_paid_notice(tell: PaidNotice | None) -> None:
    global _paid_notice
    _paid_notice = tell


TakenBackNotice = Callable[[Session, UUID, ExpenseClaim, str], None]
_taken_back_notice: TakenBackNotice | None = None


def use_taken_back_notice(tell: TakenBackNotice | None) -> None:
    global _taken_back_notice
    _taken_back_notice = tell


def _told_taken_back(ctx: ListContext, claim: ExpenseClaim, why: str) -> ExpenseClaim:
    """The claimant hears it with the reason, unless they did it themselves."""
    ctx.db.flush()
    # D-1925: paid there, what the books no longer hold is owed back
    claim_received.note_unrecorded(ctx.db, ctx.tenant_id, claim.id)
    if _taken_back_notice and ctx.actor_id != str(claim.claimant_party_id):
        _taken_back_notice(ctx.db, ctx.tenant_id, claim, why)
    return claim


def _person(ctx: ListContext) -> UUID:
    """The signed-in person asking, never a name the caller passes."""
    person: Any = signed_in_person(ctx.db)
    if person is None or str(person.id) != ctx.actor_id:
        raise NotPermitted("sign in to do this")
    return UUID(ctx.actor_id)


def _allowed(ctx: ListContext, permission: str) -> UUID:
    actor = _person(ctx)
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    person: Any = signed_in_person(ctx.db)
    if tenant is None or not authorize_party(
        ctx.db, tenant=tenant, party=person, code=permission
    ):
        raise NotPermitted("you do not have the right to do this")
    return actor


def _next_advance_number(ctx: ListContext, record_id: UUID, on: date) -> str:
    return _next_number(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        series=ADVANCE_SERIES,
        record_id=record_id,
        on=on,
    )


def _money(amount: Decimal, code: str) -> Money:
    value = Money.of(amount, currency(code))
    if value.amount != amount or amount <= 0:
        raise InvalidCommand("an amount is above zero, at the currency's scale")
    return value


def _reason(value: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        raise InvalidCommand("say why")
    return cleaned[:4000]


def _advance(ctx: ListContext, advance_id: UUID) -> CashAdvance:
    row = ctx.db.scalar(
        select(CashAdvance)
        .where(CashAdvance.tenant_id == ctx.tenant_id, CashAdvance.id == advance_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise NotFound("cash advance not found")
    return row


def _liability(ctx: ListContext, liability_id: UUID) -> ClaimLiability:
    row = ctx.db.scalar(
        select(ClaimLiability)
        .where(
            ClaimLiability.tenant_id == ctx.tenant_id,
            ClaimLiability.id == liability_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise NotFound("claim liability not found")
    return row


def liability_of(db: Session, tenant_id: UUID, claim_id: UUID) -> ClaimLiability:
    row = db.scalar(
        select(ClaimLiability).where(
            ClaimLiability.tenant_id == tenant_id,
            ClaimLiability.claim_id == claim_id,
        )
    )
    if row is None:
        raise InvalidLifecycle("this claim is not in the books")
    return row


def _bank_can_be_read(db: Session) -> None:
    """Released without Banking although the database keeps it: what is in a
    bank file can't be read, so nothing is paid by hand (D-1970)."""
    if _paid_once is None and left_out_holding(db, "banking"):
        raise Conflict("Banking can't be read: a bank file may be out.")


def _not_in_bank_file(ctx: ListContext, kind: str, source_id: UUID) -> None:
    _bank_can_be_read(ctx.db)
    if _paid_once is None:
        return
    if _paid_once.standing(ctx.db, ctx.tenant_id, kind, source_id) is not None:
        raise Conflict("this is already in a bank file or paid")


def _simple_entry(
    day: date,
    code: str,
    debit: UUID,
    credit: UUID,
    amount: Decimal,
    rate: Decimal | None,
    pays_off: tuple[str, str, UUID] | None = None,
) -> Entry:
    return Entry(
        rate=rate,
        day=day,
        currency=code,
        lines=(
            Line(debit, debit=amount),
            Line(credit, credit=amount, settles=pays_off),
        ),
    )


def _book_simple(ctx: ListContext, kind: str, document_id: UUID, entry: Entry) -> None:
    the_ledger().book(
        ctx.db,
        tenant_id=ctx.tenant_id,
        owner=OWNER,
        kind=kind,
        document_id=document_id,
        entry=entry,
        actor_id=ctx.actor_id,
    )


def _unbook(
    ctx: ListContext, kind: str, document_id: UUID, day: date, reason: str
) -> None:
    the_ledger().reverse(
        ctx.db,
        tenant_id=ctx.tenant_id,
        owner=OWNER,
        kind=kind,
        document_id=document_id,
        day=day,
        reason=reason,
        actor_id=ctx.actor_id,
    )


def book_claim(ctx: ListContext, claim_id: UUID) -> ClaimLiability:
    """Put an approved claim in the books where its approval did not (decided
    outside the approval chain, or before the accounts were set). Once."""
    _allowed(ctx, PAY_PERMISSION)
    claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=claim_id, lock=True)
    if why := claim_sending.why_closed_here(ctx.db, ctx.tenant_id, claim.id):
        raise InvalidLifecycle(why)
    if why := claim_received.why_ended(ctx.db, ctx.tenant_id, claim.id):
        raise InvalidLifecycle(why)
    made: list[ClaimLiability | None] = []

    def booking() -> None:
        ctx.db.expire(claim)  # the command's lock left its lines unreadable
        made.append(
            book_approved_claim(
                ctx.db,
                tenant_id=ctx.tenant_id,
                claim=claim,
                actor=ctx.actor_id,
                at=ctx.now,
            )
        )

    steps.run(ctx.db, ctx.tenant_id, [steps.kept(claim, PAY_PERMISSION)], then=booking)
    row = made[0] if made else None
    if row is None:
        raise InvalidLifecycle("there is nothing to book here")
    return row


# --- categories and payees -----------------------------------------------------------


def set_payee(
    ctx: ListContext,
    *,
    document_id: UUID,
    bank_code: str,
    account_name: str,
    account_number: str,
) -> PayeeAccount:
    """Where one claim or advance is paid to: by its own person, while a draft."""
    number = account_number.strip()
    if not (bank_code.strip() and account_name.strip() and number.isdigit()):
        raise InvalidCommand("give the bank, the name and the account number")
    row = _payee_row(ctx, document_id)
    row.bank_code = bank_code.strip()
    row.account_name = account_name.strip()
    put_secret(row, "account_secret_sealed", number)
    ctx.db.flush()
    return row


def set_payee_part(ctx: ListContext, document_id: UUID, part: str, value: str) -> None:
    """One of the three, as one's own page gives them. The bank file takes
    nothing until all three are there."""
    text = value.strip()
    if not text or (part == "payee_number" and not text.isdigit()):
        raise InvalidCommand("give the bank, the name and the account number")
    row = _payee_row(ctx, document_id)
    if part == "payee_bank":
        row.bank_code = text[:40]
    elif part == "payee_account_name":
        row.account_name = text[:160]
    else:
        put_secret(row, "account_secret_sealed", text)
    ctx.db.flush()


def _payee_row(ctx: ListContext, document_id: UUID) -> PayeeAccount:
    """The row to write, once the document is the person's own and a draft. A
    claim made from another application's is handed in at once: there the
    person names the account once, any time until it is paid (D-1487)."""
    actor = _person(ctx)
    document: Any = ctx.db.scalar(
        select(ExpenseClaim)
        .where(ExpenseClaim.tenant_id == ctx.tenant_id, ExpenseClaim.id == document_id)
        .with_for_update()
    )
    owner = document.claimant_party_id if document is not None else None
    if document is None:
        document = _advance(ctx, document_id)
        owner = document.person_party_id
    if actor != owner:
        raise NotPermitted("only the person paid may say where")
    if claim_received.of_claim(ctx.db, ctx.tenant_id, document_id) is not None:
        liability = ctx.db.scalar(
            select(ClaimLiability).where(
                ClaimLiability.tenant_id == ctx.tenant_id,
                ClaimLiability.claim_id == document_id,
            )
        )
        if (
            str(document.status) not in ("draft", "submitted", "approved")
            or (liability is not None and liability.status == "settled")
            or claim_received.payee_named(ctx.db, ctx.tenant_id, document_id)
        ):
            raise InvalidLifecycle("the account of this claim is fixed")
    elif str(document.status) != "draft":
        raise InvalidLifecycle("the account is fixed once submitted")
    row = payee_of(ctx.db, ctx.tenant_id, document_id)
    if row is None:
        row = PayeeAccount(
            id=uuid4(),
            tenant_id=ctx.tenant_id,
            document_id=document_id,
            bank_code="",
            account_name="",
        )
        ctx.db.add(row)
    return row


def payee_of(db: Session, tenant_id: UUID, document_id: UUID) -> PayeeAccount | None:
    return db.scalar(
        select(PayeeAccount).where(
            PayeeAccount.tenant_id == tenant_id,
            PayeeAccount.document_id == document_id,
        )
    )


# --- cash advances -------------------------------------------------------------------


def advance_left(db: Session, tenant_id: UUID, advance: CashAdvance) -> Decimal:
    """Paid out less the live uses; zero before it is paid out."""
    if advance.status not in ("paid_out", "settled"):
        return Decimal(0)
    used = db.scalars(
        select(AdvanceUse.amount).where(
            AdvanceUse.tenant_id == tenant_id,
            AdvanceUse.advance_id == advance.id,
            AdvanceUse.undone_on.is_(None),
        )
    )
    return (advance.approved_amount or Decimal(0)) - sum(used, Decimal(0))


def _settled_or_not(
    ctx: ListContext,
    advance: CashAdvance,
    later: list[steps.Step] | None = None,
    then: Callable[[], None] | None = None,
) -> None:
    """Used up or not, after a use changed. ``later`` collects the step for the
    press's one command; without it the press is made here, with its entries
    (``then``)."""
    ctx.db.flush()
    used_up = advance_left(ctx.db, ctx.tenant_id, advance) == 0
    end = "settled" if used_up else "paid_out"
    # a person settles their own with what they may hand in with
    own = ctx.actor_id == str(advance.person_party_id)
    right = "expenses.claims.submit" if own else PAY_PERMISSION
    if advance.status == end:
        step = steps.kept(
            advance, right, own=(ExpenseClaim, "use_advance") if own else None
        )
        if later is None and then is not None:
            steps.run(ctx.db, ctx.tenant_id, [step], then=then)
        return
    step = steps.Step(
        advance,
        end,
        "advance_settled" if used_up else "advance_reopened",
        right if used_up else PAY_PERMISSION,
        own=(ExpenseClaim, "use_advance") if used_up and own else None,
    )
    if later is None:
        steps.run(ctx.db, ctx.tenant_id, [step], then=then)
    else:
        later.append(step)


def _all(entries: Sequence[Callable[[], None]]) -> Callable[[], None]:
    def booking() -> None:
        for entry in entries:
            entry()

    return booking


def request_advance(
    ctx: ListContext,
    *,
    person_party_id: UUID,
    purpose: str,
    amount: Decimal,
    currency_code: str,
    record_id: UUID | None = None,
) -> CashAdvance:
    actor = _person(ctx)
    if person_party_id != actor:
        _allowed(ctx, PAY_PERMISSION)
    claim_sending.not_here(ctx.db, ctx.tenant_id, "ask for an advance")
    _money(amount, currency_code)
    record_id = record_id or uuid4()
    row = CashAdvance(
        id=record_id,
        tenant_id=ctx.tenant_id,
        reference=_next_number(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            series=ADVANCE_SERIES,
            record_id=record_id,
            on=company_day(ctx.db, ctx.tenant_id, ctx.now),
        ),
        person_party_id=person_party_id,
        requested_by_id=actor,
        purpose=_reason(purpose)[:500],
        requested_on=company_day(ctx.db, ctx.tenant_id, ctx.now),
        currency_code=currency_code,
        amount=amount,
        status="draft",
    )
    ctx.db.add(row)
    ctx.db.flush()
    return row


def change_advance_amount(
    ctx: ListContext, advance_id: UUID, amount: Decimal
) -> CashAdvance:
    """Correct a draft, for example one sent back. Nothing of it is approved or
    paid; handing it in asks from the start, about the new amount."""
    actor = _person(ctx)
    row = _advance(ctx, advance_id)
    if actor not in (row.person_party_id, row.requested_by_id):
        raise NotPermitted("only its own person changes an advance")
    if row.status != "draft":
        raise InvalidLifecycle("only a draft advance is changed")
    if row.kind != "advance":
        raise InvalidLifecycle(
            "a private debt is what was spent: cancel it if the amount is wrong"
        )
    _money(amount, row.currency_code)
    row.amount = amount
    row.approved_amount = row.lowered_reason = None
    ctx.db.flush()
    return row


def submit_advance(
    ctx: ListContext,
    advance_id: UUID,
    chosen_people: Mapping[str, UUID] | None = None,
) -> CashAdvance:
    """Start the organisation's approval of it; its votes are given there."""
    actor = _person(ctx)
    return advance_approval.submit(
        ctx.db,
        tenant_id=ctx.tenant_id,
        advance_id=advance_id,
        actor=actor,
        people=KernelPeople(ctx.db, ctx.tenant_id),
        chosen_people=chosen_people,
    )


def cancel_advance(ctx: ListContext, advance_id: UUID, reason: str) -> CashAdvance:
    actor = _person(ctx)
    # the approval's run is locked before the advance, in the order of a vote
    run_id = ctx.db.scalar(
        select(CashAdvance.approval_run_id).where(
            CashAdvance.tenant_id == ctx.tenant_id,
            CashAdvance.id == advance_id,
            CashAdvance.status == "submitted",
        )
    )
    if run_id is not None:
        lock_run(ctx.db, tenant_id=ctx.tenant_id, run_id=run_id)
    row = _advance(ctx, advance_id)
    if actor not in (row.person_party_id, row.requested_by_id):
        _allowed(ctx, ADVANCE_APPROVE_PERMISSION)
    if row.status not in ("draft", "submitted", "approved"):
        raise InvalidLifecycle("paid money is taken back, not cancelled")
    _not_in_bank_file(ctx, ADVANCE_SOURCE, row.id)
    if row.status == "submitted":
        advance_approval.withdraw(
            ctx.db,
            tenant_id=ctx.tenant_id,
            advance_id=row.id,
            actor=actor,
            reason=_reason(reason),
        )
    theirs = actor in (row.person_party_id, row.requested_by_id)
    freed: list[steps.Step] = []
    if row.kind == "private_card":
        from dotmac_expenses.cards import release_advance

        freed = release_advance(ctx.db, row)
    steps.run(
        ctx.db,
        ctx.tenant_id,
        [
            steps.Step(
                row,
                "cancelled",
                "advance_cancelled",
                "expenses.claims.submit" if theirs else ADVANCE_APPROVE_PERMISSION,
                {"decision_reason": _reason(reason)},
            ),
            *freed,
        ],
    )
    return row


#: The ledger's accounts, read by their code: accounting is never imported.
_ACCOUNTS = "accounting.account"


def accounts_dataset() -> Any:
    return next((d for d in installed_datasets() if d.code == _ACCOUNTS), None)


def listed_accounts(
    db: Session, tenant_id: UUID, viewer: Viewer, *, cash: bool
) -> list[tuple[str, str]]:
    """``(id, name)`` of the active accounts, only those that count as cash
    when ``cash``."""
    dataset = accounts_dataset()
    if dataset is None:
        return []
    filters = {"is_active": "true", **({"is_cash": "true"} if cash else {})}
    found: list[tuple[str, str]] = []
    after = None
    while True:
        page = dataset.reader.page(
            db,
            TenantScope(tenant_id),
            DatasetQuery(
                viewer,
                ("id", "code", "name"),
                filters,
                after,
                500,
                road=Use.FILE,
            ),
        )
        found += [(str(r["id"]), f"{r['code']} {r['name']}") for r in page.rows]
        if page.next is None or len(found) >= 5000:
            return found
        after = page.next


def _money_account(ctx: ListContext, account_id: UUID) -> str:
    """Money leaves and comes back only through an active account that counts
    as cash or bank. It is a fact of the account, so it is asked whoever pays;
    with no ledger to ask, nothing is paid."""
    viewer = Viewer(UUID(ctx.actor_id), lambda _: True, STAFF, system=True)
    found = listed_accounts(ctx.db, ctx.tenant_id, viewer, cash=True)
    names = dict(found)
    if str(account_id) not in names:
        raise InvalidCommand("choose a cash or bank account")
    return names[str(account_id)]


def _pay_out(
    ctx: ListContext,
    row: CashAdvance,
    from_account: UUID,
    day: date,
    reference: str,
    *,
    by_bank: bool = False,
) -> tuple[steps.Step, Callable[[], None]]:
    """The step that says an advance was paid, and its entry. By hand both are
    done here; the bank runs them with its line (``by_bank``)."""
    if row.kind != "advance":
        raise InvalidLifecycle("private card spending is owed back, never paid out")
    if row.status != "approved":
        raise InvalidLifecycle("only an approved advance is paid out, once")
    to_account = account_of(ctx.db, ctx.tenant_id, ADVANCE_ACCOUNT)
    payment_id = uuid4()
    step = steps.Step(
        row,
        "paid_out",
        "advance_paid_out",
        PAY_PERMISSION,
        {
            "payment_id": payment_id,
            "paid_on": day,
            "paid_reference": _reason(reference)[:160],
            "paid_from_account_id": from_account,
        },
    )
    row.rate = None  # booked anew, at the day it is paid
    entry = _simple_entry(
        day,
        row.currency_code,
        to_account,
        from_account,
        row.approved_amount or Decimal(0),
        kept_rate(ctx.db, ctx.tenant_id, row, day, ctx.actor_id),
    )

    def booking() -> None:
        _book_simple(ctx, "advance", payment_id, entry)

    if not by_bank:
        steps.run(ctx.db, ctx.tenant_id, [step], then=booking)
    if _paid_notice is not None:
        _paid_notice(
            ctx.db,
            ctx.tenant_id,
            row.person_party_id,
            "Your advance",
            row.reference,
            str(payment_id),
        )
    return step, booking


def pay_advance_by_hand(
    ctx: ListContext,
    advance_id: UUID,
    *,
    from_account_id: UUID,
    day: date,
    reference: str,
    bank_account: str = "",
) -> CashAdvance:
    _allowed(ctx, PAY_PERMISSION)
    row = _advance(ctx, advance_id)
    _money_account(ctx, from_account_id)
    _bank_can_be_read(ctx.db)
    if _paid_once is not None:
        _paid_once.claim(ctx, ADVANCE_SOURCE, row.id, reference)
    _pay_out(ctx, row, from_account_id, day, reference)
    if _paid_once is not None:
        _paid_once.paid_out(
            ctx,
            ADVANCE_SOURCE,
            row.id,
            day=day,
            amount=_money(row.approved_amount, row.currency_code),
            ledger_account=str(from_account_id),
            reference=reference,
            words=f"Cash advance {row.reference}",
            bank_account=bank_account,
        )
    return row


def undo_advance_payment(
    ctx: ListContext,
    advance_id: UUID,
    *,
    reason: str,
    day: date,
    left: bool | None = None,
) -> CashAdvance:
    """The bank sent it back, or it was noted by mistake. Undo its uses first.
    A debt paid twice ends cancelled: never "approved", or a bank file would
    pay it."""
    _allowed(ctx, PAY_PERMISSION)
    # the received claim before the advance, as recording it locks them
    received = claim_received.lock_of_debt(ctx.db, ctx.tenant_id, advance_id)
    row = _advance(ctx, advance_id)
    why = _reason(reason)
    gone = row.kind == "paid_twice"
    if row.kind != "advance" and not gone:
        raise InvalidLifecycle(
            "this was never paid out: on the card line say it was not private"
        )
    if row.status != "paid_out" or row.payment_id is None:
        raise InvalidLifecycle("only a paid, unused advance is taken back")
    if advance_left(ctx.db, ctx.tenant_id, row) != row.approved_amount:
        raise InvalidLifecycle("undo the advance's uses first")
    paid = row.payment_id
    _asked_left(ctx, ADVANCE_SOURCE, row.id, left)
    if _paid_once is not None:
        _paid_once.release(ctx, ADVANCE_SOURCE, row.id, why, day, left)
    steps.run(
        ctx.db,
        ctx.tenant_id,
        [
            steps.Step(
                row,
                "cancelled" if gone else "approved",
                "advance_payment_taken_back",
                PAY_PERMISSION,
                {
                    "payment_id": None,
                    "paid_on": None,
                    "paid_reference": None,
                    "paid_from_account_id": None,
                    **({"decision_reason": why} if gone else {}),
                },
            )
        ],
        then=lambda: _unbook(ctx, "advance", paid, day, why),
    )
    if received is not None:
        ctx.db.flush()
        claim_received.note_unrecorded(ctx.db, ctx.tenant_id, received.claim_id)
    return row


def paid_above_facts(
    ctx: ListContext, received_id: UUID, from_account_id: UUID
) -> tuple[UUID, ClaimReceived, ExpenseClaim, CashAdvance | None, Decimal, str]:
    """What recording it asks and finds, under its locks and writing nothing:
    who records, the received claim, ours, a debt taken back before, what is
    owed back and the name of the account it left."""
    actor = _allowed(ctx, PAY_PERMISSION)
    received = claim_received.lock_paid_there(ctx.db, ctx.tenant_id, received_id)
    if received is None or received.claim_id is None:
        raise InvalidLifecycle("nothing paid there is waiting to be recorded")
    claim = _claim(
        ctx.db, tenant_id=ctx.tenant_id, claim_id=received.claim_id, lock=True
    )
    if claim.status not in (
        ClaimStatus.APPROVED,
        ClaimStatus.REJECTED,
        ClaimStatus.APPROVAL_WITHDRAWN,
    ):
        raise InvalidLifecycle("approve or reject the claim first")
    person = claim.claimant_party_id
    if actor == person and any(
        x.id != person for x in holders(ctx.db, ctx.tenant_id, PAY_PERMISSION)
    ):
        raise NotPermitted("this is your own claim: somebody else records it")
    record_id = claim_received.debt_id(received.id)
    row = ctx.db.get(
        CashAdvance, record_id, with_for_update=True, populate_existing=True
    )
    if row is not None and row.status != "cancelled":
        left = claim_received.left_over(ctx.db, received, claim, row)
        raise Conflict(left or "it is recorded already")
    amount = claim_received.unrecorded(ctx.db, received, claim)
    if amount <= 0:
        raise InvalidLifecycle("nothing was paid above what is approved")
    _money(amount, received.currency_code)
    account = _money_account(ctx, from_account_id)
    return actor, received, claim, row, amount, account


def record_paid_above(
    ctx: ListContext,
    received_id: UUID,
    *,
    from_account_id: UUID,
    day: date,
    reference: str,
    bank_account: str = "",
) -> CashAdvance:
    """Money paid in another application above what is approved here (D-1925):
    owed back, as an advance already paid out, all of it. One entry, Dr advances
    to staff, Cr the account it left. Once per received claim."""
    actor, received, claim, row, amount, _ = paid_above_facts(
        ctx, received_id, from_account_id
    )
    confirm_worked()
    person = claim.claimant_party_id
    record_id = claim_received.debt_id(received.id)
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if row is None:
        row = CashAdvance(
            id=record_id,
            tenant_id=ctx.tenant_id,
            reference=_next_advance_number(ctx, record_id, today),
            person_party_id=person,
            requested_by_id=actor,
            kind="paid_twice",
            purpose=(
                f"Paid twice: claim {received.number} from {received.application}"
            )[:500],
            requested_on=today,
            currency_code=received.currency_code,
            amount=amount,
            status="draft",
        )
        ctx.db.add(row)
    else:
        row.approved_amount = None  # never more than the amount
        row.amount = amount
    ctx.db.flush()
    if _paid_once is not None:
        _paid_once.claim(ctx, ADVANCE_SOURCE, row.id, reference)
    to_account = account_of(ctx.db, ctx.tenant_id, ADVANCE_ACCOUNT)
    payment_id = uuid4()
    step = steps.Step(
        row,
        "paid_out",
        "advance_paid_out",
        PAY_PERMISSION,
        {
            "approved_amount": amount,
            "payment_id": payment_id,
            "paid_on": day,
            "paid_reference": _reason(reference)[:160],
            "paid_from_account_id": from_account_id,
            "decision_reason": None,
        },
    )
    row.rate = None  # booked anew, at the day it was paid
    entry = _simple_entry(
        day,
        row.currency_code,
        to_account,
        from_account_id,
        amount,
        kept_rate(ctx.db, ctx.tenant_id, row, day, ctx.actor_id),
    )
    steps.run(
        ctx.db,
        ctx.tenant_id,
        [step],
        then=lambda: _book_simple(ctx, "advance", payment_id, entry),
    )
    if _paid_once is not None:
        _paid_once.paid_out(
            ctx,
            ADVANCE_SOURCE,
            row.id,
            day=day,
            amount=_money(amount, row.currency_code),
            ledger_account=str(from_account_id),
            reference=reference,
            words=f"Paid twice {row.reference}",
            bank_account=bank_account,
        )
    received.waits = None
    ctx.db.flush()
    for tell in _TWICE_TOLD:
        tell(ctx.db, ctx.tenant_id, row)
    return row


def use_advance(
    ctx: ListContext, advance_id: UUID, claim_id: UUID, amount: Decimal | None = None
) -> AdvanceUse:
    """Settle an approved claim out of an advance: at most what is left of the
    one and still owed on the other, under a lock on both."""
    actor = _person(ctx)
    liability_id = liability_of(ctx.db, ctx.tenant_id, claim_id).id
    advance = _advance(ctx, advance_id)
    liability = _liability(ctx, liability_id)
    # D-1925: setting a debt paid twice off moves no money
    if why := (
        claim_received.why_ended(ctx.db, ctx.tenant_id, claim_id)
        or claim_received.why_paid_there(ctx.db, ctx.tenant_id, claim_id)
        or (
            ""
            if advance.kind == "paid_twice"
            else claim_received.why_not_paid_twice(ctx.db, ctx.tenant_id, claim_id)
        )
    ):
        raise InvalidLifecycle(why)
    if actor != advance.person_party_id:
        _allowed(ctx, PAY_PERMISSION)
    if advance.person_party_id != liability.claimant_party_id:
        raise InvalidCommand("the advance and the claim are of different people")
    if advance.currency_code != liability.currency_code:
        raise InvalidCommand("the advance and the claim are in different currencies")
    if ctx.db.scalar(
        select(AdvanceUse.id).where(
            AdvanceUse.tenant_id == ctx.tenant_id,
            AdvanceUse.advance_id == advance.id,
            AdvanceUse.liability_id == liability.id,
            AdvanceUse.undone_on.is_(None),
        )
    ):
        raise Conflict("this advance already stands against this claim")
    most = min(
        advance_left(ctx.db, ctx.tenant_id, advance),
        claim_liability_outstanding(liability),
    )
    value = most if amount is None else amount
    if value <= 0 or value > most:
        raise InvalidCommand("more than is left of the advance or owed on the claim")
    _not_in_bank_file(ctx, CLAIM_SOURCE, liability.id)
    use_id = uuid4()
    day = company_day(ctx.db, ctx.tenant_id, ctx.now)
    advances = account_of(ctx.db, ctx.tenant_id, ADVANCE_ACCOUNT)
    kept_rate(ctx.db, ctx.tenant_id, advance, day, ctx.actor_id)
    settlement, booking = _settle(
        ctx,
        liability,
        value,
        reference=f"advance:{use_id}",
        day=day,
        kind="advance_use",
        from_account=advances,
        also_settles={str(advances): (OWNER, "advance", advance.payment_id)},
    )
    row = AdvanceUse(
        id=use_id,
        tenant_id=ctx.tenant_id,
        advance_id=advance.id,
        liability_id=liability.id,
        settlement_id=settlement.id,
        amount=value,
        used_on=day,
        reference=advance.reference,
        recorded_by=ctx.actor_id,
    )
    ctx.db.add(row)
    _settled_or_not(ctx, advance, then=booking)
    return row


def repay_advance(
    ctx: ListContext,
    advance_id: UUID,
    *,
    amount: Decimal,
    into_account_id: UUID,
    day: date,
    reference: str,
    bank_account: str = "",
) -> AdvanceUse:
    """The rest comes back."""
    _allowed(ctx, PAY_PERMISSION)
    advance = _advance(ctx, advance_id)
    _money_account(ctx, into_account_id)
    _money(amount, advance.currency_code)
    if amount > advance_left(ctx.db, ctx.tenant_id, advance):
        raise InvalidCommand("more than is left of the advance")
    row = AdvanceUse(
        id=uuid4(),
        tenant_id=ctx.tenant_id,
        advance_id=advance.id,
        amount=amount,
        used_on=day,
        reference=_reason(reference)[:160],
        recorded_by=ctx.actor_id,
    )
    ctx.db.add(row)
    ctx.db.flush()
    kept_rate(ctx.db, ctx.tenant_id, advance, day, ctx.actor_id)
    entry = _simple_entry(
        day,
        advance.currency_code,
        into_account_id,
        account_of(ctx.db, ctx.tenant_id, ADVANCE_ACCOUNT),
        amount,
        paying_rate(
            ctx.db,
            ctx.tenant_id,
            advance.currency_code,
            day,
            ctx.actor_id,
            ("cash_advance_repayment", row.id),
        ),
        pays_off=(OWNER, "advance", advance.payment_id),
    )
    _settled_or_not(
        ctx,
        advance,
        then=lambda: _book_simple(ctx, "advance_repayment", row.id, entry),
    )
    if _paid_once is not None:
        _paid_once.received(
            ctx,
            REPAID_SOURCE,
            row.id,
            day=day,
            amount=amount,
            currency_code=advance.currency_code,
            ledger_account=into_account_id,
            reference=row.reference,
            words=f"Cash advance {advance.reference} paid back",
            bank_account=bank_account,
        )
    return row


def undo_advance_use(
    ctx: ListContext,
    use_id: UUID,
    *,
    reason: str,
    day: date,
    reached: bool | None = None,
) -> AdvanceUse:
    """Counter-booked. A claim's payment is taken back before its advance."""
    _allowed(ctx, PAY_PERMISSION)
    moves: list[steps.Step] = []
    entries: list[Callable[[], None]] = []
    found = _undo_use(ctx, use_id, _reason(reason), day, moves, entries)
    advance = _advance(ctx, found.advance_id)
    steps.run(
        ctx.db,
        ctx.tenant_id,
        moves or [steps.kept(advance, PAY_PERMISSION)],
        then=_all(entries),
    )
    if found.settlement_id is None and _paid_once is not None:
        if reached is None and reached_question(ctx.db, ctx.tenant_id, found.id):
            raise InvalidCommand("Say whether the money reached the bank.")
        _paid_once.release(ctx, REPAID_SOURCE, found.id, reason, day, reached)
    return found


def _undo_use(
    ctx: ListContext,
    use_id: UUID,
    why: str,
    day: date,
    later: list[steps.Step],
    entries: list[Callable[[], None]],
) -> AdvanceUse:
    found = ctx.db.scalar(
        select(AdvanceUse).where(
            AdvanceUse.tenant_id == ctx.tenant_id, AdvanceUse.id == use_id
        )
    )
    if found is None:
        raise NotFound("advance use not found")
    advance = _advance(ctx, found.advance_id)
    ctx.db.refresh(found)
    if found.undone_on is not None:
        raise InvalidLifecycle("already undone")
    if found.settlement_id is None:
        entries.append(lambda: _unbook(ctx, "advance_repayment", found.id, day, why))
    else:
        assert found.liability_id is not None
        _not_in_bank_file(ctx, CLAIM_SOURCE, found.liability_id)
        entries.append(
            _unsettle(
                ctx,
                found.settlement_id,
                kind="advance_use",
                day=day,
                reason=why,
            )
        )
    found.undone_on = day
    found.undone_reason = why
    if found.card_line_id is not None:  # the card line waits again
        from dotmac_expenses.cards import reopen_repayment

        later.extend(reopen_repayment(ctx.db, ctx.tenant_id, found.card_line_id))
    _settled_or_not(ctx, advance, later)
    return found


# --- what a claim owes ---------------------------------------------------------------


def _claim_rate(ctx: ListContext, liability: ClaimLiability) -> Decimal | None:
    claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=liability.claim_id)
    return kept_rate(ctx.db, ctx.tenant_id, claim, claim.claim_date, ctx.actor_id)


def _settle(
    ctx: ListContext,
    liability: ClaimLiability,
    amount: Decimal,
    *,
    reference: str,
    day: date,
    kind: str,
    from_account: UUID,
    also_settles: Settles | None = None,
) -> tuple[ClaimLiabilitySettlement, Callable[[], None]]:
    """The payment on the claim, and its entry for the press's command."""
    if ctx.db.scalar(
        select(ClaimLiabilitySettlement.id).where(
            ClaimLiabilitySettlement.tenant_id == ctx.tenant_id,
            ClaimLiabilitySettlement.liability_id == liability.id,
            ClaimLiabilitySettlement.settlement_ref == reference[:240],
        )
    ):
        raise Conflict("this reference is already used on the claim; give a new one")
    row = record_claim_settlement(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        liability_id=liability.id,
        amount=_money(amount, liability.currency_code),
        settlement_ref=reference[:240],
        evidence_ref=reference[:240],
        value_date=day,
        recorded_by=ctx.actor_id,
        recorded_at=ctx.now,
        idempotency_key=f"settle:{liability.id}:{reference}"[:200],
        idempotency_expires_at=None,
    )
    consequence = build_claim_settlement_consequence(
        ctx.db,
        tenant_id=ctx.tenant_id,
        settlement_id=row.id,
        bank_account_ref=str(from_account),
    )

    # kept first, so that what is paid off has its rate
    _claim_rate(ctx, liability)
    rate = paying_rate(
        ctx.db,
        ctx.tenant_id,
        liability.currency_code,
        day,
        ctx.actor_id,
        ("expense_claim_payment", row.id),
    )
    paid_off = {
        liability.liability_account_ref: (OWNER, "claim", liability.id),
        **(also_settles or {}),
    }

    def booking() -> None:
        book(
            ctx.db,
            rate=rate,
            settles=paid_off,
            tenant_id=ctx.tenant_id,
            kind=kind,
            consequence=consequence,
            document_id=row.id,
            actor=ctx.actor_id,
            at=ctx.now,
            bank_account_ref=str(from_account),
        )

    if kind == "claim_payment" and _paid_notice is not None:
        claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=liability.claim_id)
        _paid_notice(
            ctx.db,
            ctx.tenant_id,
            liability.claimant_party_id,
            "Your claim",
            claim.reference,
            str(row.id),
        )
    return row, booking


def _unsettle(
    ctx: ListContext,
    settlement_id: UUID,
    *,
    kind: str,
    day: date,
    reason: str,
) -> Callable[[], None]:
    """The payment taken off the claim; returns the entry's reversal."""
    reverse_claim_settlement(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        settlement_id=settlement_id,
        return_ref=f"undo:{settlement_id}",
        reason=reason,
        reversed_by=ctx.actor_id,
        reversed_at=ctx.now,
        idempotency_key=f"undo:{settlement_id}",
        idempotency_expires_at=None,
    )
    return lambda: _unbook(ctx, kind, settlement_id, day, reason)


def _live_payment(
    db: Session, tenant_id: UUID, liability_id: UUID
) -> ClaimLiabilitySettlement | None:
    """A settlement that is money paid to the person, not returned."""
    returned = select(ClaimSettlementReversal.settlement_id).where(
        ClaimSettlementReversal.tenant_id == tenant_id
    )
    return db.scalar(
        select(ClaimLiabilitySettlement).where(
            ClaimLiabilitySettlement.tenant_id == tenant_id,
            ClaimLiabilitySettlement.liability_id == liability_id,
            ClaimLiabilitySettlement.id.not_in(returned),
            ClaimLiabilitySettlement.settlement_ref.not_like("advance:%"),
        )
    )


def pay_claim_by_hand(
    ctx: ListContext,
    claim_id: UUID,
    *,
    from_account_id: UUID,
    day: date,
    reference: str,
    bank_account: str = "",
) -> ClaimLiabilitySettlement:
    """Pay all that is still owed on a claim."""
    _allowed(ctx, PAY_PERMISSION)
    if why := claim_received.why_ended(
        ctx.db, ctx.tenant_id, claim_id
    ) or claim_received.why_not_paid_twice(ctx.db, ctx.tenant_id, claim_id):
        raise InvalidLifecycle(why)
    liability = _liability(ctx, liability_of(ctx.db, ctx.tenant_id, claim_id).id)
    owed = claim_liability_outstanding(liability)
    if owed <= 0:
        raise InvalidLifecycle("nothing is owed on this claim")
    _money_account(ctx, from_account_id)
    _bank_can_be_read(ctx.db)
    if _paid_once is not None:
        _paid_once.claim(ctx, CLAIM_SOURCE, liability.id, reference)
    row, booking = _settle(
        ctx,
        liability,
        owed,
        reference=f"hand:{_reason(reference)}",
        day=day,
        kind="claim_payment",
        from_account=from_account_id,
    )
    claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=claim_id)
    steps.run(ctx.db, ctx.tenant_id, [steps.kept(claim, PAY_PERMISSION)], then=booking)
    if _paid_once is not None:
        _paid_once.paid_out(
            ctx,
            CLAIM_SOURCE,
            liability.id,
            day=day,
            amount=_money(owed, liability.currency_code),
            ledger_account=str(from_account_id),
            reference=reference,
            words=f"Expense claim {claim.reference}",
            bank_account=bank_account,
        )
    return row


def undo_claim_payment(
    ctx: ListContext,
    claim_id: UUID,
    *,
    reason: str,
    day: date,
    left: bool | None = None,
) -> None:
    _allowed(ctx, PAY_PERMISSION)
    why = _reason(reason)
    liability = _liability(ctx, liability_of(ctx.db, ctx.tenant_id, claim_id).id)
    payment = _live_payment(ctx.db, ctx.tenant_id, liability.id)
    if payment is None:
        raise InvalidLifecycle("there is no payment to take back")
    booking = _unsettle(
        ctx,
        payment.id,
        kind="claim_payment",
        day=day,
        reason=why,
    )
    _asked_left(ctx, CLAIM_SOURCE, liability.id, left)
    if _paid_once is not None:
        _paid_once.release(ctx, CLAIM_SOURCE, liability.id, why, day, left)
    claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=claim_id)
    steps.run(ctx.db, ctx.tenant_id, [steps.kept(claim, PAY_PERMISSION)], then=booking)


def cancel_approved_claim(
    ctx: ListContext, claim_id: UUID, *, reason: str, day: date
) -> ExpenseClaim:
    """Take an approval back before the person was paid: advance uses are freed
    and the cost is reversed, in the same save.

    A claim never settled ends ``approval_withdrawn``. One that was (and undone)
    keeps its liability as evidence, written down to nothing against the same
    accounts: the books read zero and nothing can be paid.
    """
    _allowed(ctx, "expenses.claims.cancel")
    why = _reason(reason)
    scope = TenantScope(ctx.tenant_id)
    # the received claim before the claim, as recording its debt locks them
    if received := claim_received.of_claim(ctx.db, ctx.tenant_id, claim_id):
        claim_received.lock_paid_there(ctx.db, ctx.tenant_id, received.id)
    claim = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=claim_id, lock=True)
    if claim.paid_by == PaidBy.COMPANY_CARD.value:
        from dotmac_expenses.cards import refunded

        if refunded(ctx.db, claim):
            raise InvalidLifecycle(
                "a purchase on this claim was refunded: cancelling would take its "
                "cost off twice"
            )
    liability = ctx.db.scalar(
        select(ClaimLiability).where(
            ClaimLiability.tenant_id == ctx.tenant_id,
            ClaimLiability.claim_id == claim.id,
        )
    )
    moves: list[steps.Step] = []
    entries: list[Callable[[], None]] = []
    if liability is None:
        # Approved at nothing, or never booked here: only the approval goes.
        return _told_taken_back(ctx, _withdraw(ctx, claim_id, why), why)
    for use_id in ctx.db.scalars(
        select(AdvanceUse.id).where(
            AdvanceUse.tenant_id == ctx.tenant_id,
            AdvanceUse.liability_id == liability.id,
            AdvanceUse.undone_on.is_(None),
        )
    ).all():
        _undo_use(ctx, use_id, why, day, moves, entries)
    liability = _liability(ctx, liability.id)
    if liability.amount_settled != 0:
        raise InvalidLifecycle("it has been paid; take the payment back first")
    _not_in_bank_file(ctx, CLAIM_SOURCE, liability.id)
    take_back_tax(ctx.db, ctx.tenant_id, claim, day, ctx.now)
    touched = ctx.db.scalar(
        select(ClaimLiabilitySettlement.id).where(
            ClaimLiabilitySettlement.tenant_id == ctx.tenant_id,
            ClaimLiabilitySettlement.liability_id == liability.id,
        )
    ) or ctx.db.scalar(
        select(ClaimLiabilityAdjustment.id).where(
            ClaimLiabilityAdjustment.tenant_id == ctx.tenant_id,
            ClaimLiabilityAdjustment.liability_id == liability.id,
        )
    )
    if touched:
        _write_down(ctx, liability, why, day, entries)
        # the advances get their money back under the right that cancels
        steps.run(
            ctx.db,
            ctx.tenant_id,
            [replace(move, right="expenses.claims.cancel") for move in moves]
            or [steps.kept(claim, "expenses.claims.cancel")],
            then=_all(entries),
        )
        written = _claim(ctx.db, tenant_id=ctx.tenant_id, claim_id=claim_id)
        return _told_taken_back(ctx, written, why)
    owed_id = liability.id
    entries.append(lambda: _unbook(ctx, "claim", owed_id, day, why))
    reverse_claim_acceptance(
        ctx.db,
        scope=scope,
        liability_id=liability.id,
        reason=why,
        evidence_ref=f"cancel:{claim_id}",
        reversed_by=ctx.actor_id,
        reversed_at=ctx.now,
        idempotency_key=f"cancel:{liability.id}",
        idempotency_expires_at=None,
    )
    done = _withdraw(ctx, claim_id, why, moves, _all(entries))
    return _told_taken_back(ctx, done, why)


def _withdraw(
    ctx: ListContext,
    claim_id: UUID,
    reason: str,
    also: Sequence[steps.Step] = (),
    then: Callable[[], None] | None = None,
) -> ExpenseClaim:
    return withdraw_claim_approval(
        ctx.db,
        scope=TenantScope(ctx.tenant_id),
        claim_id=claim_id,
        actor_reference=ctx.actor_id,
        decision_reference=f"cancel:{claim_id}",
        withdrawn_at=ctx.now,
        reason=reason,
        also=also,
        then=then,
    )


def _write_down(
    ctx: ListContext,
    liability: ClaimLiability,
    reason: str,
    day: date,
    entries: list[Callable[[], None]],
) -> None:
    by_account: dict[str, Decimal] = {}
    for line in ctx.db.scalars(
        select(ClaimLiabilityLine).where(
            ClaimLiabilityLine.tenant_id == ctx.tenant_id,
            ClaimLiabilityLine.liability_id == liability.id,
        )
    ):
        # the VAT comes off the account it went to, not off the cost
        for account, part in (
            (line.expense_account_ref, line.net_amount),
            (line.tax_account_ref, line.tax_amount),
        ):
            if account and part:
                by_account[account] = by_account.get(account, Decimal(0)) + part
    for account, amount in sorted(by_account.items()):
        amount = min(amount, claim_liability_outstanding(liability))
        if amount <= 0:
            continue
        row = adjust_claim_liability(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            liability_id=liability.id,
            amount=Money.of(-amount, currency(liability.currency_code)),
            adjustment_ref=f"cancel:{account}",
            reason=reason,
            evidence_ref=f"cancel:{liability.claim_id}",
            offset_account_ref=account,
            adjusted_by=ctx.actor_id,
            adjusted_at=ctx.now,
            idempotency_key=f"cancel:{liability.id}:{account}",
            idempotency_expires_at=None,
        )

        def booking(row: ClaimLiabilityAdjustment = row) -> None:
            book(
                ctx.db,
                rate=_claim_rate(ctx, liability),
                tenant_id=ctx.tenant_id,
                kind="claim_adjustment",
                consequence=build_claim_liability_adjustment_consequence(
                    ctx.db,
                    tenant_id=ctx.tenant_id,
                    adjustment_id=row.id,
                    posting_date=day,
                ),
                document_id=row.id,
                actor=ctx.actor_id,
                at=ctx.now,
                posting_date=day,
            )

        entries.append(booking)
