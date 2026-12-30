"""A payment asked of a provider, and what the provider then says of it.

What the money side calls; it books, Payments keeps the evidence. Nothing here
takes money from a notice: an answer is what the provider said when asked about
our reference.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from dotmac_kernel.money import Money, currency
from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session

from dotmac_payments import service
from dotmac_payments.accounts import account_connections
from dotmac_payments.contracts import (
    CashOutcomeKind,
    CashOutcomeState,
    ConfirmationSource,
    Conflict,
    ObserveCashOutcome,
    OpenPaymentIntent,
    PaymentIntentStatus,
    PaymentPurpose,
    RecordConfirmation,
    ReviewTransferProof,
    SubmitTransferProof,
)
from dotmac_payments.given_back import _FAILED, _doubts, _name, given_back
from dotmac_payments.models import (
    PaymentCashOutcome,
    PaymentChoice,
    PaymentConfirmation,
    PaymentIntent,
    PaymentTransferProof,
    ProviderPaymentId,
    TransferProofState,
)
from dotmac_payments.purposes import purpose_rule
from dotmac_payments.refunds import observe_cash_outcome
from dotmac_payments.reports import end_report

#: What every provider and every bank narration carries unchanged.
REFERENCE: Final = re.compile(r"[A-Za-z0-9.=-]{1,100}")
_PROVIDER: Final = (
    ConfirmationSource.PROVIDER_CALLBACK,
    ConfirmationSource.PROVIDER_RECONCILIATION,
)


@dataclass(frozen=True, slots=True)
class ProviderAsk:
    intent_id: UUID
    reference: str
    provider: str
    status: str
    requested: Money
    purpose: str
    target_reference: str | None
    payer_reference: str
    opened_at: datetime
    expires_at: datetime | None
    connection_id: UUID | None
    live: bool | None
    answered_at: datetime | None
    provider_state: str = ""
    account_mark: str | None = None


@dataclass(frozen=True, slots=True)
class Taken:
    #: "already", "paid", "late", "kept", "twice" or "currency_differs"
    verdict: str
    confirmation_id: UUID | None = None
    #: What may already prove this payment: the money is taken all the same,
    #: and a person is told.
    other_reference: str = ""


#: The provider twice didn't know the reference: it never got the request. Not
#: the provider's "failed"; it is still asked about, and late money is booked.
NOT_THERE: Final = "not_there"
#: The states in which an ask holds nothing back: a new payment may start.
GAVE_NOTHING: Final = ("failed", NOT_THERE)


def _intent_row(
    db: Session, scope: TenantScope, reference: str, *, lock: bool = False
) -> PaymentIntent | None:
    query = select(PaymentIntent).where(
        PaymentIntent.tenant_id == scope.tenant_id,
        PaymentIntent.reference == reference,
    )
    if lock:  # held, and read as it is now
        db.flush()
        query = query.with_for_update().execution_options(populate_existing=True)
    return db.scalar(query)


class AskUnsettled(ValueError):
    """An earlier ask for the same thing may still be paid."""

    code = "checking"


class AskUnderWay(ValueError):
    """Another payment for one of these invoices is under way."""

    code = "under_way"


class AskBeingPaid(ValueError):
    """Another press is asking for one of these invoices right now."""

    code = "being_paid"


def _hold_invoices(
    db: Session,
    scope: TenantScope,
    target_reference: str,
    documents: Sequence[UUID],
) -> None:
    """The one door of an ask: whoever holds an invoice holds it until the save,
    whether it is named alone or among others. A second press is refused, not
    queued."""
    named = {str(each) for each in documents}
    kind, _, value = target_reference.partition(":")
    if kind == "invoice":
        named.add(value)
    if not named or db.get_bind().dialect.name != "postgresql":
        return
    for each in sorted(named):
        held = db.scalar(
            text("SELECT pg_try_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"payments:paying:{scope.tenant_id}:{each}"},
        )
        if not held:
            raise AskBeingPaid


def _choices_with(
    db: Session, scope: TenantScope, document_ids: Sequence[UUID]
) -> tuple[str, ...]:
    """The targets of the choices that hold any of these invoices."""
    return tuple(
        db.scalars(
            select(PaymentChoice.target_reference)
            .where(
                PaymentChoice.tenant_id == scope.tenant_id,
                PaymentChoice.document_id.in_(tuple(document_ids)),
            )
            .distinct()
        )
    )


def _not_asked_elsewhere(
    db: Session,
    scope: TenantScope,
    others: set[str],
    doubtful: Callable[[str], bool] | None,
    since: datetime | None,
) -> None:
    """The same invoice under another name: in doubt, with the provider, or
    started a moment ago."""
    asks = [
        ask
        for other in sorted(others)
        for ask in open_asks(db, scope=scope, target_reference=other)
    ]
    if any(
        ask.provider_state == "unknown"
        or (
            ask.provider_state not in (*GAVE_NOTHING, "paid")
            and doubtful is not None
            and doubtful(ask.reference)
        )
        for ask in asks
    ):
        raise AskUnsettled
    if any(
        ask.provider_state in ("under_way", "paid")
        or (
            since is not None
            and ask.provider_state not in GAVE_NOTHING
            and ask.opened_at >= since
        )
        for ask in asks
    ):
        raise AskUnderWay


def open_provider_ask(
    db: Session,
    *,
    scope: TenantScope,
    reference: str,
    payer_reference: str,
    target_reference: str,
    pays_document: bool,
    provider: str,
    channel: str,
    amount: Money,
    connection_id: UUID | None = None,
    live: bool | None = None,
    account_mark: str | None = None,
    payer_mark: str | None = None,
    another_payer: bool = False,
    doubtful: Callable[[str], bool] | None = None,
    documents: Sequence[UUID] = (),
    also: Sequence[str] = (),
    since: datetime | None = None,
    seen: Collection[str] | None = None,
) -> UUID:
    """Keep what is asked, and by which connection. The caller commits.

    Nothing is asked of a provider under a new reference while an earlier ask
    for the same thing may be paid: one noted "unknown", or one ``doubtful``
    (sent without an answer) that nobody has since said failed.

    ``documents``: the invoices this ask pays by name; ``also``: the targets
    that name one of them alone. A target that is none of ``also`` is a choice,
    and what it holds is kept. An online ask is refused while one of them is
    asked for under another target and in doubt, under way, or opened at or
    after ``since``.

    No two presses ask for one invoice at once. ``seen``: the references the
    caller looked at; one opened since ``since`` that is not among them was
    made meanwhile, and nothing more is asked."""
    if REFERENCE.fullmatch(reference) is None:
        raise Conflict("a payment reference is letters, digits, '.', '=' and '-'")
    purpose = (
        PaymentPurpose.INVOICE_SETTLEMENT
        if pays_document
        else PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT
    )
    # refused before anything goes to a provider
    rule = purpose_rule(purpose.value)
    if rule is None:
        raise Conflict("nobody takes this kind of payment now")
    if rule.check is not None and rule.check(db, scope, amount):
        raise Conflict("this payment can't be asked for now")
    _hold_invoices(db, scope, target_reference, documents)
    if channel == "ONLINE":
        for ask in open_asks(db, scope=scope, target_reference=target_reference):
            if (
                seen is not None
                and since is not None
                and ask.reference not in seen
                and ask.provider_state not in GAVE_NOTHING
                and ask.opened_at >= since
            ):
                raise AskBeingPaid
            if ask.provider_state == "unknown" or (
                ask.provider_state not in (*GAVE_NOTHING, "paid")
                and doubtful is not None
                and doubtful(ask.reference)
            ):
                raise AskUnsettled
        if documents:
            others = {*also, *_choices_with(db, scope, documents)}
            _not_asked_elsewhere(
                db, scope, others - {target_reference}, doubtful, since
            )
    if (
        documents
        and target_reference not in also
        and target_reference not in _choices_with(db, scope, documents)
    ):
        for document_id in dict.fromkeys(documents):
            db.add(
                PaymentChoice(
                    tenant_id=scope.tenant_id,
                    target_reference=target_reference,
                    document_id=document_id,
                )
            )
    row = service.open_payment_intent(
        db,
        scope=scope,
        command=OpenPaymentIntent(
            reference=reference,
            payer_reference=payer_reference,
            provider_type=provider,
            channel=channel,
            requested=amount,
            purpose=purpose,
            target_reference=target_reference,
        ),
    )
    row.connection_id, row.live = connection_id, live
    row.payer_mark, row.another_payer = payer_mark, another_payer
    row.account_mark = account_mark
    db.flush()
    return row.id


def provider_ask(
    db: Session, *, scope: TenantScope, reference: str, lock: bool = False
) -> ProviderAsk | None:
    """With ``lock``: the ask's row is held and read again."""
    row = _intent_row(db, scope, reference, lock=lock)
    if row is None:
        return None
    return ProviderAsk(
        row.id,
        row.reference,
        row.provider_type,
        row.status.value,
        Money.of(row.requested_amount, currency(row.currency_code)),
        str(row.purpose),
        row.target_reference,
        row.payer_reference,
        row.opened_at,
        row.expires_at,
        row.connection_id,
        row.live,
        row.answered_at,
        row.provider_state or "",
        row.account_mark,
    )


