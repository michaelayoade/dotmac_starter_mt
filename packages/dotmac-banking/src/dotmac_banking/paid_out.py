"""Money that left the bank, written once: which company account, how much,
which day, the reference the bank will show, and for what.

A bank file's lines are written by banking itself when they are said paid; a
payment made by hand by its owner, in the same save as its claim. Each is the
note `told.note_money_out` makes under banking's own rights, so whoever records
a payment needs no right to match. The claim keeps the note's name, and taking
the claim back settles the note without the owner asking.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import date, timedelta
from typing import Any
from uuid import UUID

from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.models import Base
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.outbox_event_types import (
    OutboxEventTypesNotInstalledError,
    active_outbox_event_types,
)
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from dotmac_kernel.suggestions import Suggestion
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import (
    BankAccount,
    BankStatement,
    BankStatementLine,
    CashAccountObservation,
    MatchAllocation,
    MatchDecision,
    PaymentClaim,
)
from dotmac_banking.told import (
    OUT_TASK,
    TAKEN_BACK_TASK,
    MoneyOut,
    MoneyTakenBack,
    noted,
)

_log = logging.getLogger(__name__)
#: One file's notes: a bank line may cover them all.
BATCH = "bank.file:"


def _noting() -> bool:
    """Whether this application notes money at all (banking with its tasks)."""
    try:
        registry = active_outbox_event_types()
    except OutboxEventTypesNotInstalledError:
        return False
    return registry.task(*OUT_TASK.split(":")) is not None


#: Durable timers' two calls, bound by ``tax_bank``, which declares the module:
#: ``enqueue(db, **task)`` and ``waiting(db, tenant_id, task, lane)``.
_TIMERS: dict[str, Callable[..., Any]] = {}


def payment_writes() -> tuple[type[Base], ...]:
    """What `claim_by_hand` and `release_by_hand` write, for the owner's press
    that is shown first."""
    return (PaymentClaim,)


def bind_timers(*, enqueue: Callable[..., Any], waiting: Callable[..., bool]) -> None:
    _TIMERS.update(enqueue=enqueue, waiting=waiting)


def _enqueue() -> Callable[..., Any]:
    """Refused where nothing is bound: money left, so its note is never lost
    in silence."""
    found = _TIMERS.get("enqueue")
    if found is None:
        raise ConflictError(
            "Durable timers is not composed: the note of this money can't be asked."
        )
    return found


def task_waiting(db: Session, tenant_id: UUID, task: str, lane: str) -> bool:
    """Whether a run of this task has not finished; no timers, no run."""
    found = _TIMERS.get("waiting")
    return found is not None and found(db, tenant_id, task, lane)


def note_name(claim: Any, private: bool = False) -> str:
    """``private:<kind>:...`` is shown only to who may see that source."""
    plain = f"paid_out:{claim.id}"
    return f"private:{claim.source_kind}:{plain}" if private else plain


def write_note(
    ctx: Any,
    claim: Any,
    account_id: UUID,
    *,
    day: date,
    amount: Money,
    words: str,
    reference: str,
    private: bool = False,
    batch: str = "",
    incoming: bool = False,
) -> None:
    """Ask for the note of this claim's money, once."""
    if claim.note_ref or not _noting():
        return
    enqueue_task = _enqueue()
    claim.note_ref = note_name(claim, private)
    ctx.db.flush()
    enqueue_task(
        ctx.db,
        tenant_id=ctx.tenant_id,
        task=OUT_TASK,
        args=MoneyOut(
            account_id=account_id,
            day=day,
            amount=amount.amount,
            currency=amount.currency.code,
            minor_units=amount.currency.minor_units,
            ref=claim.note_ref,
            words=words,
            reference=reference,
            batch=batch,
            incoming=incoming,
        ),
        dedupe_key=f"banking.out:{claim.note_ref}",
    )


def _live_claim(db: Session, tenant_id: UUID, source_kind: str, source_id: UUID) -> Any:
    return db.scalar(
        select(PaymentClaim).where(
            PaymentClaim.tenant_id == tenant_id,
            PaymentClaim.source_kind == source_kind,
            PaymentClaim.source_id == source_id,
            PaymentClaim.released_at.is_(None),
        )
    )


def _our_accounts(db: Session, tenant_id: UUID) -> list[Any]:
    return list(
        db.scalars(
            select(BankAccount)
            .where(
                BankAccount.tenant_id == tenant_id,
                BankAccount.status == "active",
                BankAccount.holds == "our_money",
                BankAccount.cash_account_ref.is_not(None),
            )
            .order_by(BankAccount.account_name)
        )
    )


