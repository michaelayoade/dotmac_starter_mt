"""What a provider (Paystack, Flutterwave, Remita) paid out in one sum.

Saved as it was said, whether or not it fits: what does not is on the
exceptions page (`money_checks`), not refused. Money-flows books it where
billing is there (D-607); why it could not is kept with it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import func, or_, select, text
from sqlalchemy.orm import Session

from dotmac_payments.contracts import Conflict
from dotmac_payments.given_back import given_back
from dotmac_payments.models import (
    ProviderPayout,
    ProviderPayoutLine,
    ProviderReturn,
)
from dotmac_payments.returns import (
    FAILED,
    return_of,
    standing_losses,
    take_off,
)


@dataclass(frozen=True, slots=True)
class PayoutLine:
    external_reference: str
    gross: Decimal


@dataclass(frozen=True, slots=True)
class Payout:
    provider_type: str
    payout_reference: str
    currency: str
    net: Decimal
    paid_on: date
    lines: tuple[PayoutLine, ...]
    #: Money given back (refunds, chargebacks) that the provider netted off.
    taken_off: Decimal = Decimal(0)
    #: The returns it netted off, as far as they are recorded.
    took_off: tuple[UUID, ...] = ()
    #: The failed returns it pays back, whole. Their sum is ``brought_back``;
    #: it is never typed.
    brings_back: tuple[UUID, ...] = ()
    brought_back: Decimal = Decimal(0)


def _as_said(payout: Payout) -> tuple[object, ...]:
    return (
        payout.currency,
        payout.net,
        payout.paid_on,
        sorted((x.external_reference, x.gross) for x in payout.lines),
        payout.taken_off,
    )


def _picked(db: Session, row: ProviderPayout, column: str) -> tuple[UUID, ...]:
    held = getattr(ProviderReturn, column)
    return tuple(
        sorted(
            db.scalars(
                select(ProviderReturn.id).where(
                    ProviderReturn.tenant_id == row.tenant_id, held == row.id
                )
            )
        )
    )


def _saved(db: Session, row: ProviderPayout) -> tuple[object, ...]:
    lines: Sequence[ProviderPayoutLine] = db.scalars(
        select(ProviderPayoutLine).where(
            ProviderPayoutLine.tenant_id == row.tenant_id,
            ProviderPayoutLine.payout_id == row.id,
        )
    ).all()
    return (
        row.currency_code,
        row.net_amount,
        row.paid_on,
        sorted((x.external_reference, x.gross_amount) for x in lines),
        row.taken_off,
    )


def _brought(
    db: Session, scope: TenantScope, payout: Payout
) -> tuple[list[ProviderReturn], Decimal]:
    """The failed returns picked as paid back, and what they come to."""
    rows = [
        return_of(db, scope=scope, return_id=each)
        for each in sorted(set(payout.brings_back))
    ]
    for row in rows:
        if (
            row.provider_type != payout.provider_type
            or row.currency_code != payout.currency
            or row.ended_as != FAILED
            or row.undone_at is not None
            or row.taken_off_in is None
            or row.brought_back_in is not None
        ):
            raise Conflict("only a failed refund that a payout took off comes back")
    return rows, sum((row.amount + row.loss for row in rows), Decimal(0))


def record_provider_payout(db: Session, *, scope: TenantScope, payout: Payout) -> UUID:
    """Save one payout. The same one again changes nothing; other figures under
    the same reference are refused. The caller checks the right and commits."""
    # as intents and confirmations name it
    payout = replace(payout, provider_type=payout.provider_type.strip().upper())
    if not (payout.lines or payout.brings_back) or not (
        payout.payout_reference.strip()
    ):
        raise Conflict("a payout names its reference and its payments")
    if payout.brings_back or payout.took_off:
        hold_provider_payouts(
            db,
            scope=scope,
            provider_type=payout.provider_type,
            currency=payout.currency,
        )
    held = db.scalar(
        select(ProviderPayout).where(
            ProviderPayout.tenant_id == scope.tenant_id,
            ProviderPayout.provider_type == payout.provider_type,
            ProviderPayout.payout_reference == payout.payout_reference,
            ProviderPayout.withdrawn_at.is_(None),
        )
    )
    if held is not None:
        if (
            _saved(db, held) != _as_said(payout)
            or _picked(db, held, "brought_back_in")
            != tuple(sorted(set(payout.brings_back)))
            or not set(payout.took_off) <= set(_picked(db, held, "taken_off_in"))
        ):
            raise Conflict("this payout reference was recorded with other figures")
        return held.id
    returns, brought_back = _brought(db, scope, payout)
    if not payout.lines and brought_back - payout.taken_off != payout.net:
        raise Conflict("a payout with no payments keeps nothing")
    row = ProviderPayout(
        tenant_id=scope.tenant_id,
        provider_type=payout.provider_type,
        payout_reference=payout.payout_reference,
        currency_code=payout.currency,
        net_amount=payout.net,
        paid_on=payout.paid_on,
        taken_off=payout.taken_off,
        brought_back=brought_back,
        recorded_at=datetime.now(UTC),
    )
    db.add(row)
    db.flush()
    for line in payout.lines:
        db.add(
            ProviderPayoutLine(
                tenant_id=scope.tenant_id,
                payout_id=row.id,
                provider_type=payout.provider_type,
                external_reference=line.external_reference,
                gross_amount=line.gross,
            )
        )
    for brought in returns:
        brought.brought_back_in = row.id
    db.flush()
    for each in sorted(set(payout.took_off)):
        take_off(db, scope=scope, return_id=each, payout_id=row.id)
    return row.id


def paid_out_already(db: Session, *, scope: TenantScope, payout: Payout) -> str | None:
    """A payment of this payout that another standing one already names."""
    return db.scalar(
        select(ProviderPayoutLine.external_reference)
        .join(
            ProviderPayout,
            (ProviderPayout.tenant_id == ProviderPayoutLine.tenant_id)
            & (ProviderPayout.id == ProviderPayoutLine.payout_id),
        )
        .where(
            ProviderPayoutLine.tenant_id == scope.tenant_id,
            ProviderPayoutLine.withdrawn.is_(False),
            ProviderPayoutLine.provider_type == payout.provider_type.strip().upper(),
            ProviderPayoutLine.external_reference.in_(
                [line.external_reference for line in payout.lines]
            ),
            ProviderPayout.payout_reference != payout.payout_reference,
        )
        .limit(1)
    )


def hold_provider_payouts(
    db: Session, *, scope: TenantScope, provider_type: str, currency: str
) -> None:
    """One save at a time records, books or takes back a payout of this provider
    and currency, so that a refund is netted off once. Held until the save ends;
    the standing rows are locked in the order of their ids."""
    provider = provider_type.strip().upper()
    if db.get_bind().dialect.name == "postgresql":
        # also with no standing payout yet, when there is no row to lock
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
            {"key": f"payments.payouts:{scope.tenant_id}:{provider}:{currency}"},
        )
    db.execute(
        select(ProviderPayout.id)
        .where(
            ProviderPayout.tenant_id == scope.tenant_id,
            ProviderPayout.provider_type == provider,
            ProviderPayout.currency_code == currency,
            ProviderPayout.withdrawn_at.is_(None),
        )
        .order_by(ProviderPayout.id)
        .with_for_update()
    ).all()


def hold_payout(db: Session, *, scope: TenantScope, payout_id: UUID) -> None:
    """Lock a standing payout and read it again; refused once taken back."""
    mine = payout_of(db, scope=scope, payout_id=payout_id)
    hold_provider_payouts(
        db, scope=scope, provider_type=mine.provider_type, currency=mine.currency
    )
    row = db.scalar(
        select(ProviderPayout)
        .where(
            ProviderPayout.tenant_id == scope.tenant_id,
            ProviderPayout.id == payout_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None or row.withdrawn_at is not None:
        raise Conflict("this payout is not standing")


def payout_of(db: Session, *, scope: TenantScope, payout_id: UUID) -> Payout:
    """A standing payout, as it was said."""
    row = db.scalar(
        select(ProviderPayout).where(
            ProviderPayout.tenant_id == scope.tenant_id,
            ProviderPayout.id == payout_id,
            ProviderPayout.withdrawn_at.is_(None),
        )
    )
    if row is None:
        raise Conflict("this payout is not standing")
    lines = db.scalars(
        select(ProviderPayoutLine).where(
            ProviderPayoutLine.tenant_id == scope.tenant_id,
            ProviderPayoutLine.payout_id == row.id,
        )
    )
    return Payout(
        row.provider_type,
        row.payout_reference,
        row.currency_code,
        row.net_amount,
        row.paid_on,
        tuple(PayoutLine(x.external_reference, x.gross_amount) for x in lines),
        row.taken_off,
        _picked(db, row, "taken_off_in"),
        _picked(db, row, "brought_back_in"),
        row.brought_back,
    )


def may_be_taken_off(db: Session, *, scope: TenantScope, payout_id: UUID) -> Decimal:
    """What Payments knows the provider netted off or may net off: what was
    given back, the losses of standing returns and failed refunds it had taken
    off, less what other standing payouts netted off."""
    mine = payout_of(db, scope=scope, payout_id=payout_id)
    back = sum(
        given_back(
            db,
            scope.tenant_id,
            provider=mine.provider_type,
            currency=mine.currency,
        ).values(),
        Decimal(0),
    )
    back += standing_losses(
        db, scope.tenant_id, provider=mine.provider_type, currency=mine.currency
    )
    for amount, loss in db.execute(
        select(ProviderReturn.amount, ProviderReturn.loss).where(
            ProviderReturn.tenant_id == scope.tenant_id,
            ProviderReturn.provider_type == mine.provider_type,
            ProviderReturn.currency_code == mine.currency,
            ProviderReturn.ended_as == FAILED,
            ProviderReturn.taken_off_in.is_not(None),
        )
    ):
        back += amount + loss
    used = db.scalar(
        select(func.coalesce(func.sum(ProviderPayout.taken_off), 0)).where(
            ProviderPayout.tenant_id == scope.tenant_id,
            ProviderPayout.provider_type == mine.provider_type,
            ProviderPayout.currency_code == mine.currency,
            ProviderPayout.withdrawn_at.is_(None),
            ProviderPayout.id != payout_id,
        )
    )
    return back - Decimal(used)


def note_not_booked(
    db: Session, *, scope: TenantScope, payout_id: UUID, why: str
) -> None:
    """Why it is not in the books; "" once it is."""
    row = db.get(ProviderPayout, payout_id)
    if row is None or row.tenant_id != scope.tenant_id:
        raise Conflict("this payout is not standing")
    row.not_booked_why = why[:400]
    db.flush()


def withdraw_provider_payout(
    db: Session, *, scope: TenantScope, payout_id: UUID, actor_id: UUID, why: str
) -> None:
    """A payout typed wrongly: it and its lines are marked, so that the
    reference and the payments can be recorded again. The caller checks the
    right, takes back what was made from it and commits."""
    row = db.scalar(
        select(ProviderPayout)
        .where(
            ProviderPayout.tenant_id == scope.tenant_id,
            ProviderPayout.id == payout_id,
        )
        .with_for_update()
    )
    if row is None or row.withdrawn_at is not None:
        raise Conflict("this payout is not standing")
    named = db.scalars(
        select(ProviderReturn)
        .where(
            ProviderReturn.tenant_id == scope.tenant_id,
            or_(
                ProviderReturn.taken_off_in == payout_id,
                ProviderReturn.brought_back_in == payout_id,
            ),
        )
        .with_for_update()
    ).all()
    if any(r.taken_off_in == payout_id and r.ended_as == FAILED for r in named):
        raise Conflict("a failed refund names this payout; take that answer back")
    for each in named:
        if each.taken_off_in == payout_id:
            each.taken_off_in = None
        else:
            each.brought_back_in = None
    row.withdrawn_at = datetime.now(UTC)
    row.withdrawn_by, row.withdrawn_why = actor_id, why[:400]
    for line in db.scalars(
        select(ProviderPayoutLine).where(
            ProviderPayoutLine.tenant_id == scope.tenant_id,
            ProviderPayoutLine.payout_id == payout_id,
        )
    ).all():
        line.withdrawn = True
    db.flush()