@dataclass(frozen=True, slots=True)
class OpenAsk:
    reference: str
    requested: Money
    opened_at: datetime
    provider_state: str
    payer_mark: str
    #: when a proof of a transfer for it was sent and still waits
    slip_since: datetime | None = None


def open_asks(
    db: Session,
    *,
    scope: TenantScope,
    target_reference: str,
    document_id: UUID | None = None,
) -> list[OpenAsk]:
    """The asks still waiting for one thing to be paid, newest first; with
    ``document_id`` also those of the choices that hold that invoice."""
    return open_asks_many(db, scope=scope, wanted=((target_reference, document_id),))[0]


def _targets_of(
    db: Session, scope: TenantScope, wanted: Sequence[tuple[str, UUID | None]]
) -> list[set[str]]:
    """Per thing asked about, the targets that name it: its own, and with an
    invoice those of the choices that hold it. One read for all of them."""
    held: dict[UUID, set[str]] = {}
    documents = tuple({one for _, one in wanted if one is not None})
    if documents:
        for document_id, target in db.execute(
            select(PaymentChoice.document_id, PaymentChoice.target_reference).where(
                PaymentChoice.tenant_id == scope.tenant_id,
                PaymentChoice.document_id.in_(documents),
            )
        ).tuples():
            held.setdefault(document_id, set()).add(target)
    return [
        {target, *(held.get(document_id, set()) if document_id else set())}
        for target, document_id in wanted
    ]


