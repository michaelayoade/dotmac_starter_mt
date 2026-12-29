"""What a person makes and changes on the ledger's pages."""

from __future__ import annotations

from calendar import monthrange
from collections.abc import Callable, Mapping
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from dotmac_kernel.audit_record import person_asking
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.exceptions import BadRequestError, ConflictError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.rates import document_rate

from dotmac_accounting import service
from dotmac_accounting.contracts import (
    AccountClass,
    AccountingError,
    AccountKind,
    CreateAccount,
    CreateAccountCategory,
    CreateFiscalPeriod,
    CreateFiscalYear,
    NormalBalance,
    RecodeAccount,
    UpdateAccountFlags,
)
from dotmac_accounting.hand_journals import exact_sides
from dotmac_accounting.ledger import _functional_currency, given_rate
from dotmac_accounting.models import (
    Account,
    AccountCategory,
    Budget,
    FiscalYear,
    OpeningLine,
    OpeningSet,
    Revaluation,
    RevaluationRate,
    StatementLayoutLine,
    YearClose,
)


def _refuse(why: str) -> ConflictError:
    return ConflictError(why, code="blocked")


def _mine(ctx: ListContext, model: Any, record_id: UUID, what: str) -> Any:
    found = ctx.db.get(model, record_id)
    if found is None or found.tenant_id != ctx.tenant_id:
        raise _refuse(f"Choose {what}.")
    return found


def _add(ctx: ListContext, row: Any) -> UUID:
    ctx.db.add(row)
    ctx.db.flush()
    return row.id


def _asked(work: Callable[[], Any]) -> Any:
    """The service's refusal in the words a page shows."""
    try:
        return work()
    except (AccountingError, ValueError) as exc:
        raise _refuse(str(exc)) from exc