def accounts_to_choose(
    db: Session, tenant_id: UUID, ledger_account: str | None = None
) -> list[Suggestion]:
    """The bank accounts a person must choose between: those sharing a ledger
    account with another one (of ``ledger_account`` alone where it is known)."""
    rows = _our_accounts(db, tenant_id)
    shared: dict[tuple[str, str], int] = {}
    for row in rows:
        on = (row.cash_account_ref, row.currency_code)
        shared[on] = shared.get(on, 0) + 1
    return [
        Suggestion(str(row.id), row.account_name)
        for row in rows
        if shared[(row.cash_account_ref, row.currency_code)] > 1
        and ledger_account in (None, row.cash_account_ref)
    ]


def _our_own(ctx: Any, account_id: UUID, currency: str) -> UUID:
    """The account named, where our money in this currency is kept in it."""
    found: UUID | None = ctx.db.scalar(
        select(BankAccount.id).where(
            BankAccount.tenant_id == ctx.tenant_id,
            BankAccount.id == account_id,
            BankAccount.status == "active",
            BankAccount.holds == "our_money",
            BankAccount.currency_code == currency,
        )
    )
    if found is None:
        raise ConflictError(
            "That is not a bank account of ours in this currency.", code="blocked"
        )
    return found


def account_paid_from(
    db: Session,
    tenant_id: UUID,
    ledger_account: str,
    currency: str,
    chosen: str = "",
) -> UUID | None:
    """The account of our money, in this currency, on this ledger account that
    the money left. None where there is none (a cash box). Where there are
    several, the person says which: refused without that."""
    found = [
        row.id
        for row in _our_accounts(db, tenant_id)
        if row.cash_account_ref == ledger_account and row.currency_code == currency
    ]
    if chosen:
        if chosen not in {str(x) for x in found}:
            raise ConflictError(
                "That bank account is not on the ledger account paid from.",
                code="blocked",
            )
        return UUID(chosen)
    if len(found) > 1:
        raise ConflictError(
            "Several bank accounts are on this ledger account: choose which "
            "one the money left.",
            code="blocked",
        )
    return found[0] if found else None


def note_paid_out(
    ctx: Any,
    source_kind: str,
    source_id: UUID,
    *,
    day: date,
    amount: Money,
    reference: str,
    words: str,
    ledger_account: str = "",
    bank_account: str = "",
    bank_account_id: UUID | None = None,
) -> None:
    """Paid by hand: call after `claim_by_hand`, in the same save. ``amount`` is
    what left the bank, after tax withheld. The account is the one named by
    ``bank_account_id``, or the one on ``ledger_account``: money from a ledger
    account that is no bank account is not the bank's to match. Without the
    books no ledger account leads to a bank account, so there it is named."""
    claim = _live_claim(ctx.db, ctx.tenant_id, source_kind, source_id)
    if claim is None:
        raise ValueError("claim the payment before noting it")
    if not _noting():
        return
    if bank_account_id is None:
        account_id = account_paid_from(
            ctx.db, ctx.tenant_id, ledger_account, amount.currency.code, bank_account
        )
    else:
        account_id = _our_own(ctx, bank_account_id, amount.currency.code)
    if account_id is None:
        return
    write_note(
        ctx,
        claim,
        account_id,
        day=day,
        amount=amount,
        words=words,
        reference=reference,
    )


def note_received(
    ctx: Any,
    source_kind: str,
    source_id: UUID,
    *,
    day: date,
    amount: Money,
    reference: str,
    words: str,
    bank_account_id: UUID | None = None,
    ledger_account: str = "",
    bank_account: str = "",
) -> None:
    """Money that came in by hand (a supplier's refund, an advance paid back):
    call in the same save. The account is the one it was received into, or the
    one on ``ledger_account`` (a cash box has none). Once per source; taking it
    back is `release_by_hand`, as for a payment."""
    from dotmac_banking.bankfile import claim_by_hand

    claim_by_hand(ctx, source_kind, source_id, reference)
    if not _noting() or amount.amount <= 0:
        return
    account_id = bank_account_id or account_paid_from(
        ctx.db, ctx.tenant_id, ledger_account, amount.currency.code, bank_account
    )
    if account_id is None:
        return
    write_note(
        ctx,
        _live_claim(ctx.db, ctx.tenant_id, source_kind, source_id),
        account_id,
        day=day,
        amount=amount,
        words=words,
        reference=reference,
        incoming=True,
    )


def claim_is_noted(
    db: Session, tenant_id: UUID, source_kind: str, source_id: UUID
) -> bool:
    """Whether banking wrote (or is writing) the note of this payment: then
    banking also writes what becomes of it, and its owner does not."""
    claim = _live_claim(db, tenant_id, source_kind, source_id)
    return claim is not None and bool(claim.note_ref)