def open_asks_many(
    db: Session,
    *,
    scope: TenantScope,
    wanted: Sequence[tuple[str, UUID | None]],
) -> list[list[OpenAsk]]:
    """`open_asks` of many things at once, in the order asked."""
    targets = _targets_of(db, scope, wanted)
    every = tuple(set().union(*targets)) if targets else ()
    if not every:
        return [[] for _ in wanted]
    rows = db.scalars(
        select(PaymentIntent)
        .where(
            PaymentIntent.tenant_id == scope.tenant_id,
            PaymentIntent.target_reference.in_(every),
            PaymentIntent.status == PaymentIntentStatus.PENDING,
        )
        .order_by(PaymentIntent.opened_at.desc())
    ).all()
    proof = PaymentTransferProof
    slips = dict(
        db.execute(
            select(proof.intent_id, proof.declared_at).where(
                proof.tenant_id == scope.tenant_id,
                proof.state == TransferProofState.SUBMITTED,
                proof.intent_id.in_([row.id for row in rows]),
            )
        ).tuples()
    )
    asks = [
        (
            row.target_reference,
            OpenAsk(
                row.reference,
                Money.of(row.requested_amount, currency(row.currency_code)),
                service._utc_moment(row.opened_at),
                row.provider_state or "",
                row.payer_mark or "",
                None if row.id not in slips else service._utc_moment(slips[row.id]),
            ),
        )
        for row in rows
    ]
    return [[ask for target, ask in asks if target in mine] for mine in targets]


def confirmations_for(
    db: Session, *, scope: TenantScope, target: str, document_id: UUID
) -> tuple[UUID, ...]:
    """The confirmed payments for one invoice: its own, and those of the choices
    that hold it."""
    targets = _targets_of(db, scope, ((target, document_id),))[0]
    intent, told = PaymentIntent, PaymentConfirmation
    return tuple(
        db.scalars(
            select(told.id)
            .join(
                intent,
                (told.tenant_id == intent.tenant_id) & (told.intent_id == intent.id),
            )
            .where(
                intent.tenant_id == scope.tenant_id,
                intent.target_reference.in_(tuple(targets)),
            )
        )
    )


def received_for(
    db: Session,
    *,
    scope: TenantScope,
    wanted: Sequence[tuple[str, UUID | None]],
) -> list[list[tuple[Money, Money, tuple[UUID, ...]]]]:
    """``(received, asked, chosen)`` of each confirmed payment for each thing
    asked about, as `open_asks_many` names them; ``chosen`` are the invoices of
    a payment for several."""
    targets = _targets_of(db, scope, wanted)
    every = tuple(set().union(*targets)) if targets else ()
    if not every:
        return [[] for _ in wanted]
    chosen: dict[str, list[UUID]] = {}
    for named, document_id in db.execute(
        select(PaymentChoice.target_reference, PaymentChoice.document_id).where(
            PaymentChoice.tenant_id == scope.tenant_id,
            PaymentChoice.target_reference.in_(every),
        )
    ).tuples():
        chosen.setdefault(named, []).append(document_id)
    intent, told = PaymentIntent, PaymentConfirmation
    found = [
        (
            target,
            (
                Money.of(confirmed, currency(code)),
                Money.of(requested, currency(code)),
                tuple(chosen.get(target, ())),
            ),
        )
        for target, confirmed, requested, code in db.execute(
            select(
                intent.target_reference,
                told.confirmed_amount,
                intent.requested_amount,
                intent.currency_code,
            )
            .join(
                told,
                (told.tenant_id == intent.tenant_id) & (told.intent_id == intent.id),
            )
            .where(
                intent.tenant_id == scope.tenant_id,
                intent.target_reference.in_(every),
            )
        ).tuples()
    ]
    return [[pair for target, pair in found if target in mine] for mine in targets]


def confirmed_ids(
    db: Session, *, scope: TenantScope, target_reference: str
) -> list[UUID]:
    """The confirmations of one thing's asks: money the bank has said it took."""
    return list(
        db.scalars(
            select(PaymentConfirmation.id)
            .join(PaymentIntent, PaymentIntent.id == PaymentConfirmation.intent_id)
            .where(
                PaymentConfirmation.tenant_id == scope.tenant_id,
                PaymentIntent.tenant_id == scope.tenant_id,
                PaymentIntent.target_reference == target_reference,
            )
        )
    )


def paid_by_another(db: Session, *, scope: TenantScope, reference: str) -> str:
    """ "another" where the money answers an ask somebody else than the customer
    started, else ""."""
    row = _intent_row(db, scope, reference)
    return "another" if row is not None and row.another_payer else ""


def _lock_payer(db: Session, scope: TenantScope, payer_reference: str) -> None:
    """Two roads for one payer take their turn before either looks for the
    other's money. Locked in one order, so that they cannot wait on each other."""
    db.execute(
        select(PaymentIntent.id)
        .where(
            PaymentIntent.tenant_id == scope.tenant_id,
            PaymentIntent.payer_reference == payer_reference,
        )
        .order_by(PaymentIntent.id)
        .with_for_update()
    )


def keep_confirmation(
    db: Session,
    *,
    scope: TenantScope,
    reference: str,
    payer_reference: str,
    provider: str,
    amount: Money,
    paid_at: datetime,
    connection_id: UUID | None,
    live: bool | None,
    payment_id: str = "",
) -> None:
    """Money the provider holds that no ask of ours stands for (another
    currency, a person said whose it is): kept as a confirmation all the same,
    so that it can be refunded and a payout finds it. The caller books it."""
    held = db.scalar(
        select(PaymentConfirmation.id).where(
            PaymentConfirmation.tenant_id == scope.tenant_id,
            PaymentConfirmation.provider_type == provider.upper(),
            PaymentConfirmation.external_reference == reference,
        )
    )
    if held is not None:
        return
    taken = _intent_row(db, scope, reference) is not None
    intent = service.open_payment_intent(
        db,
        scope=scope,
        command=OpenPaymentIntent(
            reference=f"kept-{reference}"[:120] if taken else reference,
            payer_reference=payer_reference,
            provider_type=provider,
            channel="ONLINE",
            requested=amount,
            purpose=PaymentPurpose.ACCOUNT_CREDIT_DEPOSIT,
            target_reference=payer_reference,
        ),
    )
    # which merchant account holds it, for what is said of it later
    intent.connection_id = connection_id
    # and whether it is live money: a later notice of it is compared with this
    intent.live = live
    service.record_confirmation(
        db,
        scope=scope,
        command=RecordConfirmation(
            intent_id=intent.id,
            source=ConfirmationSource.PROVIDER_RECONCILIATION,
            external_reference=reference,
            confirmed=amount,
            observed_at=paid_at,
            provider_payment_id=payment_id,
        ),
    )


