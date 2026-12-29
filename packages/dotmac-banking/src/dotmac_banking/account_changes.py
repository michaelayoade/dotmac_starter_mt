"""What says whose money goes where on a bank account.

Its bank and currency never change: that is another account. Its ledger account
and number change, once set, only here: each with its own right, a reason, and
the old and new in the history, never a full number.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, date, datetime
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.audit import write_audit_event
from dotmac_kernel.audit_record import signed_in_person
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import BadRequestError, ConflictError, ForbiddenError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.record_secrets import open_secret_of, put_secret
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from dotmac_banking import cash_accounts, customer_accounts, ledger_accounts, names
from dotmac_banking.models import BankAccount, BankTransfer

CHANGE_LEDGER: Final = "banking.account.change_ledger"
CHANGE_NUMBER: Final = "banking.account.change_number"
_NEVER: Final = ("institution_id", "currency_code")
_OWN: Final = ("cash_account_ref", "number_secret_sealed")
_changing: ContextVar[str] = ContextVar("banking_account_changing", default="")
#: What customers are told: changed only inside `changing_customer_details`.
_TOLD: Final = (
    "shown_on_invoices",
    "printed_account_name",
    "printed_bank_name",
    "printed_routing_code",
)
_CUSTOMERS: Final = "customer_details"


@contextmanager
def changing_customer_details() -> Iterator[None]:
    token = _changing.set(_CUSTOMERS)
    try:
        yield
    finally:
        _changing.reset(token)


@event.listens_for(BankAccount, "before_insert")
def _start_unoffered(mapper: Any, connection: object, row: BankAccount) -> None:
    """A new account is told to no customer: that is its own action, later."""
    if _changing.get() != _CUSTOMERS:
        for name in _TOLD:
            if getattr(row, name):
                raise ValueError(f"{name} of a bank account is not set like this")


@event.listens_for(BankAccount, "before_update")
def _keep(mapper: Any, connection: object, row: BankAccount) -> None:
    """On every road: a value once set is not replaced by a plain change."""
    for name in _TOLD:
        if (
            _changing.get() != _CUSTOMERS
            and inspect(row).attrs[name].load_history().has_changes()
        ):
            raise ValueError(f"{name} of a bank account is not changed like this")
    for name in (*_NEVER, *_OWN):
        history = inspect(row).attrs[name].load_history()
        if not history.has_changes() or not any(history.deleted):
            continue
        if name in _NEVER or _changing.get() != name:
            raise ValueError(f"{name} of a bank account is not changed like this")


def _account(db: Session, tenant_id: UUID, account_id: UUID) -> BankAccount:
    row = db.get(BankAccount, account_id, with_for_update=True)
    if row is None or row.tenant_id != tenant_id or row.status == "closed":
        raise ConflictError("There is no open account like this.", code="blocked")
    return row


def _record(
    db: Session,
    row: BankAccount,
    *,
    what: str,
    old: str,
    new: str,
    reason: str,
    actor_id: str,
) -> None:
    write_audit_event(
        db,
        tenant_id=row.tenant_id,
        actor_type="user",
        actor_id=actor_id,
        action=f"banking.account.{what}_changed",
        entity_type="bank_account",
        entity_id=str(row.id),
        details={"old": old, "new": new, "reason": reason},
    )


def _asked(value: str, what: str, reason: str) -> tuple[str, str]:
    if not value.strip() or not reason.strip():
        raise ConflictError(f"Give the {what} and why.", code="blocked")
    return value.strip(), reason.strip()


def change_ledger_account(
    db: Session,
    *,
    tenant_id: UUID,
    account_id: UUID,
    ledger_account: str,
    reason: str,
    actor_id: str,
) -> None:
    new, why = _asked(ledger_account, "ledger account", reason)
    row = _account(db, tenant_id, account_id)
    used = db.query(BankTransfer.id).filter(
        BankTransfer.tenant_id == tenant_id,
        (BankTransfer.from_account_id == row.id)
        | (BankTransfer.to_account_id == row.id),
    )
    # What was booked stays where it was booked.
    if row.cash_account_ref and used.first() is not None:
        raise ConflictError("The ledger account is fixed after a transfer.")
    if row.cash_account_ref and (
        why_fixed := ledger_accounts.used_by(db, tenant_id, row.account_code)
    ):
        raise ConflictError(why_fixed, code="blocked")
    if refused := cash_accounts.why_refused(db, tenant_id, new, row.holds):
        raise ConflictError(refused, code="blocked")
    old = row.cash_account_ref or ""
    token = _changing.set("cash_account_ref")
    try:
        row.cash_account_ref = new
        db.flush()
    finally:
        _changing.reset(token)
    _record(
        db,
        row,
        what="ledger_account",
        old=old,
        new=new,
        reason=why,
        actor_id=actor_id,
    )


def change_account_number(
    db: Session,
    *,
    tenant_id: UUID,
    account_id: UUID,
    number: str,
    reason: str,
    actor_id: str,
) -> None:
    new, why = _asked(number, "account number", reason)
    row = _account(db, tenant_id, account_id)
    # where customers pay is changed only by ending the offer and offering again,
    # each with its own right
    if row.shown_on_invoices:
        raise ConflictError(
            "Stop telling customers this account first.", code="blocked"
        )
    old = open_secret_of(row, "number_secret_sealed") or ""
    with db.begin_nested():
        _put_number(db, row, new)
        _record(
            db,
            row,
            what="number",
            old=old[-4:],
            new=new[-4:],
            reason=why,
            actor_id=actor_id,
        )
        customer_accounts.tell_administrators(
            db,
            row,
            what="the account number was changed",
            old_end=old[-4:],
            new_end=new[-4:],
            reason=why,
            actor_id=actor_id,
        )


def _put_number(db: Session, row: BankAccount, new: str) -> None:
    token = _changing.set("number_secret_sealed")
    try:
        put_secret(row, "number_secret_sealed", new)
        row.number_end = new[-4:]
        row.number_changed_at = datetime.now(UTC)
        db.flush()
    finally:
        _changing.reset(token)


def compared_action(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """ "Compared with the bank up to [day]": a person's word, written down."""
    person: Any = signed_in_person(ctx.db)
    if person is None or str(person.id) != ctx.actor_id:
        raise ForbiddenError("A person says an account was compared.")
    try:
        day = date.fromisoformat(str(values.get("day") or ""))
    except ValueError as exc:
        raise BadRequestError("Give the day compared up to.") from exc
    if day > company_day(ctx.db, ctx.tenant_id, ctx.now):
        raise BadRequestError("That day is still to come.")
    # a file handed over before that day may still be carried out after it
    if str(values.get("looked") or "") in ("", "0", "false", "off"):
        raise BadRequestError("Look at what still waits to go out at the bank.")
    account = ctx.db.get(BankAccount, record_id, with_for_update=True)
    if account is None or account.tenant_id != ctx.tenant_id:
        raise BadRequestError("No such bank account.")
    before = account.compared_until
    account.compared_until = day
    account.compared_at = ctx.now
    ctx.db.flush()
    write_audit_event(
        ctx.db,
        tenant_id=ctx.tenant_id,
        actor_type="user",
        actor_id=ctx.actor_id,
        action=names.COMPARED_WITH_BANK,
        entity_type="bank_account",
        entity_id=str(account.id),
        details={
            "up_to": day.isoformat(),
            "before": None if before is None else before.isoformat(),
            "looked_at_waiting": True,
        },
    )


def change_ledger_action(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    change_ledger_account(
        ctx.db,
        tenant_id=ctx.tenant_id,
        account_id=UUID(str(record_id)),
        ledger_account=str(values.get("ledger_account") or ""),
        reason=str(values.get("why") or ""),
        actor_id=ctx.actor_id,
    )


def change_number_action(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    change_account_number(
        ctx.db,
        tenant_id=ctx.tenant_id,
        account_id=UUID(str(record_id)),
        number=str(values.get("new_number") or ""),
        reason=str(values.get("why") or ""),
        actor_id=ctx.actor_id,
    )


__all__ = [
    "CHANGE_LEDGER",
    "CHANGE_NUMBER",
    "change_account_number",
    "change_ledger_account",
    "change_ledger_action",
    "change_number_action",
]
