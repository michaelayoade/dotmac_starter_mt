"""What providers said that a person has to look at, and closing it."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_kernel.cache import TenantScope
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_payments import service
from dotmac_payments.accounts import one_account
from dotmac_payments.contracts import Conflict
from dotmac_payments.models import PaymentIntent, PaymentIntentStatus, ProviderReport

#: Money came, or may have, and until it has an account a report of these
#: kinds is the only thing that shows it.
ARRIVED: Final = frozenset(
    {
        "unknown_reference",
        "currency_without_account",
        "no_reference",
        "could_not_ask",
        "never_answered",
        "wrong_mode",
        "settle_failed",
        "not_known",
        # money said by another merchant account under a reference held here
        "another_account",
    }
)

#: Reports of money given back: only the press that records it closes them, and
#: each of its outcomes starts "return:".
PRESSED: Final = frozenset(
    {"refund", "refund_failed", "refund_to_check", "dispute_ended"}
)
PRESS_OUTCOMES: Final = frozenset(
    {
        "return:gave_back",
        "return:bank_took",
        "return:nothing_taken",
        "return:did_not_go",
        "return:same_one",
        "return:not_ours",
        "return:our_loss",
    }
)


@dataclass(frozen=True, slots=True)
class ProviderSaid:
    #: The same thing said twice is one report.
    said_key: str
    kind: str
    provider_type: str
    external_reference: str
    amount: Decimal
    currency: str
    #: Where the money already is, when it is on an account.
    billing_account_id: UUID | None = None
    other_reference: str | None = None
    #: The connection it came from: the one asked about it.
    connection_id: UUID | None = None
    #: The kept word about money given back that this report is of.
    outcome_id: UUID | None = None
    #: The provider's own id, "refund:{connection}:{id}" or "dispute:...".
    provider_ref: str | None = None


def record_provider_report(
    db: Session, *, scope: TenantScope, said: ProviderSaid
) -> None:
    """Keep it once. The caller commits."""
    if provider_reported(db, scope=scope, said_key=said.said_key) is not None:
        return
    db.add(
        ProviderReport(
            tenant_id=scope.tenant_id,
            said_key=said.said_key[:200],
            kind=said.kind[:40],
            provider_type=said.provider_type.strip().upper()[:40] or "UNKNOWN",
            external_reference=said.external_reference[:160],
            amount=said.amount,
            currency_code=said.currency[:3],
            seen_at=datetime.now(UTC),
            billing_account_id=said.billing_account_id,
            other_reference=(said.other_reference or "")[:160] or None,
            connection_id=said.connection_id,
            outcome_id=said.outcome_id,
            provider_ref=(said.provider_ref or "")[:200] or None,
        )
    )
    db.flush()


def provider_reported(db: Session, *, scope: TenantScope, said_key: str) -> str | None:
    """None: never kept. "": it waits. Otherwise how a person ended it."""
    row = db.execute(
        select(ProviderReport.outcome).where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.said_key == said_key[:200],
        )
    ).first()
    return None if row is None else (row[0] or "")


def reported_of(
    db: Session,
    *,
    scope: TenantScope,
    said_key: str,
    connection_id: UUID | None,
    reference: str,
) -> bool:
    """Whether the report kept under this key is of the same merchant account,
    or, where it names none, of the same payment."""
    row = db.execute(
        select(
            ProviderReport.connection_id,
            ProviderReport.external_reference,
            ProviderReport.provider_type,
        ).where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.said_key == said_key[:200],
        )
    ).first()
    if row is None:
        return False
    if row[0] is not None:
        return connection_id is not None and row[0] in one_account(
            db, scope, row[2], connection_id
        )
    return row[1] == reference[:160]


def end_report(
    db: Session,
    *,
    scope: TenantScope,
    said_key: str,
    outcome: str,
    billing_account_id: UUID | None = None,
    amount: Decimal | None = None,
    note: str = "The provider answered.",
) -> None:
    """The provider's own answer ends a report nobody has ended. With
    ``amount``: only one of that amount, so that a part leaves the whole."""
    row = db.scalar(
        select(ProviderReport)
        .where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.said_key == said_key[:200],
            ProviderReport.closed_at.is_(None),
        )
        .with_for_update()
    )
    if row is None or (amount is not None and row.amount != amount):
        return
    row.closed_at = datetime.now(UTC)
    row.closed_by = "system"
    row.note = note
    row.outcome = outcome
    if billing_account_id is not None:
        row.billing_account_id = billing_account_id
    db.flush()


def waiting_for_account(db: Session, *, scope: TenantScope) -> list[tuple[str, UUID]]:
    """(reference, connection) of the open reports of money that waits for that
    connection's answer, the oldest first."""
    rows = db.execute(
        select(
            ProviderReport.external_reference,
            ProviderReport.connection_id,
            ProviderReport.said_key,
        )
        .where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.kind == "another_account",
            ProviderReport.closed_at.is_(None),
            ProviderReport.connection_id.is_not(None),
        )
        .order_by(ProviderReport.seen_at, ProviderReport.id)
    ).all()
    return [
        (reference, connection_id)
        for reference, connection_id, key in rows
        if key == f"another_account:{connection_id}:{reference}"[:200]
    ]


