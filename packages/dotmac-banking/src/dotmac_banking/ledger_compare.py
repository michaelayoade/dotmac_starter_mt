"""The ledger balance of a bank account against its statement (D-612).

A check, never a booking. One comparison for each ledger account and currency,
at one closing day: the newest on which every open bank account that books there
has a statement closing with a balance.

    should = statement closing - on the bank, not matched
                              + noted here, not on the statement
    difference = ledger balance - should

Each cause is shown with its own sum, money in and money out apart, so that two
that cancel each other are both seen. Where nothing can be compared it says so;
it is never counted as agreeing.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_kernel.booking import Compared, has_books, ledger_balance
from dotmac_kernel.contributions import active_contributions
from dotmac_kernel.deps import authorize_party
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Tenant
from dotmac_kernel.money_checks import MoneyRow, NotHere
from dotmac_kernel.records import Entry
from dotmac_kernel.setting_scopes import SettingScope
from dotmac_kernel.settings_resolver import resolve_strict
from sqlalchemy import select
from sqlalchemy.orm import Session

from dotmac_banking.matching import WINDOW_DAYS
from dotmac_banking.models import (
    BankAccount,
    BankStatement,
    BankStatementLine,
    CashAccountObservation,
    MatchAllocation,
    MatchDecision,
    Reconciliation,
)
from dotmac_banking.paid_into import (
    BOOKED_FROM_LINE,
    EXPECTED_MONEY,
    not_matched,
    untied,
)
from dotmac_banking.private_lines import NO_LIST

#: Another module's money against its ledger account, such as a provider's:
#: ``compared(db, tenant_id, upto) -> Sequence[Compared]``.
COMPARED_BALANCES: Final = "banking.compared_balances"
#: Seeing the ledger's figures needs both.
_RIGHTS: Final = ("banking.reconciliation.prepare", "accounting.report.read")


@dataclass(frozen=True, slots=True)
class BankCompared:
    accounts: tuple[UUID, ...]
    private: bool
    found: Compared
    #: Bookings in this currency, not in the books, with no account chosen yet.
    unnamed: int = 0


def _signed(direction: str, amount: Decimal) -> Decimal:
    return amount if direction == "credit" else -amount


def _closings(db: Session, tenant_id: UUID, account_id: UUID) -> dict[date, Decimal]:
    """The closing balance of each day a statement ends on; the newest wins."""
    rows = db.execute(
        select(BankStatement.period_end, BankStatement.closing_balance)
        .where(
            BankStatement.tenant_id == tenant_id,
            BankStatement.account_id == account_id,
            BankStatement.closing_balance.is_not(None),
        )
        .order_by(BankStatement.created_at)
    )
    return dict(rows.tuples().all())


def _unmatched(
    db: Session, tenant_id: UUID, account_id: UUID, cutoff: date
) -> tuple[list[Decimal], list[Decimal]]:
    """What is left over at the day, signed: on the bank only, noted here only."""
    start = db.scalar(
        select(BankStatement.period_start)
        .where(
            BankStatement.tenant_id == tenant_id,
            BankStatement.account_id == account_id,
        )
        .order_by(BankStatement.period_start)
        .limit(1)
    )
    if start is None:
        return [], []
    lines = {
        x.id: x
        for x in db.scalars(
            select(BankStatementLine)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(
                BankStatementLine.tenant_id == tenant_id,
                BankStatement.account_id == account_id,
                BankStatementLine.transaction_date.between(start, cutoff),
                BankStatementLine.check_state != "double",
            )
        )
    }
    noted = {
        x.id: x
        for x in db.scalars(
            select(CashAccountObservation).where(
                CashAccountObservation.tenant_id == tenant_id,
                CashAccountObservation.account_id == account_id,
                CashAccountObservation.status == "standing",
                CashAccountObservation.effective_on.between(start, cutoff),
            )
        )
    }
    of_line: dict[UUID, Decimal] = {}
    of_noted: dict[UUID, Decimal] = {}
    for part, line_id in db.execute(
        select(MatchAllocation, MatchDecision.statement_line_id)
        .join(MatchDecision, MatchDecision.id == MatchAllocation.decision_id)
        .where(
            MatchDecision.tenant_id == tenant_id,
            MatchDecision.status == "accepted",
            MatchAllocation.observation_id.in_(noted),
        )
    ):
        # a match across the day leaves both sides open at the day
        if line_id in lines:
            of_line[line_id] = of_line.get(line_id, Decimal(0)) + part.amount
            of_noted[part.observation_id] = (
                of_noted.get(part.observation_id, Decimal(0)) + part.amount
            )
    return (
        [
            _signed(x.direction, rest)
            for x in lines.values()
            if (rest := x.amount - of_line.get(x.id, Decimal(0)))
        ],
        [
            _signed(x.direction, rest)
            for x in noted.values()
            if (rest := x.amount - of_noted.get(x.id, Decimal(0)))
        ],
    )


def _unnamed(
    db: Session,
    tenant_id: UUID,
    account_id: UUID,
    currency: str,
    first: date,
    cutoff: date,
    used: set[str],
) -> list[Decimal]:
    """D-1082: payments that name no bank, of the amount of a line booked to
    this one from the line itself, near its day. One payment for one line."""
    if not active_contributions(EXPECTED_MONEY):
        return []
    scope = SettingScope.tenant(tenant_id)
    near = timedelta(days=int(resolve_strict(db, WINDOW_DAYS, scope=scope)))
    amounts = {
        paid
        for _, paid in untied(
            db, tenant_id, "", currency, None, first - near, cutoff + near
        )
    }
    if not amounts:
        return []
    noted = CashAccountObservation
    lines = db.execute(
        select(noted.amount, noted.effective_on)
        .where(
            noted.tenant_id == tenant_id,
            noted.account_id == account_id,
            noted.direction == "credit",
            noted.status == "standing",
            noted.source_ref.startswith(BOOKED_FROM_LINE),
            noted.effective_on.between(first, cutoff),
        )
        .order_by(noted.effective_on, noted.id)
    ).all()
    found: list[Decimal] = []
    for amount, day in lines:
        if amount not in amounts:
            continue
        for ref, paid in untied(
            db, tenant_id, "", currency, amount, day - near, day + near
        ):
            if ref not in used:
                used.add(ref)
                found.append(paid)
                break
    return found


def _causes(*pairs: tuple[str, Decimal]) -> tuple[tuple[str, Decimal], ...]:
    return tuple((said, amount) for said, amount in pairs if amount)


def _group(
    db: Session,
    tenant_id: UUID,
    ref: str,
    currency: str,
    accounts: Sequence[BankAccount],
    upto: date,
) -> BankCompared:
    name = ", ".join(x.account_name for x in accounts)
    ids = tuple(x.id for x in accounts)
    private = any(x.is_private for x in accounts)

    def not_compared(why: str, day: date | None = None) -> BankCompared:
        found = Compared(name, currency, day, problem=why)
        return BankCompared(ids, private, found)

    closings = {x.id: _closings(db, tenant_id, x.id) for x in accounts}
    open_ones = [x for x in accounts if x.status != "closed"] or list(accounts)
    days = set.intersection(
        *({d for d in closings[x.id] if d <= upto} for x in open_ones)
    )
    if not days:
        return not_compared("no day on which every account has a statement closing")
    cutoff = max(days)
    closing = Decimal(0)
    bank: list[Decimal] = []
    noted: list[Decimal] = []
    named: list[Decimal] = []
    unnamed: list[Decimal] = []
    used: set[str] = set()
    for account in accounts:
        # a closed account stands at its last statement
        held = [d for d in closings[account.id] if d <= cutoff]
        if held:
            closing += closings[account.id][max(held)]
        only_bank, only_noted = _unmatched(db, tenant_id, account.id, cutoff)
        first = min(closings[account.id], default=cutoff).replace(day=1)
        unnamed += _unnamed(db, tenant_id, account.id, currency, first, cutoff, used)
        # named as a cause and left unexplained: it may stand booked twice
        named += not_matched(
            db,
            tenant_id,
            account.account_code,
            currency,
            None,
            first,
            cutoff,
        )
        bank += only_bank
        noted += only_noted
    books = ledger_balance(db, tenant_id, ref, currency, cutoff)
    if books is None:
        return not_compared("the ledger can't say its balance", cutoff)
    said = closing - sum(bank, Decimal(0)) + sum(noted, Decimal(0))
    difference = books.balance - said
    zero = Decimal(0)
    found = Compared(
        name,
        currency,
        cutoff,
        said=said,
        ledger=books.balance,
        causes=_causes(
            ("statement closing", closing),
            (
                "on the bank, not matched: money in",
                sum((a for a in bank if a > 0), zero),
            ),
            (
                "on the bank, not matched: money out",
                sum((a for a in bank if a < 0), zero),
            ),
            (
                "noted, not on the statement: money in",
                sum((a for a in noted if a > 0), zero),
            ),
            (
                "noted, not on the statement: money out",
                sum((a for a in noted if a < 0), zero),
            ),
            ("payments recorded as paid into it, not matched", sum(named, zero)),
            (
                "payments naming no bank, of the amount of a line booked here",
                sum(unnamed, zero),
            ),
            ("bookings not in the books", books.not_booked),
            ("booked on a later day", books.later),
        ),
        unexplained=difference + books.not_booked + books.later,
    )
    return BankCompared(ids, private, found, books.unnamed)


def banks(db: Session, tenant_id: UUID, upto: date) -> list[BankCompared]:
    groups: dict[tuple[str, str], list[BankAccount]] = {}
    unnamed_accounts = []
    for account in db.scalars(
        select(BankAccount)
        .where(BankAccount.tenant_id == tenant_id)
        .order_by(BankAccount.account_name)
    ):
        if account.cash_account_ref:
            key = (account.cash_account_ref, account.currency_code)
            groups.setdefault(key, []).append(account)
        elif account.status != "closed":
            unnamed_accounts.append(account)
    found = [
        _group(db, tenant_id, ref, currency, accounts, upto)
        for (ref, currency), accounts in groups.items()
        # closed accounts alone have nothing left to compare
        if any(x.status != "closed" for x in accounts)
    ]
    found += [
        BankCompared(
            (x.id,),
            x.is_private,
            Compared(
                x.account_name,
                x.currency_code,
                None,
                problem="no ledger account is named",
            ),
        )
        for x in unnamed_accounts
    ]
    return found


def others(db: Session, tenant_id: UUID, upto: date) -> list[Compared]:
    found: Any = active_contributions(COMPARED_BALANCES)
    return [one for partner in found for one in partner.compared(db, tenant_id, upto)]


def lines_of(found: Compared, unnamed: int = 0) -> list[str]:
    """In words, for the page."""
    head = f"{found.name} ({found.currency})"
    if found.as_of is not None:
        head += f" at {found.as_of.isoformat()}"
    if found.problem:
        return [f"{head}: not compared, {found.problem}"]
    out = [
        f"{head}: ledger {found.ledger}, should be {found.said}, "
        f"difference {found.difference}, unexplained {found.unexplained}"
    ]
    out += [f"{head}: {said} {amount}" for said, amount in found.causes]
    if unnamed:
        out.append(
            f"{head}: {unnamed} booking(s) not in the books with no account chosen"
        )
    return out


def _may(ctx: ListContext, codes: Sequence[str]) -> bool:
    tenant = ctx.db.get(Tenant, ctx.tenant_id)
    return tenant is not None and all(
        authorize_party(ctx.db, tenant=tenant, party=ctx.actor, code=code)
        for code in codes
    )


def _section(
    ctx: ListContext, account_id: UUID, *, limit: int, offset: int
) -> Sequence[Entry]:
    # the books' own right beside banking's: no section without both
    if not has_books() or not _may(ctx, _RIGHTS):
        return ()
    today = company_day(ctx.db, ctx.tenant_id, datetime.now(UTC))
    said: list[str] = []
    for one in banks(ctx.db, ctx.tenant_id, today):
        if account_id not in one.accounts:
            continue
        if one.private and not _may(ctx, (NO_LIST,)):
            continue
        said += lines_of(one.found, one.unnamed)
        # the providers that pay into the books in this currency
        for other in others(ctx.db, ctx.tenant_id, today):
            if other.currency == one.found.currency:
                said += lines_of(other)
    now = datetime.now(UTC)
    return [
        Entry(str(number), now, "", text)
        for number, text in enumerate(said[offset : offset + limit], start=offset)
    ]


def account_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    account = ctx.db.get(BankAccount, UUID(record_id))
    if account is None or account.tenant_id != ctx.tenant_id:
        return ()
    return _section(ctx, account.id, limit=limit, offset=offset)


def reconciliation_section(
    ctx: ListContext, record_id: str, *, limit: int, offset: int
) -> Sequence[Entry]:
    row = ctx.db.get(Reconciliation, UUID(record_id))
    if row is None or row.tenant_id != ctx.tenant_id or row.account_id is None:
        return ()
    return _section(ctx, row.account_id, limit=limit, offset=offset)


def _all(db: Session, tenant_id: UUID) -> list[BankCompared]:
    if not has_books():
        raise NotHere("there is no ledger here to compare with")
    found = banks(db, tenant_id, company_day(db, tenant_id, datetime.now(UTC)))
    if not found:
        raise NotHere("no bank account to compare")
    return found


def differing_rows(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    """No amount: who may see the figures sees them on the account's page."""
    return tuple(
        MoneyRow(str(x.accounts[0]), None, None)
        for x in _all(db, tenant_id)
        if not x.found.problem and x.found.unexplained
    )


def uncompared_rows(db: Session, tenant_id: UUID) -> tuple[MoneyRow, ...]:
    return tuple(
        MoneyRow(str(x.accounts[0]), None, None)
        for x in _all(db, tenant_id)
        if x.found.problem
    )


__all__ = [
    "COMPARED_BALANCES",
    "BankCompared",
    "account_section",
    "banks",
    "differing_rows",
    "lines_of",
    "others",
    "reconciliation_section",
    "uncompared_rows",
]
