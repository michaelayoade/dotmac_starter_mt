"""A bank account's ledger account counts as cash: payments out are recognised
by that mark. Without accounting there is nothing to ask."""

from __future__ import annotations

import logging
from collections.abc import Sequence
from uuid import UUID

from dotmac_kernel.booking import bound_ledger, has_books, unrevalued_accounts
from dotmac_kernel.money_checks import MoneyRow, NotHere
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.models import AccountHolds, BankAccount, BookingRule

REFUSAL = (
    "Choose a ledger account that counts as cash. It is marked on the account's page."
)
CARD_REFUSAL = (
    "A card account is owed: choose a ledger account that is a liability and "
    "does not count as cash."
)
WAITING_REFUSAL = (
    "Card spending waits on this ledger account to be explained: choose another "
    "for the bank account."
)
_log = logging.getLogger(__name__)


def _cash(db: Session, tenant_id: UUID, refs: Sequence[str]) -> set[str] | None:
    """None where the books can't say."""
    if not has_books():
        return None
    ask = getattr(bound_ledger(), "cash_accounts", None)
    return None if ask is None else ask(db, tenant_id=tenant_id, refs=refs)


def is_refused(db: Session, tenant_id: UUID, ledger_account: str) -> bool:
    found = _cash(db, tenant_id, (ledger_account,))
    return found is not None and ledger_account not in found


def why_refused(
    db: Session, tenant_id: UUID, ledger_account: str, holds: str
) -> str | None:
    """Our money is kept on a cash account; what is owed on a card on a
    liability that is not cash. None without books. An account that another
    module clears by itself (card spending to explain) is never a bank's."""
    if ledger_account in unrevalued_accounts(db, tenant_id):
        return WAITING_REFUSAL
    if holds != AccountHolds.OWED_ON_A_CARD:
        return REFUSAL if is_refused(db, tenant_id, ledger_account) else None
    if not has_books():
        return None
    ask = getattr(bound_ledger(), "liability_accounts", None)
    if ask is not None and ledger_account in ask(
        db, tenant_id=tenant_id, refs=(ledger_account,)
    ):
        return None
    return CARD_REFUSAL


def not_cash(db: Session, tenant_id: UUID) -> list[BankAccount]:
    """The open bank accounts whose ledger account does not count as cash."""
    rows = list(
        db.scalars(
            select(BankAccount)
            .where(
                BankAccount.tenant_id == tenant_id,
                BankAccount.status != "closed",
                BankAccount.cash_account_ref.is_not(None),
                BankAccount.holds == AccountHolds.OUR_MONEY,
            )
            .order_by(BankAccount.account_code)
        )
    )
    found = _cash(db, tenant_id, [row.cash_account_ref or "" for row in rows])
    if found is None:
        return []
    return [row for row in rows if row.cash_account_ref not in found]


def cards_not_owed(db: Session, tenant_id: UUID) -> list[BankAccount]:
    """The open card accounts whose ledger account isn't a liability."""
    rows = db.scalars(
        select(BankAccount)
        .where(
            BankAccount.tenant_id == tenant_id,
            BankAccount.status != "closed",
            BankAccount.cash_account_ref.is_not(None),
            BankAccount.holds == AccountHolds.OWED_ON_A_CARD,
        )
        .order_by(BankAccount.account_code)
    )
    return [
        row
        for row in rows
        if why_refused(db, tenant_id, row.cash_account_ref or "", row.holds)
    ]


def check_rows(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    if not has_books():
        raise NotHere
    return tuple(
        MoneyRow(str(row.id), row.updated_at, None)
        for row in (*not_cash(db, tenant_id), *cards_not_owed(db, tenant_id))
    )


_SAID: list[bool] = []


def listed_at_start() -> bool:
    """Readiness: says once per process which bank accounts name a ledger account
    that does not count as cash. The application stays in service."""
    if _SAID:
        return True
    from dotmac_kernel.models import Tenant
    from dotmac_kernel.session_runtime import resolve_database_runtime

    runtime = resolve_database_runtime()
    with runtime.platform_session() as db:
        tenants = list(db.scalars(select(Tenant.id)))
    for tenant_id in tenants:
        with runtime.tenant_session(tenant_id) as db:
            if codes := [row.account_code for row in not_cash(db, tenant_id)]:
                _log.warning(
                    "bank accounts whose ledger account does not count as cash: %s",
                    ", ".join(codes),
                )
            if codes := [row.account_code for row in cards_not_owed(db, tenant_id)]:
                _log.warning(
                    "card accounts whose ledger account isn't a liability: %s",
                    ", ".join(codes),
                )
    _SAID.append(True)
    return True


def held(db: Session, tenant_id: UUID) -> dict[str, tuple[str, bool]]:
    """``{ledger account: (who books on it, still running)}``: the bank accounts,
    closed ones too, and the rules that book bank lines."""
    out: dict[str, tuple[str, bool]] = {}
    rules = db.execute(
        select(BookingRule.ledger_account_ref, BookingRule.name).where(
            BookingRule.tenant_id == tenant_id, BookingRule.active.is_(True)
        )
    )
    for ref, name in rules:
        out[ref] = (f"the booking rule {name}", True)
    accounts = db.execute(
        select(
            BankAccount.cash_account_ref,
            BankAccount.account_name,
            BankAccount.status,
        ).where(
            BankAccount.tenant_id == tenant_id,
            BankAccount.cash_account_ref.is_not(None),
        )
    )
    for ref, name, status in accounts:
        running = str(status) != "closed"
        if ref and (running or ref not in out):
            out[ref] = (f"the bank account {name}", running)
    return out
