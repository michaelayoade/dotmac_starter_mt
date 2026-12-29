"""Making and changing banks and bank accounts from their pages.

Both hold money and have steps, so their forms go by the module's own rules and
by nothing beside them.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from dotmac_kernel.commands import Key
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.money import Currency, Money
from dotmac_kernel.money import currency as money_currency

from dotmac_banking import service
from dotmac_banking.contracts import (
    BankInstitutionInput,
    CashObservationInput,
    StatementLineDirection,
    TransferInput,
)
from dotmac_banking.models import BankAccount, BankInstitution


def _refused(exc: ValueError) -> ConflictError:
    return ConflictError(str(exc), code="blocked")


def _fixed(row: Any, values: Mapping[str, Any], editable: tuple[str, ...]) -> None:
    for name, value in values.items():
        if name not in editable and getattr(row, name) != value:
            raise ConflictError("This can't be changed once made.", code="blocked")


def create_bank(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    try:
        return service.create_bank_institution(
            ctx.db,
            tenant_id=ctx.tenant_id,
            command=BankInstitutionInput(
                code=values["code"],
                name=values["name"],
                country_code=values["country_code"],
                clearing_code=values.get("clearing_code"),
            ),
        ).id
    except ValueError as exc:
        raise _refused(exc) from exc


def change_bank(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = ctx.db.get(BankInstitution, record_id)
    _fixed(row, values, ("name", "clearing_code"))
    try:
        service.update_bank_institution(
            ctx.db,
            tenant_id=ctx.tenant_id,
            institution_id=record_id,
            name=values.get("name", row.name),
            clearing_code=values.get("clearing_code", row.clearing_code),
        )
    except ValueError as exc:
        raise _refused(exc) from exc


def create_account(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """Without a number: it is set on the account's page, where it is sealed."""
    try:
        made = service.add_bank_account(
            ctx.db,
            tenant_id=ctx.tenant_id,
            institution_id=values["institution_id"],
            account_code=values["account_code"],
            account_name=values["account_name"],
            account_type_code=values["account_type_code"],
            currency=money_currency(values["currency_code"]),
            cash_account_ref=values.get("cash_account_ref"),
            number=None,
            holds=values.get("holds") or "our_money",
        )
        return made.id
    except ValueError as exc:
        raise _refused(exc) from exc


def change_account(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = ctx.db.get(BankAccount, record_id)
    # The ledger account is named here once; after that by its own action.
    named = () if row.cash_account_ref else ("cash_account_ref",)
    _fixed(row, values, ("account_name", *named))
    try:
        service.update_bank_account(
            ctx.db,
            tenant_id=ctx.tenant_id,
            account_id=record_id,
            account_name=values.get("account_name", row.account_name),
            cash_account_ref=values.get("cash_account_ref", row.cash_account_ref),
        )
    except ValueError as exc:
        raise _refused(exc) from exc


def _money(ctx: ListContext, account_id: Any, value: Any) -> Money:
    account = ctx.db.get(BankAccount, account_id)
    if account is None or account.tenant_id != ctx.tenant_id:
        raise ConflictError("Choose a bank account.", code="blocked")
    return Money.of(value, Currency(account.currency_code, account.minor_units))


def create_transfer(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """Money moved between two of our own accounts, by the money command."""
    from dotmac_banking.commands import record_transfer

    value = TransferInput(
        reference=values["reference"],
        from_account_id=values["from_account_id"],
        to_account_id=values["to_account_id"],
        on=values["on"],
        amount=_money(ctx, values["from_account_id"], values["amount"]),
        rate=values.get("rate"),
        rate_reason=str(values.get("rate_reason") or "").strip(),
    )
    return record_transfer(ctx, value, key=Key("form", str(record_id))).record_id


def book_transfer_button(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    from dotmac_banking.commands import book_transfer

    book_transfer(
        ctx, UUID(str(record_id)), key=Key("form", ctx.key or f"b:{record_id}")
    )


def create_observation(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    """Money we know came or went that no statement line shows yet."""
    from dotmac_banking.commands import record_cash_observation

    value = CashObservationInput(
        account_id=values["account_id"],
        effective_on=values["effective_on"],
        direction=StatementLineDirection(values["direction"]),
        amount=_money(ctx, values["account_id"], values["amount"]),
        source_ref=values["source_ref"],
        source_version="1",
        evidence_ref=values["evidence_ref"],
        description=values["description"],
        reference=values.get("reference"),
        counterparty_ref=values.get("counterparty_ref"),
    )
    key = Key("form", str(record_id))
    return record_cash_observation(ctx, value, key=key).record_id


def withdraw_observation_button(
    ctx: ListContext, record_id: UUID | str, values: Mapping[str, Any]
) -> None:
    from dotmac_banking.commands import withdraw_cash_observation

    withdraw_cash_observation(
        ctx,
        UUID(str(record_id)),
        reason=str(values.get("why") or ""),
        key=Key("form", ctx.key or f"w:{record_id}"),
    )