def payment_said(
    db: Session, *, scope: TenantScope, provider: str, reference: str, payment_id: str
) -> str:
    """What the provider's own id of a payment says of what is kept: "same",
    this payment is in under this reference; "another", the reference holds
    another payment or the id another reference; "", nothing: none is kept, or
    one side has no id."""
    if not payment_id:
        return ""
    said = payment_id[:160]
    of = (
        select(
            PaymentConfirmation.external_reference,
            ProviderPaymentId.provider_payment_id,
        )
        .join(
            ProviderPaymentId,
            (ProviderPaymentId.tenant_id == PaymentConfirmation.tenant_id)
            & (ProviderPaymentId.confirmation_id == PaymentConfirmation.id),
        )
        .where(
            PaymentConfirmation.tenant_id == scope.tenant_id,
            PaymentConfirmation.provider_type == provider.strip().upper(),
            or_(
                PaymentConfirmation.external_reference == reference,
                ProviderPaymentId.provider_payment_id == said,
            ),
        )
    )
    found = [(kept, held) for kept, held in db.execute(of)]
    if not found:
        return ""
    return "same" if found == [(reference, said)] else "another"


def _held_by_provider(
    db: Session, scope: TenantScope, provider: str, reference: str
) -> tuple[UUID, Decimal] | None:
    """The confirmation the provider itself stands for. One an ask got from a
    slip or by hand is not that."""
    row = db.execute(
        select(PaymentConfirmation.id, PaymentConfirmation.confirmed_amount).where(
            PaymentConfirmation.tenant_id == scope.tenant_id,
            PaymentConfirmation.provider_type == provider.upper(),
            PaymentConfirmation.external_reference == reference,
            PaymentConfirmation.source.in_(_PROVIDER),
        )
    ).first()
    return None if row is None else (row[0], row[1])


def held_from(
    db: Session, *, scope: TenantScope, provider: str, reference: str
) -> bool:
    """Whether money the provider holds under this reference is recorded."""
    return _held_by_provider(db, scope, provider, reference) is not None


def _matched(
    db: Session,
    scope: TenantScope,
    reference: str,
    provider: str,
    connection_id: UUID | None,
    currency_code: str,
    bare: str,
) -> tuple[UUID, str] | None:
    """The one confirmation a word about money given back is about: the same
    provider and currency, held by the provider's one merchant account through
    whichever of its connections (D-2061). A connection not said to be the
    account matches what it brought in itself; then a payment with no
    connection on record is not guessed, and the one that already holds a word
    under this refund's ``bare`` id is that refund's."""
    if connection_id is None:
        return None
    of = (
        select(PaymentConfirmation.id, PaymentConfirmation.provider_type)
        .join(PaymentIntent, PaymentIntent.id == PaymentConfirmation.intent_id)
        .where(
            PaymentIntent.tenant_id == scope.tenant_id,
            PaymentConfirmation.tenant_id == scope.tenant_id,
            # the provider's own reference, however the money was kept
            PaymentConfirmation.external_reference == reference,
            PaymentConfirmation.provider_type == provider.strip().upper(),
            PaymentConfirmation.currency_code == currency_code,
        )
        .limit(2)
    )
    if connection_id in account_connections(db, scope, provider):
        # one account: the reference is one payment, whoever brought it in
        found = db.execute(of).all()
    else:
        found = db.execute(of.where(PaymentIntent.connection_id == connection_id)).all()
    if not found:
        said = select(PaymentCashOutcome.confirmation_id).where(
            PaymentCashOutcome.tenant_id == scope.tenant_id,
            PaymentCashOutcome.outcome_reference.in_((bare, bare + _FAILED)),
        )
        found = db.execute(
            of.where(
                PaymentIntent.connection_id.is_(None),
                PaymentConfirmation.id.in_(said),
            )
        ).all()
    return (found[0][0], found[0][1]) if len(found) == 1 else None


def held_elsewhere(
    db: Session,
    *,
    scope: TenantScope,
    provider: str,
    reference: str,
    connection_id: UUID,
) -> bool:
    """Whether money under this reference is recorded as held through another
    merchant account of the provider."""
    return (
        db.scalar(
            select(PaymentConfirmation.id)
            .join(PaymentIntent, PaymentIntent.id == PaymentConfirmation.intent_id)
            .where(
                PaymentConfirmation.tenant_id == scope.tenant_id,
                PaymentIntent.tenant_id == scope.tenant_id,
                PaymentConfirmation.provider_type == provider.strip().upper(),
                PaymentConfirmation.external_reference == reference,
                PaymentIntent.connection_id != connection_id,
            )
            .limit(1)
        )
        is not None
    )


