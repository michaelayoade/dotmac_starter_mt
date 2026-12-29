"""The bank accounts a customer's payment may be said to have come into (D-608).

Contributed to ``billing.paid_into``. A payment keeps the account's code, a
word, never an id. A private account is not offered; a payment matched from one
of its lines still names it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.contributions import Partner, active_contributions
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from dotmac_banking.models import (
    AccountHolds,
    BankAccount,
    CashAccountObservation,
)
from dotmac_banking.private_lines import NO_LIST

#: How the note of a line booked from itself (by a rule or to an account) names
#: its source.
BOOKED_FROM_LINE: Final = "banking.rule:"


def lock_bank(db: Session, tenant_id: UUID, code: str) -> None:
    """Booking a line of a bank and recording money into it take their turn:
    whoever comes second sees what the first saved (D-1017)."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"banking.paid_into:{tenant_id}:{code}"},
        )


def _ours(tenant_id: UUID) -> tuple[object, ...]:
    return (
        BankAccount.tenant_id == tenant_id,
        BankAccount.status == "active",
        BankAccount.holds == AccountHolds.OUR_MONEY,
    )


class _PaidInto:
    def offered(self, db: Session, tenant_id: UUID) -> list[tuple[str, str, str]]:
        rows = db.execute(
            select(
                BankAccount.account_code,
                BankAccount.account_name,
                BankAccount.currency_code,
            )
            .where(*_ours(tenant_id), BankAccount.is_private.is_(False))
            .order_by(BankAccount.account_code)
        )
        return [(code, f"{code} {name} ({money})", money) for code, name, money in rows]

    def known(self, db: Session, tenant_id: UUID, currency: str, code: str) -> bool:
        found = db.scalar(
            select(BankAccount.id).where(
                *_ours(tenant_id),
                BankAccount.account_code == code,
                BankAccount.currency_code == currency,
            )
        )
        return found is not None

    def shown(
        self,
        db: Session,
        tenant_id: UUID,
        code: str,
        holds: Callable[[str], bool],
    ) -> str:
        """The account's code and name for a reader who may see it, or ""
        (D-1020). A private one asks the right to its lines too."""
        found = db.execute(
            select(BankAccount.account_name, BankAccount.is_private).where(
                BankAccount.tenant_id == tenant_id,
                BankAccount.account_code == code,
                BankAccount.holds == AccountHolds.OUR_MONEY,
            )
        ).first()
        if found is None or not holds("banking.account.read"):
            return ""
        name, private = found
        if private and not holds(NO_LIST):
            return ""
        return f"{code} {name}"

    def lock(self, db: Session, tenant_id: UUID, code: str) -> None:
        """One at a time per bank, to the end of the save: see `lock_bank`."""
        lock_bank(db, tenant_id, code)

    def booked(
        self,
        db: Session,
        tenant_id: UUID,
        code: str,
        currency: str,
        amount: Decimal,
        day: date,
    ) -> bool:
        """Whether a line of money in, of this amount near that day, was booked
        to this bank from the line itself (D-1017)."""
        from dotmac_banking.matching import WINDOW_DAYS

        scope = SettingScope.tenant(tenant_id)
        window = timedelta(days=int(resolve_strict(db, WINDOW_DAYS, scope=scope)))
        noted = CashAccountObservation
        found = db.scalar(
            select(noted.id)
            .join(BankAccount, BankAccount.id == noted.account_id)
            .where(
                noted.tenant_id == tenant_id,
                BankAccount.tenant_id == tenant_id,
                BankAccount.account_code == code,
                BankAccount.currency_code == currency,
                noted.direction == "credit",
                noted.amount == amount,
                noted.source_ref.startswith(BOOKED_FROM_LINE),
                noted.status == "standing",
                noted.effective_on >= day - window,
                noted.effective_on <= day + window,
            )
            .limit(1)
        )
        return found is not None

    def noted(self, db: Session, tenant_id: UUID, source_ref: str) -> str:
        """The code of the account that holds a standing note of this money,
        or ""."""
        noted = CashAccountObservation
        return (
            db.scalar(
                select(BankAccount.account_code)
                .join(noted, noted.account_id == BankAccount.id)
                .where(
                    noted.tenant_id == tenant_id,
                    BankAccount.tenant_id == tenant_id,
                    noted.source_ref == source_ref,
                    noted.status == "standing",
                )
                .limit(1)
            )
            or ""
        )


PARTNER: Final = Partner("banking", _PaidInto())

#: Money another module booked to a bank account and no line is matched with:
#: ``waiting(db, tenant_id, code, currency, amount, first, last)`` gives
#: ``(source_ref, amount)``; ``amount`` None asks for any.
EXPECTED_MONEY: Final = "banking.expected_money"


_PIECE: Final = 5000


def not_matched(
    db: Session,
    tenant_id: UUID,
    code: str,
    currency: str,
    amount: Decimal | None,
    first: date,
    last: date,
) -> Sequence[Decimal]:
    """The amounts of payments recorded as paid into this bank, between the two
    days, that no note ties to a line yet (D-977)."""
    return [
        paid for _, paid in untied(db, tenant_id, code, currency, amount, first, last)
    ]


def untied(
    db: Session,
    tenant_id: UUID,
    code: str,
    currency: str,
    amount: Decimal | None,
    first: date,
    last: date,
) -> Sequence[tuple[str, Decimal]]:
    """`not_matched` with each payment's name. ``code`` "": the payments that
    name no bank (D-1082)."""
    found: Any = active_contributions(EXPECTED_MONEY)
    waiting = [
        row
        for partner in found
        for row in partner.target(db, tenant_id, code, currency, amount, first, last)
    ]
    if not waiting:
        return []
    noted = CashAccountObservation
    tied: set[str] = set()
    # in pieces: a database takes only so many values in one question (D-1019)
    for at in range(0, len(waiting), _PIECE):
        tied.update(
            db.scalars(
                select(noted.source_ref).where(
                    noted.tenant_id == tenant_id,
                    noted.status == "standing",
                    noted.source_ref.in_([ref for ref, _ in waiting[at : at + _PIECE]]),
                )
            )
        )
    return [(ref, paid) for ref, paid in waiting if ref not in tied]


def ledger_account_of(db: Session, tenant_id: UUID, code: str) -> str:
    """The ledger account this application's bank of that code is kept on, or
    "". Closed accounts too: a payment's refund goes where its receipt went."""
    return (
        db.scalar(
            select(BankAccount.cash_account_ref).where(
                BankAccount.tenant_id == tenant_id,
                BankAccount.account_code == code,
                BankAccount.holds == AccountHolds.OUR_MONEY,
            )
        )
        or ""
    )
