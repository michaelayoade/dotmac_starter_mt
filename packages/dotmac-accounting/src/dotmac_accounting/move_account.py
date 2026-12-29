"""An account with postings moves to a new one from a day.

Nothing posted changes: an ordinary journal dated that day takes the balance
from the old account to the new, each department and project by itself, and the
old account is retired. The journal is posted by its own "Post", with its right,
period and second-person rule; where that refuses, nothing at all is done.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.action_preview import Worked, confirm_worked
from dotmac_kernel.audit_record import person_asking
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import ALREADY_DONE, DONE, Key
from dotmac_kernel.display import company_day
from dotmac_kernel.exceptions import DomainError
from dotmac_kernel.lists import ListContext, SaidRefusal
from dotmac_kernel.record_actions import carry_out
from dotmac_kernel.record_kind import ActionField, action
from dotmac_kernel.web_surfaces import LocalizedText
from sqlalchemy import func, select

from dotmac_accounting import service
from dotmac_accounting.contracts import (
    AccountClass,
    AccountingError,
    AccountKind,
    CreateAccount,
    CreateJournal,
    JournalKind,
    JournalLineInput,
    RetireAccount,
    SourceIdentity,
)
from dotmac_accounting.held_accounts import held_accounts, refusal
from dotmac_accounting.ledger import _functional_currency, before_the_books
from dotmac_accounting.management_reports import _year_of
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    Budget,
    JournalEntry,
    PostedLedgerDimension,
    PostedLedgerLine,
)
from dotmac_accounting.module_accounts import module_accounts
from dotmac_accounting.uses import _used

ZERO = Decimal(0)


@dataclass(frozen=True, slots=True)
class _Plan:
    old: Account
    #: ``None``: it is made by the move.
    new: Account | None
    code: str
    name: str
    category_id: UUID
    day: date
    currency: str
    #: ``(department and project values, debit less credit)``, none nought.
    balances: tuple[tuple[tuple[UUID, ...], Decimal], ...]
    #: What the move does that the journal doesn't show.
    warnings: tuple[str, ...] = ()


def _of_this_year(ctx: ListContext, account_id: UUID, day: date) -> date:
    """The first day of the year of ``day``, for income and spending: an earlier
    year's balance is its year close's to take, on the account it stands on."""
    year = _year_of(ctx.db, TenantScope(ctx.tenant_id), day)
    if year is None:
        raise SaidRefusal("That day is in no fiscal year.")
    earlier = ctx.db.execute(
        select(
            func.coalesce(func.sum(PostedLedgerLine.debit), 0),
            func.coalesce(func.sum(PostedLedgerLine.credit), 0),
        ).where(
            PostedLedgerLine.tenant_id == ctx.tenant_id,
            PostedLedgerLine.account_id == account_id,
            PostedLedgerLine.posting_date < year.start_date,
        )
    ).one()
    if Decimal(earlier[0]) != Decimal(earlier[1]):
        raise SaidRefusal("Close last year first.")
    return year.start_date


def _balances(
    ctx: ListContext, account_id: UUID, day: date, since: date | None = None
) -> tuple[tuple[tuple[UUID, ...], Decimal], ...]:
    of_account = (
        PostedLedgerLine.tenant_id == ctx.tenant_id,
        PostedLedgerLine.account_id == account_id,
    )
    later = select(PostedLedgerLine.id).where(
        *of_account, PostedLedgerLine.posting_date > day
    )
    if ctx.db.scalar(later.limit(1)) is not None:
        raise SaidRefusal(
            "Something is posted on this account after that day: take a later."
        )
    if since is not None:
        of_account += (PostedLedgerLine.posting_date >= since,)
    values: dict[UUID, list[UUID]] = {}
    for line_id, value_id in ctx.db.execute(
        select(
            PostedLedgerDimension.ledger_line_id,
            PostedLedgerDimension.dimension_value_id,
        )
        .join(
            PostedLedgerLine,
            (PostedLedgerLine.tenant_id == PostedLedgerDimension.tenant_id)
            & (PostedLedgerLine.id == PostedLedgerDimension.ledger_line_id),
        )
        .where(*of_account)
    ):
        values.setdefault(line_id, []).append(value_id)
    totals: dict[tuple[UUID, ...], Decimal] = {}
    for line_id, debit, credit in ctx.db.execute(
        select(
            PostedLedgerLine.id, PostedLedgerLine.debit, PostedLedgerLine.credit
        ).where(*of_account)
    ):
        held = tuple(sorted(values.get(line_id, ()), key=str))
        totals[held] = totals.get(held, ZERO) + debit - credit
    return tuple(
        (held, total)
        for held, total in sorted(totals.items(), key=lambda item: str(item[0]))
        if total
    )


def _plan(ctx: ListContext, record_id: Any, values: Mapping[str, Any]) -> _Plan:
    if not (
        ctx.can("accounting.journal.change") and ctx.can("accounting.journal.post")
    ):
        raise SaidRefusal("The move posts a journal: you may not post one.")
    old = ctx.db.get(Account, UUID(str(record_id)), with_for_update=True)
    if old is None or old.tenant_id != ctx.tenant_id:
        raise SaidRefusal("There is no such account.")
    if not old.is_active or old.kind != AccountKind.POSTING:
        raise SaidRefusal("This account takes no postings.")
    if old.is_cash:
        raise SaidRefusal(
            "Cash and bank are moved on the bank account's page, not here."
        )
    if old.id in module_accounts(ctx.db, ctx.tenant_id):
        raise SaidRefusal("A module keeps this account: give it another one first.")
    held = held_accounts(ctx.db, ctx.tenant_id)
    if str(old.id) in held:
        raise SaidRefusal(refusal(held[str(old.id)][0]))
    if _used(ctx, old.id):
        raise SaidRefusal("Give what this account is used for to another one first.")
    currency = _functional_currency(ctx.db, ctx.tenant_id)
    if not currency or old.currency_code not in (None, currency):
        raise SaidRefusal("An account kept in another currency is not moved here.")
    day = values.get("day")
    if isinstance(day, str):
        day = date.fromisoformat(day) if day else None
    today = company_day(ctx.db, ctx.tenant_id, ctx.now)
    if not isinstance(day, date) or day > today:
        raise SaidRefusal("Give a day, not after today.")
    code = str(values.get("new_code") or "").strip().upper()
    if not code or code == old.code:
        raise SaidRefusal("Give the new account's code.")
    new = ctx.db.scalar(
        select(Account)
        .where(Account.tenant_id == ctx.tenant_id, Account.code == code)
        .with_for_update()
    )
    typed = str(values.get("new_name") or "").strip()
    if new is not None and typed and typed != new.name:
        raise SaidRefusal("That account keeps its own name: leave the name empty.")
    name = typed or (new or old).name
    category_id = UUID(str(values.get("new_category") or (new or old).category_id))
    was = ctx.db.get(AccountCategory, old.category_id)
    now = ctx.db.get(AccountCategory, category_id)
    if (
        was is None
        or now is None
        or now.tenant_id != ctx.tenant_id
        or now.account_class != was.account_class
    ):
        raise SaidRefusal("The new account stays in the same group.")
    if new is not None and str(new.id) in held:
        raise SaidRefusal(refusal(held[str(new.id)][0]))
    if new is not None:
        booked = select(PostedLedgerLine.id).where(
            PostedLedgerLine.tenant_id == ctx.tenant_id,
            PostedLedgerLine.account_id == new.id,
        )
        fits = (
            new.is_active
            and new.posting_allowed
            and new.kind == AccountKind.POSTING
            and not new.is_cash
            and new.category_id == category_id
            and new.normal_balance == old.normal_balance
            and new.currency_code in (None, currency)
        )
        if not fits or ctx.db.scalar(booked.limit(1)) is not None:
            raise SaidRefusal(
                "That code is an account already in use or of another kind.",
            )
    since = None
    if was.account_class in (AccountClass.REVENUE, AccountClass.EXPENSE):
        since = _of_this_year(ctx, old.id, day)
    balances = _balances(ctx, old.id, day, since)
    if balances and (why := before_the_books(ctx.db, ctx.tenant_id, day)):
        raise SaidRefusal(f"{why} Give a later day.")
    plan = _Plan(old, new, code, name, category_id, day, currency, balances)
    return replace(plan, warnings=_warnings(ctx, plan, since))


def _warnings(ctx: ListContext, plan: _Plan, since: date | None) -> tuple[str, ...]:
    found = []
    if since is not None and plan.day != since:
        found.append(
            "The column of the month will hold the year so far. The first day of "
            "a year avoids this."
        )
    budgeted = select(Budget.id).where(
        Budget.tenant_id == ctx.tenant_id,
        Budget.account_id == plan.old.id,
        Budget.removed.is_(False),
    )
    if ctx.db.scalar(budgeted.limit(1)) is not None:
        found.append(f"The budget stays on {plan.old.code}.")
    return tuple(found)


def _sides(total: Decimal) -> tuple[Decimal, Decimal]:
    return (total, ZERO) if total > 0 else (ZERO, -total)


def _works(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> Worked:
    plan = _plan(ctx, record_id, values)
    rows: list[tuple[str, ...]] = []
    for _held, total in plan.balances:
        for code, name, amount in (
            (plan.old.code, plan.old.name, -total),
            (plan.code, plan.name, total),
        ):
            debit, credit = _sides(amount)
            rows.append(
                (f"{code} {name}", f"{debit:,.2f}", f"{credit:,.2f}"),
            )
    rows.extend((said, "", "") for said in plan.warnings)
    moved = sum((total for _, total in plan.balances), ZERO)
    return Worked(
        columns=(f"Journal of {plan.day.isoformat()}", "Debit", "Credit"),
        rows=tuple(rows),
        totals=(
            (f"Balance of {plan.old.code} after, {plan.currency}", ZERO),
            (f"Balance of {plan.code} after, {plan.currency}", moved),
        ),
    )


def move(ctx: ListContext, record_id: str, values: Mapping[str, Any]) -> None:
    plan = _plan(ctx, record_id, values)
    confirm_worked()
    scope, actor = TenantScope(ctx.tenant_id), person_asking(ctx.db) or "system"
    old = plan.old
    said = f"Account {old.code} moved to {plan.code}"
    try:
        new = plan.new or service.create_account(
            ctx.db,
            scope=scope,
            command=CreateAccount(
                code=plan.code,
                name=plan.name,
                category_id=plan.category_id,
                kind=AccountKind.POSTING,
                normal_balance=old.normal_balance,
                description=old.description,
                parent_id=old.parent_id,
                currency_code=old.currency_code,
            ),
        )
        if plan.balances:
            lines: list[JournalLineInput] = []
            for held, total in plan.balances:
                for account_id, amount in ((old.id, -total), (new.id, total)):
                    debit, credit = _sides(amount)
                    lines.append(
                        JournalLineInput(account_id, debit, credit, said, held)
                    )
            made = uuid4()
            number = f"MOVE-{old.code}-{plan.day:%y%m%d}"
            journal = service.create_journal(
                ctx.db,
                scope=scope,
                command=CreateJournal(
                    number=number,
                    kind=JournalKind.STANDARD,
                    entry_date=plan.day,
                    posting_date=plan.day,
                    currency_code=plan.currency,
                    exchange_rate=Decimal(1),
                    description=said,
                    source=SourceIdentity(
                        "accounting",
                        "journal",
                        str(made),
                        "1",
                        hashlib.sha256(str(made).encode()).hexdigest(),
                    ),
                    lines=tuple(lines),
                    reference=said,
                    made_by=person_asking(ctx.db),
                ),
                idempotency_key=f"move_account:{ctx.key}",
                idempotency_expires_at=None,
                recorded_at=ctx.now,
            )
            answer = carry_out(
                ctx,
                JournalEntry,
                "post",
                journal.id,
                key=Key("form", f"move_account:{ctx.key}"),
            )
            if answer.outcome not in (DONE, ALREADY_DONE):
                raise SaidRefusal("The journal could not be posted.")
        service.retire_account(
            ctx.db,
            scope=scope,
            # nothing above uses it and no module keeps it
            command=RetireAccount(old.id, said, actor, 0),
            idempotency_key=f"move_account:{ctx.key}",
            idempotency_expires_at=None,
            changed_at=ctx.now,
        )
    except (AccountingError, DomainError, ValueError) as exc:
        raise SaidRefusal(str(exc)) from exc


def _categories(ctx: ListContext) -> list[tuple[str, LocalizedText]]:
    rows = ctx.db.scalars(
        select(AccountCategory)
        .where(
            AccountCategory.tenant_id == ctx.tenant_id,
            AccountCategory.is_active.is_(True),
        )
        .order_by(AccountCategory.code)
    )
    return [
        (str(row.id), LocalizedText("accounting.move_category_choice", row.name))
        for row in rows
    ]


MOVE_ACCOUNT = action(
    "move_to",
    LocalizedText("accounting.move_to", "Move to a new account"),
    "accounting.account.change",
    move,
    ask=(
        ActionField(
            "new_code",
            LocalizedText("accounting.field.new_code", "New code"),
            required=True,
        ),
        ActionField(
            "new_name",
            LocalizedText("accounting.field.new_name", "New name (empty: the same)"),
        ),
        ActionField(
            "new_category",
            LocalizedText("accounting.field.new_category", "Category (empty: same)"),
            kind="select",
            options=_categories,
        ),
        ActionField(
            "day",
            LocalizedText("accounting.field.from_day", "From"),
            kind="date",
            required=True,
        ),
    ),
    confirm=LocalizedText("accounting.move_confirm", "Move this account?"),
    applies_to=lambda row: str(row.get("is_active")) not in ("False", "false"),
    works_out=_works,
)

__all__ = ["MOVE_ACCOUNT"]
