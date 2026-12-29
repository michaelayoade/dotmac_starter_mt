"""Money that left a provider's hands for a payment, as a person recorded it.

One row for each time, whatever number of reports speak of it, and every answer
given to a report. Nothing here sends money or asks a provider for a refund.
The caller checks the right, books what goes with it and commits.

Lock order, for whoever saves: the provider's payouts
(``hold_provider_payouts``), the accounts, the payment's intent, the report.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID, uuid4

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money, currency
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_payments.accounts import one_account
from dotmac_payments.contracts import (
    AdminCorrectionDirection,
    CashOutcomeKind,
    CashOutcomeState,
    Conflict,
    ObserveCashOutcome,
)
from dotmac_payments.models import (
    PaymentCashOutcome,
    PaymentConfirmation,
    PaymentIntent,
    ProviderPayout,
    ProviderReport,
    ProviderReportAnswer,
    ProviderReturn,
)
from dotmac_payments.refunds import observe_cash_outcome

#: "failed": it did not go through. "wrong": the press was wrong.
FAILED: Final = "failed"
WRONG: Final = "wrong"
_ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class NewReturn:
    #: The caller's own, so that one press twice is one return.
    id: UUID
    provider_type: str
    currency: str
    #: "gave_back" or "bank_took".
    how: str
    #: The customer's part, and what above it is the company's loss.
    amount: Decimal
    loss: Decimal = _ZERO
    #: The payment; none only where there is no customer's part.
    confirmation_id: UUID | None = None
    connection_id: UUID | None = None
    #: It did not go through: ended at once, the payment's cash untouched.
    failed: bool = False


def _correct(
    db: Session,
    scope: TenantScope,
    row: ProviderReturn,
    direction: AdminCorrectionDirection,
) -> UUID:
    """Move the payment's cash, under the cap the table holds (pm_0007). One
    not applied refuses the press."""
    assert row.confirmation_id is not None
    correction = uuid4()
    outcome = observe_cash_outcome(
        db,
        scope=scope,
        command=ObserveCashOutcome(
            confirmation_id=row.confirmation_id,
            kind=CashOutcomeKind.ADMIN_CORRECTION,
            amount=Money.of(row.amount, currency(row.currency_code)),
            correction_id=correction,
            direction=direction,
            approval_ref=str(row.id),
        ),
    )
    if outcome.state is not CashOutcomeState.OBSERVED:
        raise Conflict("more would be given back than the payment holds")
    return correction


def return_of(db: Session, *, scope: TenantScope, return_id: UUID) -> ProviderReturn:
    row = db.scalar(
        select(ProviderReturn)
        .where(
            ProviderReturn.tenant_id == scope.tenant_id,
            ProviderReturn.id == return_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        raise Conflict("no such return")
    return row


def make_return(
    db: Session, *, scope: TenantScope, new: NewReturn, actor: str, why: str
) -> ProviderReturn:
    """Keep one return and move the payment's cash with it. The same one again
    changes nothing; other figures under its id are refused."""
    provider = new.provider_type.strip().upper()
    if not why.strip():
        raise Conflict("a return says why")
    if new.how not in ("gave_back", "bank_took"):
        raise Conflict("money was given back, or the bank took it")
    if not (new.amount or new.loss):
        raise Conflict("a return says an amount")
    held = db.get(ProviderReturn, new.id)
    if held is not None:
        # made as failed: ended in the same moment it was said
        made_failed = held.ended_at is not None and held.ended_at == held.said_at
        if held.tenant_id != scope.tenant_id or (
            made_failed,
            held.connection_id,
            held.confirmation_id,
            held.provider_type,
            held.currency_code,
            held.how,
            held.amount,
            held.loss,
        ) != (
            new.failed,
            new.connection_id,
            new.confirmation_id,
            provider,
            new.currency,
            new.how,
            new.amount,
            new.loss,
        ):
            raise Conflict("this return was recorded with other figures")
        return held
    if new.confirmation_id is None:
        if new.amount:
            raise Conflict("a customer's part names its payment")
    else:
        paid = db.execute(
            select(
                PaymentConfirmation.provider_type,
                PaymentConfirmation.currency_code,
                PaymentIntent.connection_id,
            )
            .join(PaymentIntent, PaymentIntent.id == PaymentConfirmation.intent_id)
            .where(
                PaymentConfirmation.tenant_id == scope.tenant_id,
                PaymentIntent.tenant_id == scope.tenant_id,
                PaymentConfirmation.id == new.confirmation_id,
            )
        ).first()
        if paid is None or (paid[0], paid[1]) != (provider, new.currency):
            raise Conflict("the payment is of another provider or currency")
        if (
            new.connection_id
            and paid[2]
            and paid[2] not in one_account(db, scope, provider, new.connection_id)
        ):
            raise Conflict("the payment is held through another merchant account")
    money = currency(new.currency)
    for value in (new.amount, new.loss):
        if value < 0 or value != value.quantize(Decimal(1).scaleb(-money.minor_units)):
            raise Conflict("not an amount of this currency")
    now = datetime.now(UTC)
    row = ProviderReturn(
        id=new.id,
        tenant_id=scope.tenant_id,
        confirmation_id=new.confirmation_id,
        provider_type=provider,
        connection_id=new.connection_id,
        currency_code=new.currency,
        minor_units=money.minor_units,
        how=new.how,
        amount=new.amount,
        loss=new.loss,
        said_at=now,
        said_by=actor,
        why=why.strip()[:400],
    )
    if new.failed:
        row.ended_at, row.ended_as = now, FAILED
        row.ended_by, row.ended_why = actor, row.why
    elif new.amount:
        row.correction_id = _correct(
            db, scope, row, AdminCorrectionDirection.CASH_RETURNED_TO_CUSTOMER
        )
    db.add(row)
    db.flush()
    return row


def end_return(
    db: Session,
    *,
    scope: TenantScope,
    return_id: UUID,
    ended_as: str,
    actor: str,
    why: str,
) -> ProviderReturn:
    """End a standing return: the payment's cash is restored if it was moved."""
    row = return_of(db, scope=scope, return_id=return_id)
    if row.ended_at is not None:
        raise Conflict("this return has ended")
    if ended_as not in (FAILED, WRONG) or not why.strip():
        raise Conflict("a return ends as failed or wrong, and says why")
    if row.correction_id is not None:
        _correct(db, scope, row, AdminCorrectionDirection.CASH_RESTORED)
    row.ended_at = datetime.now(UTC)
    row.ended_as, row.ended_by = ended_as, actor
    row.ended_why = why.strip()[:400]
    if ended_as == WRONG:
        row.taken_off_in = None
    db.flush()
    return row


