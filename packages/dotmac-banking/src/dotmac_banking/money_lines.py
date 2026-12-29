"""A statement line for a module that books what came in: the line with its
facts, asked in one go and only for who may see it. Whether a payout waits on it
is ``reads.payout_waits``; whether a payment is noted already is
``standing_observation``."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from uuid import UUID

from dotmac_kernel.exceptions import ForbiddenError
from dotmac_kernel.lists import ListContext

from dotmac_banking.commands import ask_private
from dotmac_banking.private_lines import private_right_of
from dotmac_banking.reads import line_with_account, payout_waits


@dataclass(frozen=True, slots=True)
class MoneyLine:
    id: UUID
    account_id: UUID
    #: Our name of that account, as a payment names the bank it came into.
    account_code: str
    currency_code: str
    amount: Decimal
    transaction_date: date
    description: str
    reference: str | None
    credit: bool
    matched: bool
    #: Its words are not copied where more people read.
    private: bool
    #: A payout of this amount that no standing match has taken: the line is
    #: the provider's.
    awaited: bool
    #: False for the account of a company card: what is owed there isn't ours.
    our_money: bool


def money_line(ctx: ListContext, line_id: UUID) -> MoneyLine | None:
    """``None``: no such line, or not one this person may see; who may not see
    it learns nothing of it."""
    found = line_with_account(ctx.db, ctx.tenant_id, line_id)
    if found is None:
        return None
    line, account = found
    try:
        ask_private(ctx, line.id)
    except ForbiddenError:
        return None
    return MoneyLine(
        id=line.id,
        account_id=account.id,
        account_code=account.account_code,
        currency_code=account.currency_code,
        amount=line.amount,
        transaction_date=line.transaction_date,
        description=line.description,
        reference=line.reference,
        credit=str(getattr(line.direction, "value", line.direction)) == "credit",
        matched=line.is_matched,
        private=bool(private_right_of(ctx, line.id)),
        awaited=payout_waits(ctx.db, ctx.tenant_id, account.id, line.amount),
        our_money=getattr(account, "holds", "our_money") == "our_money",
    )


__all__ = ["MoneyLine", "money_line"]