def _word_name(
    db: Session,
    scope: TenantScope,
    confirmation_id: UUID,
    connection_id: UUID | None,
    outcome_reference: str,
    paired: bool,
    provider: str,
) -> str:
    """The name a refund's words are kept under: the provider's own id, the
    same through every connection of the one account. One kept before under a
    connection's name keeps it; a connection not said to be the account keeps
    its own, "{connection}:{id}"."""
    bare = _name(outcome_reference, paired)
    if not paired:
        return bare
    for held in db.scalars(
        select(PaymentCashOutcome.outcome_reference).where(
            PaymentCashOutcome.tenant_id == scope.tenant_id,
            PaymentCashOutcome.confirmation_id == confirmation_id,
            PaymentCashOutcome.outcome_reference.is_not(None),
        )
    ):
        name = str(held).removesuffix(_FAILED)
        head, _, tail = name.partition(":")
        if name == bare or (len(head) == 36 and tail == bare):
            return name
    # the same id already on another payment: never one name for two
    if connection_id in account_connections(db, scope, provider) and not db.scalar(
        select(PaymentCashOutcome.id)
        .where(
            PaymentCashOutcome.tenant_id == scope.tenant_id,
            PaymentCashOutcome.provider_type == provider.strip().upper(),
            PaymentCashOutcome.outcome_reference.in_((bare, bare + _FAILED)),
        )
        .limit(1)
    ):
        return bare
    return _name(f"{connection_id}:{outcome_reference}", True)


@dataclass(frozen=True, slots=True)
class RefundWord:
    """What a report keeps of one word: the row and the provider's own id."""

    outcome_id: UUID | None
    provider_ref: str | None


def refund_word(
    db: Session,
    *,
    scope: TenantScope,
    reference: str,
    provider: str,
    connection_id: UUID | None,
    currency_code: str,
    outcome_reference: str,
    paired: bool,
    failed: bool,
) -> RefundWord:
    """Asked after ``take_provider_refund``."""
    ref = None
    if paired and connection_id is not None:
        theirs = account_connections(db, scope, provider)
        whose = provider.strip().upper() if connection_id in theirs else connection_id
        ref = f"refund:{whose}:{outcome_reference}"
    bare = _name(outcome_reference, paired)
    held = _matched(db, scope, reference, provider, connection_id, currency_code, bare)
    if held is None:
        return RefundWord(None, ref)
    name = _word_name(
        db, scope, held[0], connection_id, outcome_reference, paired, provider
    )
    found = db.scalar(
        select(PaymentCashOutcome.id).where(
            PaymentCashOutcome.tenant_id == scope.tenant_id,
            PaymentCashOutcome.confirmation_id == held[0],
            PaymentCashOutcome.outcome_reference == name + (_FAILED if failed else ""),
        )
    )
    return RefundWord(found, ref)


def refund_in_doubt(
    db: Session,
    *,
    scope: TenantScope,
    reference: str,
    provider: str,
    connection_id: UUID | None,
    currency_code: str,
    outcome_reference: str,
    paired: bool,
) -> str | None:
    """Whether the words about this refund contradict each other, and how
    (``_doubts``). Asked after ``take_provider_refund``."""
    bare = _name(outcome_reference, paired)
    held = _matched(db, scope, reference, provider, connection_id, currency_code, bare)
    if held is None:
        return None
    rows = db.execute(
        select(
            PaymentCashOutcome.kind,
            PaymentCashOutcome.amount,
            PaymentCashOutcome.outcome_reference,
        ).where(
            PaymentCashOutcome.tenant_id == scope.tenant_id,
            PaymentCashOutcome.confirmation_id == held[0],
            PaymentCashOutcome.outcome_reference.is_not(None),
        )
    ).all()
    name = _word_name(
        db, scope, held[0], connection_id, outcome_reference, paired, provider
    )
    return _doubts(rows).get(name)


def taken_back_in_full(
    db: Session, *, scope: TenantScope, provider: str, reference: str
) -> bool:
    """Whether what was taken back from that money makes up its amount."""
    held = _held_by_provider(db, scope, provider, reference)
    if held is None:
        return False
    said = given_back(
        db, scope.tenant_id, provider=provider, confirmation_id=held[0]
    ).get(held[0], Decimal(0))
    bounced = db.scalars(
        select(PaymentCashOutcome.amount).where(
            PaymentCashOutcome.tenant_id == scope.tenant_id,
            PaymentCashOutcome.confirmation_id == held[0],
            PaymentCashOutcome.kind == CashOutcomeKind.BOUNCE,
            PaymentCashOutcome.state == CashOutcomeState.OBSERVED,
        )
    ).all()
    return said + sum(bounced, Decimal(0)) >= held[1]


def _like_it(
    db: Session,
    scope: TenantScope,
    payer_reference: str,
    amount: Money,
    day: datetime,
    sources: tuple[ConfirmationSource, ...],
    within: timedelta,
) -> str:
    """The reference of another confirmation of the same payer, amount and
    currency ``within`` that long; "" if there is none, or none is asked."""
    if within <= timedelta(0):
        return ""
    found = db.scalar(
        select(PaymentConfirmation.external_reference)
        .join(PaymentIntent, PaymentIntent.id == PaymentConfirmation.intent_id)
        .where(
            PaymentConfirmation.tenant_id == scope.tenant_id,
            PaymentIntent.tenant_id == scope.tenant_id,
            PaymentIntent.payer_reference == payer_reference,
            PaymentConfirmation.source.in_(sources),
            PaymentConfirmation.currency_code == amount.currency.code,
            PaymentConfirmation.confirmed_amount == amount.amount,
            PaymentConfirmation.observed_at >= day - within,
            PaymentConfirmation.observed_at <= day + within,
        )
        .limit(1)
    )
    return found or ""