def undo_failure(
    db: Session, *, scope: TenantScope, return_id: UUID, actor: str, why: str
) -> ProviderReturn:
    """Take back "it did not go through", once: the return is no longer a
    failed one a payout took off or can bring back. The provider's words about
    the refund count by themselves again. No cash moves here."""
    row = return_of(db, scope=scope, return_id=return_id)
    if row.ended_as != FAILED or row.undone_at is not None:
        raise Conflict("this return is not a failure that stands")
    if row.brought_back_in is not None:
        raise Conflict("a payout brought this back; take that payout back first")
    if not why.strip():
        raise Conflict("taking an answer back says why")
    row.undone_at = datetime.now(UTC)
    row.undone_by, row.undone_why = actor, why.strip()[:400]
    row.taken_off_in = None
    db.flush()
    return row


def taken_off_of(
    db: Session, scope: TenantScope, payout_id: UUID, but: UUID | None = None
) -> Decimal:
    """What the returns kept against one payout come to."""
    rows = db.scalars(
        select(ProviderReturn).where(
            ProviderReturn.tenant_id == scope.tenant_id,
            ProviderReturn.taken_off_in == payout_id,
        )
    )
    return sum(
        (r.amount + r.loss for r in rows if r.ended_as != WRONG and r.id != but),
        _ZERO,
    )


