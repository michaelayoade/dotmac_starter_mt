"""What a provider says it gave back of the payments it holds (D-1932): refunds,
also those made on its own page, and chargebacks. Reads only; the payout, the
comparison with the books and the provider's list all ask this one."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from dotmac_payments.contracts import (
    AttentionReason,
    CashOutcomeKind,
    CashOutcomeState,
)
from dotmac_payments.models import PaymentCashOutcome, PaymentConfirmation
from dotmac_payments.returns import Spoken, corrections, spoken

#: After the provider's reference of a refund: the row of its "failed".
_FAILED = ":failed"
#: After the name of a word that came without the provider's reference of the
#: refund, so it can't be paired with the other word about it.
_ALONE = ":alone"
_WORDS = (CashOutcomeKind.REFUND_COMPLETED, CashOutcomeKind.REFUND_FAILED)


def _doubts(rows: Iterable[tuple[CashOutcomeKind, Decimal, str]]) -> dict[str, str]:
    """Refunds of one payment the provider's words contradict each other about
    (D-1451): "same", both words under one name; "alike", both words for one
    amount where one of them says no refund. Their order of arrival proves
    nothing, so neither counts until a person has checked."""
    words = [
        (said.removesuffix(_FAILED), kind, amount)
        for kind, amount, said in rows
        if kind in _WORDS
    ]
    found: dict[str, str] = {}
    for name, kind, amount in words:
        for other, its, theirs in words:
            if its == kind:
                continue
            if other == name:
                found[name] = "same"
            elif amount == theirs and (name.endswith(_ALONE) or other.endswith(_ALONE)):
                found.setdefault(name, "alike")
    return found


def _name(outcome_reference: str, paired: bool) -> str:
    return outcome_reference[:150] if paired else outcome_reference[:146] + _ALONE


def given_back(
    db: Session,
    tenant_id: UUID,
    *,
    provider: str,
    currency: str | None = None,
    before: datetime | None = None,
    confirmation_id: UUID | None = None,
) -> dict[UUID, Decimal]:
    """What the provider gave back of each payment, never more than the payment:
    what a person recorded (corrections returned less restored) and the words
    that hang on no return. Too little is the safe side: a payout then waits
    and a person looks. With ``before``: as it was said and answered by then."""
    outcome, paid = PaymentCashOutcome, PaymentConfirmation
    asked = [
        outcome.tenant_id == tenant_id,
        paid.tenant_id == tenant_id,
        paid.id == outcome.confirmation_id,
        paid.provider_type == provider.strip().upper(),
        outcome.kind.in_((CashOutcomeKind.CHARGEBACK, *_WORDS)),
        # parked all the same: a refund nobody ordered here, and the second
        # word about one that was, read for doubt only
        or_(
            outcome.state == CashOutcomeState.OBSERVED,
            outcome.attention_reason.in_(
                (
                    AttentionReason.UNKNOWN_REFUND_INSTRUCTION,
                    AttentionReason.TERMINAL_CONFLICT,
                )
            ),
        ),
    ]
    if currency is not None:
        asked.append(paid.currency_code == currency)
    if before is not None:
        # also for the doubts: what is said later changes no past month
        asked.append(outcome.observed_at < before)
    if confirmation_id is not None:
        asked.append(paid.id == confirmation_id)
    of_payment: dict[tuple[UUID, Decimal], list[tuple]] = {}
    for row in db.execute(
        select(
            paid.id,
            paid.confirmed_amount,
            outcome.kind,
            outcome.amount,
            outcome.outcome_reference,
            outcome.attention_reason,
            outcome.id,
        ).where(*asked)
    ):
        of_payment.setdefault((row[0], row[1]), []).append(tuple(row[2:]))
    said = spoken(db, tenant_id, before=before, confirmation_id=confirmation_id)
    corrected = corrections(
        db, tenant_id, before=before, confirmation_id=confirmation_id
    )
    found: dict[UUID, Decimal] = {}
    for (payment, most), rows in of_payment.items():
        back = _counted(payment, rows, said)
        back += corrected.pop(payment, Decimal(0))
        if back:
            found[payment] = min(back, Decimal(most))
    # recorded by a person, with no word of the provider about the payment
    wanted = [payment for payment, amount in corrected.items() if amount]
    if wanted:
        narrowed = [paid.tenant_id == tenant_id, paid.id.in_(wanted)]
        narrowed.append(paid.provider_type == provider.strip().upper())
        if currency is not None:
            narrowed.append(paid.currency_code == currency)
        for payment, most in db.execute(
            select(paid.id, paid.confirmed_amount).where(*narrowed)
        ):
            found[payment] = min(corrected[payment], Decimal(most))
    return found


def _counted(payment: UUID, rows: list[tuple], said: Spoken) -> Decimal:
    """The words about one payment that count by themselves. One on a return
    counts through it. Beside a standing return another word counts nothing
    until a person says which it is, unless every standing return is named by
    another refund id of the same connection."""
    doubts = _doubts((kind, amount, name) for kind, amount, name, _, _ in rows)
    back = Decimal(0)
    for kind, amount, name, reason, outcome_id in rows:
        if reason == AttentionReason.TERMINAL_CONFLICT or outcome_id in said.held:
            continue
        if kind != CashOutcomeKind.CHARGEBACK and (
            kind != CashOutcomeKind.REFUND_COMPLETED or name in doubts
        ):
            continue
        if payment in said.named and (
            kind == CashOutcomeKind.CHARGEBACK
            or not _another(name, said.named[payment])
        ):
            continue
        back += Decimal(amount)
    return back


def _another(name: str, returns: list[frozenset[tuple[str, str]]]) -> bool:
    """Whether this refund is another one than every standing return: each is
    named by a refund id, and none by this one. A name under a connection
    compares with that connection's ids; a bare id is the one account's."""
    connection, _, own = name.partition(":")
    if name.endswith(_ALONE):
        return False
    if not own:
        return all(ids and name not in {one for _, one in ids} for ids in returns)
    return all(
        any(theirs == connection for theirs, _ in ids) and (connection, own) not in ids
        for ids in returns
    )
