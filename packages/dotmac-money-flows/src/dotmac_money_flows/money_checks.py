"""Money a payer paid that is on no account (the exceptions page).

Whatever stopped it (a refusal, a task that gave up, a crash), a payment that
was confirmed and never became a settlement in Billing is listed here.
"""

from __future__ import annotations

from typing import Final
from uuid import UUID

import sqlalchemy as sa
from dotmac_billing import (
    ACCOUNT_TABLES,
    INVOICES_BEFORE_TERMS_TABLES,
    PAYOUT_BOOKING_TABLES,
    SETTLEMENT_TABLES,
    billing_accounts_seen,
    booked_payouts,
    invoices_before_terms,
    settlements_seen,
)
from dotmac_kernel.money_checks import MoneyCheck, MoneyRow, register_money_checks
from dotmac_payments import (
    CONFIRMATION_TABLES,
    PAYOUT_TABLES,
    confirmations_seen,
    payout_standings,
)
from sqlalchemy.orm import Session

from dotmac_money_flows.invoice_setup import WaitingCharge

RETRY: Final = "money_flows.settle.retry"


def _booked_but_withdrawn(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    booked = booked_payouts(db, tenant_id)
    return tuple(
        MoneyRow(str(booked[p.id][0]), p.withdrawn_at, booked[p.id][1])
        for p in payout_standings(db, tenant_id)
        if p.withdrawn_at is not None and p.id in booked
    )


def _not_booked(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    booked = booked_payouts(db, tenant_id)
    return tuple(
        MoneyRow(str(p.id), p.recorded_at, p.net_amount)
        for p in payout_standings(db, tenant_id)
        if p.withdrawn_at is None and p.id not in booked
    )


def _confirmed_not_on_account(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """One question to the database, of what payments and billing each say."""
    confirmed = confirmations_seen(tenant_id).subquery()
    settled = settlements_seen(tenant_id).subquery()
    on_account = sa.select(settled.c.id).where(
        settled.c.source_system
        == sa.literal("payments:").concat(confirmed.c.provider_type),
        settled.c.source_key == confirmed.c.external_reference,
    )
    found = db.execute(
        sa.select(confirmed.c.id, confirmed.c.observed_at, confirmed.c.amount).where(
            # the settling runs after the confirmation; give it its turn
            confirmed.c.recorded_at < sa.func.now() - sa.text("interval '1 hour'"),
            ~on_account.exists(),
            # a person named it as money already in, or as sent back
            ~confirmed.c.set_aside,
        )
    )
    return tuple(MoneyRow(str(r.id), r.observed_at, r.amount) for r in found)


def _charge_on_closed_account(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """One row a closed account: the oldest wait and what was held on it."""
    accounts = billing_accounts_seen(tenant_id).subquery()
    w = WaitingCharge
    found = db.execute(
        sa.select(
            accounts.c.id,
            sa.func.min(w.since).label("since"),
            sa.func.sum(sa.func.coalesce(w.held, 0)).label("amount"),
        )
        .join_from(w, accounts, accounts.c.id == w.billing_account_id)
        .where(
            w.tenant_id == tenant_id,
            accounts.c.closed_on.is_not(None),
            w.status.in_(("waiting", "never")),
        )
        .group_by(accounts.c.id)
    )
    return tuple(MoneyRow(str(r.id), r.since, r.amount) for r in found)


CHECKS: Final = (
    MoneyCheck(
        "money_flows.payout_booked_but_withdrawn",
        0,
        "money_flows",
        "billing.payout.unbook",
        "The payout was taken back and its booking stands: take the booking back.",
        rows=_booked_but_withdrawn,
        tables=(*PAYOUT_TABLES, *PAYOUT_BOOKING_TABLES),
    ),
    MoneyCheck(
        "money_flows.payout_not_booked",
        0,
        "money_flows",
        "billing.payout.book",
        "Open the payout: it says why it is not booked. Then book it.",
        rows=_not_booked,
        tables=(*PAYOUT_TABLES, *PAYOUT_BOOKING_TABLES),
    ),
    MoneyCheck(
        "money_flows.confirmed_not_on_account",
        0,
        "money_flows",
        RETRY,
        "Settle it again, or give the money its account.",
        rows=_confirmed_not_on_account,
        tables=(*CONFIRMATION_TABLES, *SETTLEMENT_TABLES),
    ),
    MoneyCheck(
        "money_flows.invoice_before_terms",
        9,
        "money_flows",
        "billing.invoice.read",
        "An invoice from before the company's first terms is not paid by itself: "
        "look at it, then use the unused money on it.",
        rows=invoices_before_terms,
        tables=INVOICES_BEFORE_TERMS_TABLES,
        informs=True,
    ),
    MoneyCheck(
        "money_flows.charge_on_closed_account",
        4,
        "money_flows",
        "billing.account.reopen",
        "A charge came after closing: reopen the account, or stop the charge. "
        "The amount is only what was paid already.",
        rows=_charge_on_closed_account,
        tables=(WaitingCharge.__table__.fullname, *ACCOUNT_TABLES),
        informs=True,
    ),
)

register_money_checks(*CHECKS)

__all__ = ["CHECKS", "RETRY"]