def create_category(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    return _asked(
        lambda: service.create_account_category(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateAccountCategory(
                values["code"],
                values["name"],
                AccountClass(values["account_class"]),
                values.get("description"),
                values.get("parent_id"),
            ),
        )
    ).id


def change_category(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    row = _mine(ctx, AccountCategory, record_id, "a category")
    name = str(values.get("name", row.name) or "").strip()
    if not name:
        raise _refuse("Give a name.")
    row.name = name
    row.description = values.get("description", row.description)
    ctx.db.flush()


def create_account(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    def make() -> Any:
        kind = AccountKind(values["kind"])
        return service.create_account(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateAccount(
                code=values["code"],
                name=values["name"],
                category_id=values["category_id"],
                kind=kind,
                normal_balance=NormalBalance(values["normal_balance"]),
                description=values.get("description"),
                parent_id=values.get("parent_id"),
                currency_code=values.get("currency_code") or None,
                posting_allowed=kind == AccountKind.POSTING,
                is_cash=bool(values.get("is_cash")),
            ),
        )

    return _asked(make).id


def change_account(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    """Name, description and the cash mark at any time. Code, kind, category,
    side and currency only while nothing is booked on the account."""
    row = _mine(ctx, Account, record_id, "an account")
    code = str(values.get("code", row.code) or "").strip().upper()
    kind = AccountKind(values.get("kind", row.kind))
    category = values.get("category_id", row.category_id)
    side = NormalBalance(values.get("normal_balance", row.normal_balance))
    held = values.get("currency_code", row.currency_code)
    currency = str(held).strip().upper() if held else None
    recoded, rekinded = code != row.code, kind != row.kind
    moved = (category, side, currency) != (
        row.category_id,
        row.normal_balance,
        row.currency_code,
    )
    if (recoded or rekinded or moved) and service.has_bookings(
        ctx.db, ctx.tenant_id, row.id
    ):
        raise _refuse(
            "This account has bookings: its code, kind, category, side and "
            "currency stay."
        )
    name = str(values.get("name", row.name) or "").strip()
    if not name:
        raise _refuse("Give a name.")
    scope, actor = TenantScope(ctx.tenant_id), person_asking(ctx.db) or "system"
    said = "Corrected on the account's page"
    if recoded:
        _asked(
            lambda: service.recode_account(
                ctx.db,
                scope=scope,
                command=RecodeAccount(row.id, code, said, actor),
                idempotency_key=str(uuid4()),
                idempotency_expires_at=None,
                changed_at=ctx.now,
            )
        )
    if rekinded:
        _asked(
            lambda: service.update_account_flags(
                ctx.db,
                scope=scope,
                command=UpdateAccountFlags(
                    row.id,
                    said,
                    actor,
                    kind=kind,
                    posting_allowed=kind == AccountKind.POSTING and row.is_active,
                ),
                idempotency_key=str(uuid4()),
                idempotency_expires_at=None,
                changed_at=ctx.now,
            )
        )
    if moved:
        _mine(ctx, AccountCategory, category, "a category")
        row.category_id = category
        row.normal_balance = side
        row.currency_code = currency
    row.name = name
    row.description = values.get("description", row.description)
    cash = bool(values.get("is_cash", row.is_cash))
    if cash and not row.is_cash:
        _asked(lambda: service.refuse_card_as_cash(ctx.db, ctx.tenant_id, row.id))
    row.is_cash = cash
    ctx.db.flush()


def create_year(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> UUID:
    """A year and its months, one a calendar month, each still to be opened."""
    start, end = values["start_date"], values["end_date"]
    if (end - start).days > 731:
        raise _refuse("A year is no longer than two years.")
    scope = TenantScope(ctx.tenant_id)

    def make() -> Any:
        year = service.create_fiscal_year(
            ctx.db,
            scope=scope,
            command=CreateFiscalYear(values["code"], values["name"], start, end),
        )
        first, number = start, 1
        while first <= end:
            last = date(first.year, first.month, monthrange(first.year, first.month)[1])
            service.create_fiscal_period(
                ctx.db,
                scope=scope,
                command=CreateFiscalPeriod(
                    year.id, number, f"{first:%Y-%m}", first, min(last, end)
                ),
            )
            first, number = last + timedelta(days=1), number + 1
        return year

    return _asked(make).id


def _whole_percentage(values: Mapping[str, Any], row: Any = None) -> None:
    """A line with one of the two, or with accounts too, would count as a total
    and start the next total again without a word."""

    def said(name: str) -> Any:
        return values[name] if name in values else getattr(row, name, None)

    of, over = said("ratio_of"), said("ratio_over")
    if of is None and over is None:
        return
    if of is None or over is None:
        raise _refuse("Give both lines of a percentage, or neither.")
    if said("from_code") or said("to_code"):
        raise _refuse("A percentage line has no accounts.")


_LINE_FIELDS = frozenset({
    "layout_id", "position", "label", "from_code", "to_code", "reverse_sign",
    "ratio_of", "ratio_over", "is_active",
})


def _line_fields(values: Mapping[str, Any]) -> None:
    if set(values) - _LINE_FIELDS:
        raise _refuse("Only the fields of a statement layout line can be saved.")


def create_statement_line(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    _line_fields(values)
    _whole_percentage(values)
    given = dict(values)
    for name in ("from_code", "to_code"):
        given[name] = given.get(name) or ""
    ctx.db.add(StatementLayoutLine(id=record_id, tenant_id=ctx.tenant_id, **given))
    ctx.db.flush()
    return record_id


def change_statement_line(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> None:
    _line_fields(values)
    row = _mine(ctx, StatementLayoutLine, record_id, "a layout line")
    _whole_percentage(values, row)
    if "layout_id" in values:
        row.layout_id = values["layout_id"]
    if "position" in values:
        row.position = values["position"]
    if "label" in values:
        row.label = values["label"]
    if "from_code" in values:
        row.from_code = values["from_code"] or ""
    if "to_code" in values:
        row.to_code = values["to_code"] or ""
    if "reverse_sign" in values:
        row.reverse_sign = values["reverse_sign"]
    if "ratio_of" in values:
        row.ratio_of = values["ratio_of"]
    if "ratio_over" in values:
        row.ratio_over = values["ratio_over"]
    if "is_active" in values:
        row.is_active = values["is_active"]
    ctx.db.flush()


def change_budget(ctx: ListContext, record_id: UUID, values: Mapping[str, Any]) -> None:
    row = _mine(ctx, Budget, record_id, "a budget")
    if row.removed:
        raise _refuse("Put it back first.")
    amount = values.get("amount", row.amount)
    if amount is None or amount < 0:
        raise _refuse("A budget is not below nought.")
    row.amount = amount
    ctx.db.flush()


def create_opening_set(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    functional = _functional_currency(ctx.db, ctx.tenant_id)
    currency = values.get("currency_code") or functional
    rate = Decimal(1)
    if functional:
        rate = document_rate(
            ctx.db,
            ctx.tenant_id,
            currency,
            values["as_of"],
            actor_id=ctx.actor_id,
            document=("opening_set", record_id),
            given=given_rate(values),
            reason=str(values.get("rate_reason") or ""),
            to=functional,
        ) or Decimal(1)
    if not functional or (currency == functional) != (rate == 1):
        raise _refuse("Give a rate for a foreign currency, and only for one.")
    return _add(
        ctx,
        OpeningSet(
            id=record_id,
            tenant_id=ctx.tenant_id,
            account_set=values["account_set"].strip(),
            as_of=values["as_of"],
            currency_code=currency,
            exchange_rate=rate,
            status="draft",
        ),
    )


def create_opening_line(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    parent = _mine(ctx, OpeningSet, values["set_id"], "an opening set")
    if parent.status != "draft":
        raise _refuse("The set is booked. Reverse it first.")
    _mine(ctx, Account, values["account_id"], "an account")
    try:
        debit, credit = exact_sides(values, parent.currency_code)
    except BadRequestError as no:
        raise _refuse(str(no)) from None
    if debit < 0 or credit < 0 or (debit > 0) == (credit > 0):
        raise _refuse("A line has one side, above nought.")
    return _add(
        ctx,
        OpeningLine(
            id=record_id,
            tenant_id=ctx.tenant_id,
            set_id=parent.id,
            account_id=values["account_id"],
            debit=debit,
            credit=credit,
        ),
    )


def create_year_close(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    year = _mine(ctx, FiscalYear, values["fiscal_year_id"], "a fiscal year")
    return _add(
        ctx,
        YearClose(
            id=record_id,
            tenant_id=ctx.tenant_id,
            fiscal_year_id=year.id,
            status="draft",
        ),
    )


def create_revaluation(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    return _add(
        ctx,
        Revaluation(
            id=record_id,
            tenant_id=ctx.tenant_id,
            as_of=values["as_of"],
            status="draft",
        ),
    )


def create_revaluation_rate(
    ctx: ListContext, record_id: UUID, values: Mapping[str, Any]
) -> UUID:
    parent = _mine(ctx, Revaluation, values["revaluation_id"], "a revaluation")
    if parent.status != "draft":
        raise _refuse("It is booked. Reverse it first.")
    rate = given_rate(values)
    if rate is not None and rate <= 0:
        raise _refuse("A rate is above nought.")
    functional = _functional_currency(ctx.db, ctx.tenant_id)
    if functional:
        rate = document_rate(
            ctx.db,
            ctx.tenant_id,
            values["currency_code"],
            parent.as_of,
            actor_id=ctx.actor_id,
            document=("revaluation_rate", record_id),
            given=rate,
            reason=str(values.get("rate_reason") or ""),
            to=functional,
        )
    if rate is None:
        raise _refuse("Give the closing rate.")
    return _add(
        ctx,
        RevaluationRate(
            id=record_id,
            tenant_id=ctx.tenant_id,
            revaluation_id=parent.id,
            currency_code=values["currency_code"],
            rate=rate,
        ),
    )


__all__ = [
    "change_account",
    "change_budget",
    "change_category",
    "create_account",
    "create_category",
    "create_opening_line",
    "create_opening_set",
    "create_revaluation",
    "create_revaluation_rate",
    "create_year",
    "create_year_close",
]
