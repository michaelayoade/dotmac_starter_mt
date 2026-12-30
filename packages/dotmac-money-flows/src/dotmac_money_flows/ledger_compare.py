"""Each provider's account in the books against what the provider says it holds
(D-612). A check, never a booking; shown beside the bank accounts
(``banking.compared_balances``).

    said = confirmed payments - refunds and chargebacks
           - payments paid out + money the provider netted off a payout
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Final
from uuid import UUID

from dotmac_billing import (
    booked_payouts,
    cash_account_of,
    settlements_in_a_bank,
    settlements_recorded,
)
from dotmac_kernel.booking import (
    Compared,
    bank_ledger_account_refs,
    has_books,
    ledger_balance,
)
from dotmac_kernel.contributions import Partner
from dotmac_kernel.display import company_day
from dotmac_kernel.money_checks import MoneyRow, NotHere
from dotmac_payments import provider_currencies, provider_position
from sqlalchemy.orm import Session

_ZERO: Final = Decimal(0)


def _source(provider: str) -> str:
    return f"payments:{provider}"


def _facts(
    db: Session, tenant_id: UUID, provider: str, currency: str, upto: date
) -> tuple[Decimal, Decimal, Decimal]:
    """(what the provider says it holds, confirmed and on no account, paid out
    and not booked)."""
    position = provider_position(db, tenant_id, provider, currency, upto)
    source = _source(provider)
    # a transfer that came into a bank (D-608) is not money the provider holds
    at_bank = settlements_in_a_bank(db, tenant_id, source, position.confirmed)
    confirmed = {k: v for k, v in position.confirmed.items() if k not in at_bank}
    booked = booked_payouts(db, tenant_id)
    held = settlements_recorded(db, tenant_id, source, confirmed)
    left = position.paid_out
    said = (
        sum(confirmed.values(), _ZERO) - position.given_back - sum(left.values(), _ZERO)
    )
    on_none = sum((v for k, v in confirmed.items() if k not in held), _ZERO)
    not_booked = sum((v for k, v in left.items() if k not in booked), _ZERO)
    return said, on_none, not_booked


def compared(db: Session, tenant_id: UUID, upto: date) -> list[Compared]:
    """One for each ledger account and currency providers' money is booked to."""
    if not has_books():
        return []
    seen = provider_currencies(db, tenant_id)
    day = min(upto, company_day(db, tenant_id, datetime.now(UTC)))
    groups: dict[tuple[str | None, str], list[str]] = {}
    for provider, currency in seen:
        account = cash_account_of(db, tenant_id, _source(provider))
        groups.setdefault((account, currency), []).append(provider)
    by_hand = cash_account_of(db, tenant_id, "by_hand")
    banks = bank_ledger_account_refs(db, tenant_id)
    found = []
    for (account, currency), providers in groups.items():
        name = f"Held by {', '.join(providers)}"
        why = ""
        if account is None:
            why = "no ledger account is set for it"
        elif account == by_hand or account in banks:
            why = "its ledger account also takes money the provider doesn't hold"
        books = (
            None
            if why or account is None
            else ledger_balance(db, tenant_id, account, currency, day)
        )
        if books is None:
            problem = why or "the ledger can't say its balance"
            found.append(Compared(name, currency, day, problem=problem))
            continue
        facts = [_facts(db, tenant_id, p, currency, day) for p in providers]
        said, on_none, payout = (
            sum(column, _ZERO) for column in zip(*facts, strict=True)
        )
        causes = tuple(
            (label, amount)
            for label, amount in (
                ("confirmed, not recorded as held by the provider", on_none),
                ("payouts recorded, not booked", payout),
                ("bookings not in the books", books.not_booked),
                ("booked on a later day", books.later),
            )
            if amount
        )
        found.append(
            Compared(
                name,
                currency,
                day,
                said=said,
                ledger=books.balance,
                causes=causes,
                unexplained=books.balance
                - said
                + on_none
                - payout
                + books.not_booked
                + books.later,
            )
        )
    return found


class _Providers:
    def compared(self, db: Session, tenant_id: UUID, upto: date) -> Sequence[Compared]:
        return compared(db, tenant_id, upto)


PARTNER: Final = Partner("money_flows", _Providers())


def differing_rows(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """No amount: the figures are read on the bank accounts' pages."""
    if not has_books():
        raise NotHere("there is no ledger here to compare with")
    return tuple(
        MoneyRow(f"{x.name} {x.currency}", None, None)
        for x in compared(db, tenant_id, company_day(db, tenant_id, datetime.now(UTC)))
        if x.problem or x.unexplained
    )


__all__ = ["PARTNER", "compared", "differing_rows"]