def end_reports_like(
    db: Session,
    *,
    scope: TenantScope,
    reference: str,
    kind: str,
    amount: Decimal,
    outcome: str,
    but: Collection[str],
    provider: str,
    connection_id: UUID | None,
    currency: str,
) -> None:
    """End the open reports of one kind, payment and amount: another report
    holds what they said. ``but``: the key of one that stays."""
    for said_key in db.scalars(
        select(ProviderReport.said_key).where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.external_reference == reference[:160],
            ProviderReport.provider_type == provider.strip().upper(),
            ProviderReport.connection_id.is_(None)
            if connection_id is None
            else ProviderReport.connection_id.in_(
                one_account(db, scope, provider, connection_id)
            ),
            ProviderReport.currency_code == currency,
            ProviderReport.kind == kind,
            ProviderReport.amount == amount,
            ProviderReport.said_key.not_in([each[:200] for each in but]),
            ProviderReport.closed_at.is_(None),
        )
    ).all():
        end_report(db, scope=scope, said_key=said_key, outcome=outcome)


def end_dispute_reports(
    db: Session,
    *,
    scope: TenantScope,
    provider_ref: str,
    outcome: str,
    also: Collection[str] = (),
) -> None:
    """End the open "opened" reports of one dispute, locked in the order of
    their ids so that two at once don't wait on each other."""
    for said_key in db.scalars(
        select(ProviderReport.said_key)
        .where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.kind == "dispute",
            # ``also``: the names it was kept under by another connection
            ProviderReport.provider_ref.in_(
                [each[:200] for each in (provider_ref, *also)]
            ),
            ProviderReport.closed_at.is_(None),
        )
        .order_by(ProviderReport.id)
    ).all():
        end_report(db, scope=scope, said_key=said_key, outcome=outcome)


def also_on_another_account(
    db: Session,
    *,
    scope: TenantScope,
    provider_type: str,
    references: Collection[str],
) -> bool:
    """Whether one of these references was also said by another merchant account
    and no person has yet said what that money is."""
    return (
        db.scalar(
            select(ProviderReport.id)
            .where(
                ProviderReport.tenant_id == scope.tenant_id,
                ProviderReport.kind == "another_account",
                ProviderReport.provider_type == provider_type.strip().upper(),
                ProviderReport.external_reference.in_(
                    [each[:160] for each in references]
                ),
                ProviderReport.closed_at.is_(None),
            )
            .limit(1)
        )
        is not None
    )


def open_report(db: Session, *, scope: TenantScope, report_id: UUID) -> ProviderReport:
    """The report while it waits, locked until the caller commits."""
    row = db.scalar(
        select(ProviderReport)
        .where(
            ProviderReport.tenant_id == scope.tenant_id,
            ProviderReport.id == report_id,
        )
        .with_for_update()
    )
    if row is None:
        raise Conflict("no such provider report")
    if row.closed_at is not None:
        raise Conflict("the provider report is closed")
    return row


def close_provider_report(
    db: Session,
    *,
    scope: TenantScope,
    report_id: UUID,
    actor: str,
    note: str,
    outcome: str,
    billing_account_id: UUID | None = None,
    other_reference: str | None = None,
) -> None:
    """Say how it ended and why. The caller checks the right.

    Money that came is never just closed: it ends on an account
    ("booked_to_customer", "done"), as a named same payment, as sent back under
    the refund's reference, or on the provider's own "not paid"."""
    if not note.strip():
        raise Conflict("closing a provider report says why")
    row = open_report(db, scope=scope, report_id=report_id)
    if row.kind in PRESSED and outcome not in PRESS_OUTCOMES:
        raise Conflict("money given back is recorded, not just closed")
    named = (other_reference or "").strip()[:160]
    if row.kind in ARRIVED and not (billing_account_id or row.billing_account_id):
        if outcome in ("same_payment", "sent_back"):
            if not named:
                raise Conflict("name the same payment, or the refund")
        elif outcome not in ("not_paid", "reported_again"):
            raise Conflict("this money is on no account yet")
    if named:
        row.other_reference = named
    row.closed_at = datetime.now(UTC)
    row.closed_by = actor
    row.note = note.strip()
    row.outcome = outcome
    if billing_account_id is not None:
        row.billing_account_id = billing_account_id
    db.flush()
    # another account's money under our reference places nothing of the ask
    if row.kind != "another_account":
        _end_placed_ask(db, scope, row.external_reference)


def _end_placed_ask(db: Session, scope: TenantScope, reference: str) -> None:
    """An ask the provider said was paid, that a person has now placed, waits
    for nothing any more."""
    ask = db.scalar(
        select(PaymentIntent).where(
            PaymentIntent.tenant_id == scope.tenant_id,
            PaymentIntent.reference == reference,
            PaymentIntent.status == PaymentIntentStatus.PENDING,
            PaymentIntent.provider_state == "paid",
        )
    )
    if ask is None:
        return
    now = datetime.now(UTC)
    ask.expires_at = ask.expires_at or now
    service.expire_payment_intent(db, scope=scope, intent_id=ask.id, now=now)