def note_held(
    db: Session, tenant_id: UUID, ref: str, *, lock: bool = True
) -> str | None:
    """Why the note can't be withdrawn, or None: a standing match, or an
    approved reconciliation that counted it. Locks the account, then it, unless
    ``lock`` is off (only to show a question; whatever acts on it locks)."""
    from dotmac_banking.commands import _aware, _latest_approved

    found = noted(db, tenant_id, ref)
    if found is None:
        return None
    row = found
    # ``lock=False``: only to show a question; whatever acts on it locks
    if lock:
        # the account first, as approving a reconciliation takes it
        db.scalar(
            select(BankAccount.id)
            .where(BankAccount.id == found.account_id)
            .with_for_update()
        )
        row = db.scalar(
            select(CashAccountObservation)
            .where(CashAccountObservation.id == found.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if db.scalar(
        select(MatchDecision.id)
        .join(MatchAllocation, MatchAllocation.decision_id == MatchDecision.id)
        .where(
            MatchDecision.tenant_id == tenant_id,
            MatchAllocation.observation_id == row.id,
            MatchDecision.status == "accepted",
        )
        .limit(1)
    ):
        return "A bank line is matched with it. Undo the match first."
    approved = _latest_approved(db, tenant_id, row.account_id)
    if (
        approved is not None
        and row.effective_on <= approved.as_of
        and _aware(row.observed_at) <= _aware(approved.approved_at)
    ):
        return "An approved reconciliation counted it. Correct that one first."
    return None


def line_near(db: Session, note: Any) -> bool:
    """An open bank line of the note's account, amount and direction near its
    day."""
    from dotmac_banking.matching import WINDOW_DAYS

    scope = SettingScope.tenant(note.tenant_id)
    window = timedelta(days=int(resolve_strict(db, WINDOW_DAYS, scope=scope)))
    return (
        db.scalar(
            select(BankStatementLine.id)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(
                BankStatementLine.tenant_id == note.tenant_id,
                BankStatement.account_id == note.account_id,
                BankStatementLine.direction == note.direction,
                BankStatementLine.amount == note.amount,
                BankStatementLine.is_matched.is_(False),
                BankStatementLine.transaction_date >= note.effective_on - window,
                BankStatementLine.transaction_date <= note.effective_on + window,
            )
            .limit(1)
        )
        is not None
    )


def left_choices(
    db: Session,
    tenant_id: UUID,
    source_kind: str,
    source_id: UUID,
    *,
    coming_in: bool = False,
) -> list[Suggestion]:
    """ "Did the money leave the bank?" (``coming_in``: reach it) for a payment
    about to be taken back, the proposed answer first. Empty: no note, so
    nothing to ask."""
    claim = _live_claim(db, tenant_id, source_kind, source_id)
    if claim is None or not claim.note_ref:
        return []
    note = db.scalar(
        select(CashAccountObservation).where(
            CashAccountObservation.tenant_id == tenant_id,
            CashAccountObservation.source_ref == claim.note_ref,
        )
    )
    proposed = claim.way == "file" or (
        note is not None
        and (
            note_held(db, tenant_id, claim.note_ref, lock=False) is not None
            or line_near(db, note)
        )
    )
    moved, never = ("reached", "reached") if coming_in else ("left", "left")
    yes = ("yes", f"Yes: it {moved} the bank")
    no = ("no", f"No: it never {never} the bank")
    first, second = (yes, no) if proposed else (no, yes)
    return [
        Suggestion(first[0], f"{first[1]} (proposed)"),
        Suggestion(second[0], second[1]),
    ]


def note_line(ctx: Any, line: Any, account: Any, day: date, private: bool) -> None:
    """A line of a bank file was said paid."""
    claim = ctx.db.scalar(
        select(PaymentClaim).where(
            PaymentClaim.tenant_id == ctx.tenant_id,
            PaymentClaim.file_line_id == line.id,
            PaymentClaim.released_at.is_(None),
        )
    )
    if claim is None:
        return
    write_note(
        ctx,
        claim,
        account.id,
        day=day,
        amount=Money(line.amount, Currency(line.currency_code, account.minor_units)),
        words="Private payment" if private else f"Bank file: {line.payee_name}",
        reference=line.reference,
        private=private,
        batch=f"{BATCH}{line.file_id}",
    )


def settle_note(
    ctx: Any, claim: Any, day: date | None, reason: str, left: bool | None
) -> None:
    """The claim is taken back: what happens to its note is decided when it is
    there, by what banking holds of it (`told.note_money_taken_back`)."""
    if not claim.note_ref or not _noting():
        return
    _enqueue()(
        ctx.db,
        tenant_id=ctx.tenant_id,
        task=TAKEN_BACK_TASK,
        args=MoneyTakenBack(
            ref=claim.note_ref,
            day=day or company_day(ctx.db, ctx.tenant_id, ctx.now),
            reason=reason[:500],
            # the bank said it paid a line: it left unless the person says no
            left=True if left is None and claim.way == "file" else left,
        ),
        dedupe_key=f"banking.taken_back:{claim.note_ref}",
    )


__all__ = [
    "BATCH",
    "account_paid_from",
    "accounts_to_choose",
    "claim_is_noted",
    "left_choices",
    "line_near",
    "note_held",
    "note_line",
    "note_name",
    "note_paid_out",
    "note_received",
    "payment_writes",
    "settle_note",
    "write_note",
]