def take_off(
    db: Session, *, scope: TenantScope, return_id: UUID, payout_id: UUID
) -> None:
    """Which payout netted this return off. Said once, and before a failure is
    brought back; all on one payout are at most what it took off."""
    row = return_of(db, scope=scope, return_id=return_id)
    payout = db.scalar(
        select(ProviderPayout).where(
            ProviderPayout.tenant_id == scope.tenant_id,
            ProviderPayout.id == payout_id,
            ProviderPayout.withdrawn_at.is_(None),
        )
    )
    if payout is None or (payout.provider_type, payout.currency_code) != (
        row.provider_type,
        row.currency_code,
    ):
        raise Conflict("this payout is not standing for this provider")
    if row.undone_at is not None:
        raise Conflict("this failure was taken back")
    if row.taken_off_in == payout_id:
        return
    if row.taken_off_in is not None or row.ended_as == WRONG:
        raise Conflict("this return is kept against another payout")
    others = taken_off_of(db, scope, payout_id, but=row.id)
    if others + row.amount + row.loss > payout.taken_off:
        raise Conflict("that payout did not take so much off")
    row.taken_off_in = payout_id
    db.flush()


def returns_of(
    db: Session, *, scope: TenantScope, confirmation_id: UUID
) -> tuple[ProviderReturn, ...]:
    """Every return of one payment, ended or not, oldest first."""
    return tuple(
        db.scalars(
            select(ProviderReturn)
            .where(
                ProviderReturn.tenant_id == scope.tenant_id,
                ProviderReturn.confirmation_id == confirmation_id,
            )
            .order_by(ProviderReturn.said_at, ProviderReturn.id)
        )
    )


def failed_not_back(
    db: Session, *, scope: TenantScope, provider_type: str, currency_code: str
) -> tuple[ProviderReturn, ...]:
    """Failed refunds a payout took off and none has paid back: what a payout
    can be picked as bringing back."""
    return tuple(
        db.scalars(
            select(ProviderReturn)
            .where(
                ProviderReturn.tenant_id == scope.tenant_id,
                ProviderReturn.provider_type == provider_type.strip().upper(),
                ProviderReturn.currency_code == currency_code,
                ProviderReturn.ended_as == FAILED,
                ProviderReturn.undone_at.is_(None),
                ProviderReturn.taken_off_in.is_not(None),
                ProviderReturn.brought_back_in.is_(None),
            )
            .order_by(ProviderReturn.said_at, ProviderReturn.id)
        )
    )


def standing_losses(
    db: Session,
    tenant_id: UUID,
    *,
    provider: str,
    currency: str,
    before: datetime | None = None,
) -> Decimal:
    """What standing returns took above their payments."""
    asked = [
        ProviderReturn.tenant_id == tenant_id,
        ProviderReturn.provider_type == provider.strip().upper(),
        ProviderReturn.currency_code == currency,
    ]
    if before is None:
        asked.append(ProviderReturn.ended_at.is_(None))
    else:
        asked.append(ProviderReturn.said_at < before)
        asked.append(
            or_(ProviderReturn.ended_at.is_(None), ProviderReturn.ended_at >= before)
        )
    return sum(db.scalars(select(ProviderReturn.loss).where(*asked)).all(), _ZERO)


def answer_report(
    db: Session,
    *,
    scope: TenantScope,
    report_id: UUID,
    answer: str,
    actor: str,
    why: str,
    return_id: UUID | None = None,
) -> None:
    """Keep one answer, or one taking back. Never changed."""
    if not why.strip():
        raise Conflict("an answer says why")
    if not db.scalar(
        select(ProviderReport.id).where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.id == report_id,
        )
    ):
        raise Conflict("no such provider report")
    db.add(
        ProviderReportAnswer(
            tenant_id=scope.tenant_id,
            report_id=report_id,
            answer=answer[:30],
            return_id=return_id,
            answered_at=datetime.now(UTC),
            answered_by=actor,
            why=why.strip(),
        )
    )
    db.flush()