def take_provider_answer(
    db: Session,
    *,
    scope: TenantScope,
    reference: str,
    amount: Decimal,
    currency_code: str,
    paid_at: datetime,
    stands: timedelta,
    same_payment: timedelta,
    payment_id: str = "",
) -> Taken:
    """The provider says it took this money for one of our references.

    ``same_payment``: how far apart a slip or hand entry and this may lie and
    be worth a look. "twice": this ask is already confirmed by other money, so
    the caller keeps this one on a confirmation of its own. ``paid_at`` is the provider's day of payment. After the ask expired or has
    stood longer than ``stands`` the money is "late": the customer's all the
    same, but for the caller to keep unused. The caller commits."""
    row = _intent_row(db, scope, reference)
    if row is None:
        raise Conflict("no payment was asked under this reference")
    # two workers, or a slip accepted meanwhile, take their turn here
    _lock_payer(db, scope, row.payer_reference)
    db.refresh(row, with_for_update=True)
    if row.status is PaymentIntentStatus.CONFIRMED:
        held = db.execute(
            select(
                PaymentConfirmation.id,
                PaymentConfirmation.external_reference,
                PaymentConfirmation.source,
            ).where(
                PaymentConfirmation.tenant_id == scope.tenant_id,
                PaymentConfirmation.intent_id == row.id,
            )
        ).first()
        if held is not None and held[1] == reference and held[2] in _PROVIDER:
            return Taken("already", held[0])
        return Taken("twice", None, "" if held is None else held[1])
    if currency_code != row.currency_code:
        return Taken("currency_differs")
    said = Money.of(amount, currency(currency_code))
    other = _like_it(
        db,
        scope,
        row.payer_reference,
        said,
        paid_at,
        # a slip, or money a person entered from the bank line
        (ConfirmationSource.TRANSFER_PROOF, ConfirmationSource.MANUAL),
        same_payment,
    )
    opened = service._utc_moment(row.opened_at)
    at = service._utc_moment(paid_at)
    late = (
        row.status is not PaymentIntentStatus.PENDING
        or (row.expires_at is not None and at > service._utc_moment(row.expires_at))
        or at - opened > stands
    )
    confirmation = service.record_confirmation(
        db,
        scope=scope,
        command=RecordConfirmation(
            intent_id=row.id,
            # always by the provider's answer to our question
            source=ConfirmationSource.PROVIDER_RECONCILIATION,
            external_reference=reference,
            confirmed=said,
            observed_at=paid_at,
            late=late,
            provider_payment_id=payment_id,
        ),
    )
    return Taken("late" if late else "paid", confirmation.id, other)


def take_provider_refund(
    db: Session,
    *,
    scope: TenantScope,
    reference: str,
    failed: bool,
    amount: Decimal,
    currency_code: str,
    outcome_reference: str,
    refund_reference: str | None,
    provider: str,
    connection_id: UUID | None,
    paired: bool = True,
) -> bool | None:
    """Keep what the provider says of a refund. True only when it is the refund
    ordered here, done as ordered; anything else is for a person. None: said
    before, and the other word about this refund has come since. ``paired``
    false: the provider said no reference of the refund, and
    ``outcome_reference`` is the message's own."""
    bare = _name(outcome_reference, paired)
    held = _matched(db, scope, reference, provider, connection_id, currency_code, bare)
    if held is None:
        return False
    said = _word_name(
        db, scope, held[0], connection_id, outcome_reference, paired, provider
    )
    # "failed" after "processed", or before it, is a second row, not a conflict
    mine, other = (said + _FAILED, said) if failed else (said, said + _FAILED)
    outcome = observe_cash_outcome(
        db,
        scope=scope,
        command=ObserveCashOutcome(
            confirmation_id=held[0],
            kind=(
                CashOutcomeKind.REFUND_FAILED
                if failed
                else CashOutcomeKind.REFUND_COMPLETED
            ),
            amount=Money.of(amount, currency(currency_code)),
            provider_type=held[1],
            outcome_reference=mine,
            # one made on the provider's own page carries no note of ours: kept
            # as a refund nobody ordered here, for a person (D-1415)
            refund_reference=(refund_reference or outcome_reference)[:64],
        ),
    )
    later = db.scalar(
        select(PaymentCashOutcome.id).where(
            PaymentCashOutcome.tenant_id == scope.tenant_id,
            PaymentCashOutcome.confirmation_id == held[0],
            PaymentCashOutcome.outcome_reference == other,
            PaymentCashOutcome.recorded_at > outcome.recorded_at,
        )
    )
    if later is not None:
        return None
    return (
        not failed
        and outcome.state is CashOutcomeState.OBSERVED
        and outcome.instruction_id is not None
    )


def asks_to_check(
    db: Session,
    *,
    scope: TenantScope,
    opened_before: datetime,
    opened_after: datetime,
    limit: int = 200,
) -> tuple[str, ...]:
    """References still waiting for money, the least recently asked first."""
    return tuple(
        db.scalars(
            select(PaymentIntent.reference)
            .where(
                PaymentIntent.tenant_id == scope.tenant_id,
                PaymentIntent.status == PaymentIntentStatus.PENDING,
                # only what a provider can be asked about
                PaymentIntent.channel == "ONLINE",
                PaymentIntent.opened_at <= opened_before,
                # one nobody knows about yet is asked however old it is
                or_(
                    PaymentIntent.opened_at >= opened_after,
                    PaymentIntent.provider_state == "unknown",
                    # said not taken: asked the usual days from then
                    PaymentIntent.not_there_at >= opened_after,
                ),
            )
            .order_by(
                PaymentIntent.last_asked_at.asc().nulls_first(),
                PaymentIntent.opened_at,
            )
            .limit(limit)
        )
    )


