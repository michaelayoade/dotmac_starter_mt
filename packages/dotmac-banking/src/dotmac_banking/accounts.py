"""What holds for every road that writes a bank account: the form, the service
functions and the actions.

The full number is sealed, so no index can hold it unique. It is compared here,
with the bank's row locked, so two saves of one number can't both pass.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from uuid import UUID

from dotmac_kernel.booking import (
    declare_bank_ledger_accounts,
    declare_card_ledger_accounts,
)
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.record_secrets import open_secret_of
from sqlalchemy import event, inspect, select
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session

from dotmac_banking.models import (
    AccountHolds,
    BankAccount,
    BankInstitution,
    BankTransfer,
)

_NUMBER = "number_secret_sealed"


def _ledger_accounts(db: Session, tenant_id: UUID) -> dict[str, str]:
    """Which ledger account each bank account of our money books to."""
    return _held_as(db, tenant_id, AccountHolds.OUR_MONEY)


def _card_accounts(db: Session, tenant_id: UUID) -> dict[str, str]:
    """Which ledger account each card account books to."""
    return _held_as(db, tenant_id, AccountHolds.OWED_ON_A_CARD)


def _held_as(db: Session, tenant_id: UUID, holds: AccountHolds) -> dict[str, str]:
    account = BankAccount
    return {
        f"{row.account_code} {row.account_name}": row.cash_account_ref or ""
        for row in db.execute(
            select(
                account.account_code, account.account_name, account.cash_account_ref
            ).where(
                account.tenant_id == tenant_id,
                account.status != "closed",
                account.holds == holds,
            )
        )
    }


declare_bank_ledger_accounts("banking.account.read", _ledger_accounts)
declare_card_ledger_accounts(_card_accounts)


def _refuse(why: str) -> None:
    raise ConflictError(why, code="blocked")


def _changed(row: BankAccount, name: str) -> tuple[bool, Any]:
    """Whether ``name`` changes in this save, and what it held."""
    history = inspect(row).attrs[name].history
    before = history.deleted[0] if history.deleted else None
    return history.has_changes(), before


def _number(connection: Connection, row: BankAccount) -> None:
    """Keep the last four digits, and refuse a number held twice."""
    if row.number_secret_sealed is None:
        row.number_end = None
        return
    number = open_secret_of(row, _NUMBER) or ""
    row.number_end = number[-4:]
    table = BankAccount.__table__
    bank = BankInstitution.__table__
    connection.execute(
        select(bank.c.id)
        .where(bank.c.tenant_id == row.tenant_id, bank.c.id == row.institution_id)
        .with_for_update()
    )
    others = connection.execute(
        select(table.c.id, table.c.number_secret_sealed).where(
            table.c.tenant_id == row.tenant_id,
            table.c.institution_id == row.institution_id,
            table.c.currency_code == row.currency_code,
            table.c.id != row.id,
            table.c.number_secret_sealed.is_not(None),
        )
    )
    for other_id, sealed in others:
        held = SimpleNamespace(
            id=other_id,
            tenant_id=row.tenant_id,
            __table__=table,
            number_secret_sealed=sealed,
        )
        if open_secret_of(held, _NUMBER) == number:
            _refuse("Another account of this bank already has this number.")


@event.listens_for(BankAccount, "before_insert")
def _new(_mapper: object, connection: Connection, row: BankAccount) -> None:
    bank = BankInstitution.__table__
    status = connection.scalar(
        select(bank.c.status).where(
            bank.c.tenant_id == row.tenant_id, bank.c.id == row.institution_id
        )
    )
    if status != "active":
        _refuse("This bank is not in use.")
    _number(connection, row)


@event.listens_for(BankAccount, "before_update")
def _changing(_mapper: object, connection: Connection, row: BankAccount) -> None:
    changed, before = _changed(row, "holds")
    if changed and before is not None and before != row.holds:
        _refuse("What an account holds never changes. Make another account.")
    for name in ("institution_id", "currency_code"):
        changed, before = _changed(row, name)
        if changed and before is not None and before != getattr(row, name):
            _refuse("The bank and the currency of an account never change.")
    moved, _ = _changed(row, "status")
    edited = any(
        _changed(row, name)[0] for name in ("account_name", "cash_account_ref", _NUMBER)
    )
    if row.status == "closed" and edited and not moved:
        _refuse("A closed bank account can't be changed.")
    changed, before = _changed(row, "cash_account_ref")
    if changed and before and before != row.cash_account_ref:
        transfers = BankTransfer.__table__
        if connection.scalar(
            select(transfers.c.id)
            .where(
                transfers.c.tenant_id == row.tenant_id,
                (transfers.c.from_account_id == row.id)
                | (transfers.c.to_account_id == row.id),
            )
            .limit(1)
        ):
            _refuse("The ledger account is fixed after a transfer.")
    if _changed(row, _NUMBER)[0]:
        _number(connection, row)


__all__: list[str] = []