@dataclass(frozen=True, slots=True)
class Spoken:
    """What the answers say of a payment's words, as of one moment."""

    #: Words that hang on a return that stands or failed: they count nothing
    #: themselves.
    held: frozenset[UUID]
    #: Of each payment with a standing return: for each of them the refund ids
    #: of the provider it is named by, as (connection, id).
    named: dict[UUID, list[frozenset[tuple[str, str]]]]


def spoken(
    db: Session,
    tenant_id: UUID,
    *,
    before: datetime | None = None,
    confirmation_id: UUID | None = None,
) -> Spoken:
    of = [ProviderReturn.tenant_id == tenant_id]
    if confirmation_id is not None:
        of.append(ProviderReturn.confirmation_id == confirmation_id)
    if before is not None:
        of.append(ProviderReturn.said_at < before)
    returns = {row.id: row for row in db.scalars(select(ProviderReturn).where(*of))}
    asked = [
        ProviderReportAnswer.tenant_id == tenant_id,
        ProviderReport.tenant_id == tenant_id,
        ProviderReport.id == ProviderReportAnswer.report_id,
    ]
    if before is not None:
        asked.append(ProviderReportAnswer.answered_at < before)
    newest: dict[UUID, tuple[UUID | None, UUID | None, str]] = {}
    for report, return_id, outcome, ref in db.execute(
        select(
            ProviderReport.id,
            ProviderReportAnswer.return_id,
            ProviderReport.outcome_id,
            ProviderReport.provider_ref,
        )
        .where(*asked)
        .order_by(ProviderReportAnswer.answered_at, ProviderReportAnswer.id)
    ):
        newest[report] = (return_id, outcome, ref or "")

    def later(moment: datetime) -> bool:
        """Not yet so at the moment asked about."""
        if before is None:
            return False
        # SQLite gives a moment back without its zone
        return moment.replace(tzinfo=moment.tzinfo or UTC) >= before

    def stands(row: ProviderReturn) -> bool:
        return row.ended_at is None or later(row.ended_at)

    def failed(row: ProviderReturn) -> bool:
        undone = row.undone_at
        return row.ended_as == FAILED and (undone is None or later(undone))

    held: set[UUID] = set()
    ids: dict[UUID, set[tuple[str, str]]] = {}
    for return_id, outcome, ref in newest.values():
        row = returns.get(return_id) if return_id else None
        if row is None:
            continue
        if outcome is not None and (stands(row) or failed(row)):
            held.add(outcome)
        sort, _, rest = ref.partition(":")
        connection, _, own = rest.partition(":")
        if sort == "refund" and own:
            ids.setdefault(row.id, set()).add((connection, own))
    named: dict[UUID, list[frozenset[tuple[str, str]]]] = {}
    for row in returns.values():
        if row.confirmation_id is not None and stands(row):
            named.setdefault(row.confirmation_id, []).append(
                frozenset(ids.get(row.id, ()))
            )
    return Spoken(frozenset(held), named)


def corrections(
    db: Session,
    tenant_id: UUID,
    *,
    before: datetime | None = None,
    confirmation_id: UUID | None = None,
) -> dict[UUID, Decimal]:
    """Corrections returned less restored, by payment."""
    asked = [
        PaymentCashOutcome.tenant_id == tenant_id,
        PaymentCashOutcome.kind == CashOutcomeKind.ADMIN_CORRECTION,
        PaymentCashOutcome.state == CashOutcomeState.OBSERVED,
    ]
    if before is not None:
        asked.append(PaymentCashOutcome.observed_at < before)
    if confirmation_id is not None:
        asked.append(PaymentCashOutcome.confirmation_id == confirmation_id)
    found: dict[UUID, Decimal] = {}
    for payment, direction, amount in db.execute(
        select(
            PaymentCashOutcome.confirmation_id,
            PaymentCashOutcome.direction,
            PaymentCashOutcome.amount,
        ).where(*asked)
    ):
        signed = (
            -amount if direction is AdminCorrectionDirection.CASH_RESTORED else amount
        )
        found[payment] = found.get(payment, _ZERO) + Decimal(signed)
    return found