def expire_old_asks(
    db: Session,
    *,
    scope: TenantScope,
    opened_before: datetime,
    now: datetime,
    limit: int = 500,
) -> int:
    """End the asks that have stood their time. One with a slip waiting to be
    looked at, money the provider says is under way or paid, or an outcome not
    known yet, stays. Money
    that still comes for an ended ask is kept unused, as ever."""
    slip = select(PaymentTransferProof.intent_id).where(
        PaymentTransferProof.tenant_id == scope.tenant_id,
        PaymentTransferProof.state == TransferProofState.SUBMITTED,
    )
    rows = db.scalars(
        select(PaymentIntent)
        .where(
            PaymentIntent.tenant_id == scope.tenant_id,
            PaymentIntent.status == PaymentIntentStatus.PENDING,
            PaymentIntent.opened_at < opened_before,
            or_(
                PaymentIntent.provider_state.is_(None),
                PaymentIntent.provider_state.not_in(("under_way", "paid", "unknown")),
            ),
            or_(PaymentIntent.expires_at.is_(None), PaymentIntent.expires_at <= now),
            or_(
                PaymentIntent.not_there_at.is_(None),
                PaymentIntent.not_there_at < opened_before,
            ),
            PaymentIntent.id.not_in(slip),
        )
        .order_by(PaymentIntent.opened_at)
        .limit(limit)
        .with_for_update()
    ).all()
    for row in rows:
        if row.expires_at is None:
            row.expires_at = opened_before
        service.expire_payment_intent(db, scope=scope, intent_id=row.id, now=now)
    return len(rows)


def waiting_money(
    db: Session, *, scope: TenantScope, payer_references: tuple[str, ...]
) -> tuple[tuple[UUID, str], ...]:
    """(id, reference) of these payers' asks with a slip to look at, or money
    the provider says is under way or paid, or an outcome not known, that is not booked yet."""
    slip = select(PaymentTransferProof.intent_id).where(
        PaymentTransferProof.tenant_id == scope.tenant_id,
        PaymentTransferProof.state == TransferProofState.SUBMITTED,
    )
    return tuple(
        (row_id, reference)
        for row_id, reference in db.execute(
            select(PaymentIntent.id, PaymentIntent.reference)
            .where(
                PaymentIntent.tenant_id == scope.tenant_id,
                PaymentIntent.status == PaymentIntentStatus.PENDING,
                PaymentIntent.payer_reference.in_(payer_references),
                or_(
                    PaymentIntent.provider_state.in_(("under_way", "paid", "unknown")),
                    PaymentIntent.id.in_(slip),
                ),
            )
            .order_by(PaymentIntent.opened_at)
        )
    )


def note_asked(
    db: Session, *, scope: TenantScope, reference: str, answered: bool
) -> None:
    row = _intent_row(db, scope, reference)
    if row is not None:
        at = datetime.now(UTC)
        row.last_asked_at = at
        if answered:
            row.answered_at = at
        db.flush()


def submit_slip(
    db: Session,
    *,
    scope: TenantScope,
    intent_id: UUID,
    amount: Money,
    bank_reference: str,
    document: str,
    sent_on: date | None = None,
    sent_from: str = "",
) -> UUID:
    return service.submit_transfer_proof(
        db,
        scope=scope,
        command=SubmitTransferProof(
            intent_id,
            amount,
            document,
            bank_reference,
            sent_on=sent_on,
            sent_from=sent_from,
        ),
    ).id


def slip_waits_for(
    db: Session,
    *,
    scope: TenantScope,
    target_references: tuple[str, ...],
    document_id: UUID | None = None,
) -> bool:
    """A transfer slip for one of these is in and nobody has looked at it. With
    ``document_id``, also for the choices that hold that invoice."""
    if document_id is not None:
        target_references = (
            *target_references,
            *_choices_with(db, scope, (document_id,)),
        )
    return (
        db.scalar(
            select(PaymentTransferProof.id)
            .join(PaymentIntent, PaymentIntent.id == PaymentTransferProof.intent_id)
            .where(
                PaymentTransferProof.tenant_id == scope.tenant_id,
                PaymentTransferProof.state == TransferProofState.SUBMITTED,
                PaymentIntent.tenant_id == scope.tenant_id,
                PaymentIntent.target_reference.in_(target_references),
            )
            .limit(1)
        )
        is not None
    )


def slip_waiting(
    db: Session, *, scope: TenantScope, proof_id: UUID
) -> tuple[Money, str, str] | None:
    """(amount, reference of its ask, payer) of a slip."""
    row = db.execute(
        select(
            PaymentTransferProof.declared_amount,
            PaymentTransferProof.currency_code,
            PaymentIntent.reference,
            PaymentIntent.payer_reference,
        )
        .join(PaymentIntent, PaymentIntent.id == PaymentTransferProof.intent_id)
        .where(
            PaymentTransferProof.tenant_id == scope.tenant_id,
            PaymentTransferProof.id == proof_id,
        )
    ).first()
    if row is None:
        return None
    return Money.of(row[0], currency(row[1])), row[2], row[3]


def accept_slip(
    db: Session,
    *,
    scope: TenantScope,
    proof_id: UUID,
    reviewer: str,
    received_at: datetime,
    same_payment: timedelta,
) -> Taken:
    """Accept a slip found on the bank line: the money is there, so it is
    taken. ``other_reference``: a provider payment that may be the same money,
    for a person to look at. "kept": the ask was already confirmed, so the slip
    has a confirmation of its own."""
    found = slip_waiting(db, scope=scope, proof_id=proof_id)
    if found is None:
        raise Conflict("transfer slip not found")
    amount, reference, payer = found
    _lock_payer(db, scope, payer)
    other = _like_it(db, scope, payer, amount, received_at, _PROVIDER, same_payment)
    row = _intent_row(db, scope, reference)
    if row is not None and row.status is PaymentIntentStatus.CONFIRMED:
        proof = db.get(PaymentTransferProof, proof_id)
        assert proof is not None
        if proof.state is not TransferProofState.SUBMITTED:
            raise Conflict("transfer proof has already been reviewed")
        kept = f"{service.SLIP_SPACE}{proof.submitted_reference}"
        keep_confirmation(
            db,
            scope=scope,
            reference=kept,
            payer_reference=payer,
            provider=row.provider_type,
            amount=amount,
            paid_at=received_at,
            # a bank transfer: no merchant account holds it
            connection_id=None,
            live=None,
        )
        proof.state = TransferProofState.ACCEPTED
        proof.reviewer = reviewer
        proof.reviewed_at = received_at
        db.flush()
        confirmation = db.scalar(
            select(PaymentConfirmation.id).where(
                PaymentConfirmation.tenant_id == scope.tenant_id,
                PaymentConfirmation.provider_type == row.provider_type.upper(),
                PaymentConfirmation.external_reference == kept,
            )
        )
        return Taken("kept", confirmation, other or reference)
    proof = service.review_transfer_proof(
        db,
        scope=scope,
        command=ReviewTransferProof(proof_id, True, reviewer, reviewed_at=received_at),
    )
    confirmation = db.scalar(
        select(PaymentConfirmation.id).where(
            PaymentConfirmation.tenant_id == scope.tenant_id,
            PaymentConfirmation.intent_id == proof.intent_id,
        )
    )
    return Taken("paid", confirmation, other)


def reject_slip(
    db: Session, *, scope: TenantScope, proof_id: UUID, reviewer: str, reason: str
) -> None:
    service.review_transfer_proof(
        db,
        scope=scope,
        command=ReviewTransferProof(proof_id, False, reviewer, reason),
    )


def note_not_there(
    db: Session,
    *,
    scope: TenantScope,
    reference: str,
    there: bool,
    apart: timedelta,
) -> bool:
    """A provider that doesn't know the reference of an ask in doubt. True the
    second time, ``apart`` or more after the first: it never got the request.
    It is asked about the usual days from that second time."""
    row = _intent_row(db, scope, reference)
    if row is None:
        return False
    at = datetime.now(UTC)
    first = None if there else row.not_there_at
    if first is not None:
        if at - service._utc_moment(first) < apart:
            return False
        row.not_there_at = at
        db.flush()
        return True
    row.not_there_at = None if there else at
    db.flush()
    return False


def asked_twice(db: Session, *, scope: TenantScope, reference: str) -> str:
    """The reference of another ask for the same thing that is paid too, where
    one of the two had been given up as never received; else ""."""
    row = _intent_row(db, scope, reference)
    if row is None:
        return ""
    others = db.scalars(
        select(PaymentIntent).where(
            PaymentIntent.tenant_id == scope.tenant_id,
            PaymentIntent.target_reference == row.target_reference,
            PaymentIntent.id != row.id,
            PaymentIntent.status == PaymentIntentStatus.CONFIRMED,
        )
    )
    for other in others:
        if row.not_there_at is not None or other.not_there_at is not None:
            return other.reference
    return ""


def keep_asking(db: Session, *, scope: TenantScope, reference: str) -> None:
    """A person said it was not taken: the provider is still asked, the usual
    days from now, so money that does come is found."""
    row = _intent_row(db, scope, reference)
    if row is not None:
        row.not_there_at = datetime.now(UTC)
        db.flush()


def note_provider_state(
    db: Session, *, scope: TenantScope, reference: str, state: str
) -> None:
    row = _intent_row(db, scope, reference)
    if row is not None and state:
        row.provider_state = state[:16]
        db.flush()
        _show_doubt(db, scope, row, state)


def _show_doubt(db: Session, scope: TenantScope, row: Any, state: str) -> None:
    """The provider's "paid" or "failed", or its not knowing the reference
    twice, ends what a person was shown of an outcome that was not known
    (``money_flows`` shows it, after its days)."""
    if state not in ("paid", *GAVE_NOTHING):
        return
    kind, _, account = str(row.payer_reference).partition(":")
    end_report(
        db,
        scope=scope,
        said_key=f"not_known:{row.reference}",
        outcome={"failed": "not_paid", NOT_THERE: NOT_THERE}.get(
            state, "booked_to_customer"
        ),
        note="The provider twice did not know it."
        if state == NOT_THERE
        else "The provider answered.",
        billing_account_id=UUID(account)
        if state == "paid" and kind == "account"
        else None,
    )


def provider_has_payment(
    db: Session,
    *,
    scope: TenantScope,
    target_references: tuple[str, ...],
    stands: timedelta,
    document_id: UUID | None = None,
) -> bool:
    """The provider says it has a payment for one of these, under way or paid,
    or an outcome is not known, and it is not on the account yet. One merely
    opened does not count, and one older than ``stands`` no longer does. With
    ``document_id``, also for the choices that hold that invoice."""
    if document_id is not None:
        target_references = (
            *target_references,
            *_choices_with(db, scope, (document_id,)),
        )
    return (
        db.scalar(
            select(PaymentIntent.id)
            .where(
                PaymentIntent.tenant_id == scope.tenant_id,
                PaymentIntent.status == PaymentIntentStatus.PENDING,
                PaymentIntent.target_reference.in_(target_references),
                PaymentIntent.provider_state.in_(("under_way", "paid", "unknown")),
                PaymentIntent.opened_at >= datetime.now(UTC) - stands,
            )
            .limit(1)
        )
        is not None
    )
