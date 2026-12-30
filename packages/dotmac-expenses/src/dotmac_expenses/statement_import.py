"""A card's statement from a file, by the framework's import: the layout of a
bank's or issuer's file is saved on the page. One file is one statement of one
card, taken in whole or not at all; the same statement again is refused.

An application that composes imports wraps its manifest in
``with_card_statement_import``."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Final
from uuid import UUID

from dotmac_imports import (
    KINDS_POINT,
    LAYOUTS_POINT,
    FieldSet,
    FieldSpec,
    FileChoice,
    ImportIssue,
    ImportKind,
    ImportRecord,
    KindContext,
    LayoutExample,
    RowRejected,
)
from dotmac_kernel.commands import Key
from dotmac_kernel.contributions import Contribution
from dotmac_kernel.display import company_currency
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.money import currency, exact_amount
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select

from dotmac_expenses import cards
from dotmac_expenses.contracts import ExpensesError
from dotmac_expenses.models import CardLine, CompanyCard

_CODE: Final = "expenses.card_statement"
_AMOUNTS: Final = ("money_in", "money_out", "amount", "charged")


def _given(row: Any, name: str) -> str:
    return str(row.get(name, "") or "").strip()


def _moved(row: Any) -> tuple[Decimal, str] | None:
    """(amount above nought, out or in); None when the row does not say one."""
    said = {
        name: Decimal(_given(row, name))
        for name in _AMOUNTS
        if _given(row, name) and Decimal(_given(row, name)) != 0
    }
    if len(said) != 1:
        return None
    ((name, value),) = said.items()
    if name == "money_in":
        return abs(value), "in"
    if name == "money_out":
        return abs(value), "out"
    # charged: spending as plus; a signed amount: money out as minus
    out = value > 0 if name == "charged" else value < 0
    return abs(value), "out" if out else "in"


def _cards(db: Any, tenant_id: UUID) -> list[tuple[str, str]]:
    return [
        (str(row.id), f"{row.name} ({row.last_four})")
        for row in db.scalars(
            select(CompanyCard)
            .where(
                CompanyCard.tenant_id == tenant_id,
                CompanyCard.bank_account_id.is_(None),
            )
            .order_by(CompanyCard.name)
        )
    ]


def _said(context: KindContext, record: ImportRecord) -> list[cards.Said]:
    rows = []
    for row in record.rows:
        moved = _moved(row)
        assert moved is not None
        rows.append(
            (
                date.fromisoformat(_given(row, "date")),
                moved[0],
                moved[1],
                _given(row, "reference"),
                _given(row, "other_party"),
                _given(row, "description"),
                Decimal(_given(row, "home_amount"))
                if _given(row, "home_amount")
                else None,
            )
        )
    return cards.said_lines(UUID(context.choices["card"]), rows)


def _inexact(
    context: KindContext, record: ImportRecord, card: CompanyCard
) -> list[ImportIssue]:
    """Every amount with more decimals than its currency has, the card's or, for
    what the bank charged, ours: none is rounded (D-2483)."""
    unit = currency(card.currency_code)
    home = currency(company_currency(context.db, context.tenant_id))
    issues = []
    for row, number in zip(record.rows, record.row_numbers, strict=True):
        moved = _moved(row)
        try:
            exact_amount(moved[0] if moved else 0, unit)
            if home != unit:  # else the column isn't read
                exact_amount(_given(row, "home_amount") or 0, home)
        except BadRequestError as no:
            issues.append(ImportIssue("amount", str(no), row=number))
    return issues


def _check(context: KindContext, record: ImportRecord) -> list[ImportIssue]:
    issues = [
        ImportIssue(
            "one_amount",
            "Say money in, money out, charged or a signed amount, one of them",
            row=number,
        )
        for row, number in zip(record.rows, record.row_numbers, strict=True)
        if _moved(row) is None
    ]
    if issues:
        return issues
    card = context.db.get(CompanyCard, UUID(context.choices["card"]))
    if card is None or card.tenant_id != context.tenant_id:
        return [ImportIssue("not_available", "Not available")]
    if card.bank_account_id is not None:
        return [
            ImportIssue("from_bank", "This card's lines come from its bank account")
        ]
    if issues := _inexact(context, record, card):
        return issues
    try:
        said = _said(context, record)
    except ExpensesError as no:
        return [ImportIssue("refused", str(no))]
    held = set(
        context.db.scalars(
            select(CardLine.source).where(
                CardLine.tenant_id == context.tenant_id,
                CardLine.source.in_([x.source for x in said]),
            )
        )
    )
    return [
        ImportIssue("already_taken_in", "Already taken in", row=number)
        for line, number in zip(said, record.row_numbers, strict=True)
        if line.source in held
    ]


def _write(context: KindContext, record: ImportRecord) -> dict[str, object]:
    party = context.db.get(Party, context.actor_id)
    if party is None:
        raise RowRejected("not_available", "Not available")
    ctx = ListContext(
        context.db,
        context.tenant_id,
        party,
        str(party.id),
        datetime.now(UTC),
        audience=STAFF,
    )
    card = context.db.get(CompanyCard, UUID(context.choices["card"]))
    if card is None or card.tenant_id != context.tenant_id:
        raise RowRejected("not_available", "Not available")
    if issues := _inexact(context, record, card):
        raise RowRejected(issues[0].code, issues[0].message, row=issues[0].row)
    try:
        made = cards.add_lines(
            ctx,
            card.id,
            _said(context, record),
            key=Key("form", f"import:{context.run_id}:{card.id}"),
        )
    except ExpensesError as no:
        raise RowRejected("refused", str(no)) from no
    return {"lines": len(made)}


def _field(name: str, label: str, *aliases: str, **more: Any) -> FieldSpec:
    return FieldSpec(name, label=label, aliases=frozenset(aliases), **more)


def _amount(name: str, label: str, *aliases: str) -> FieldSpec:
    return _field(name, label, *aliases, value_type="decimal", decimals=3)


STATEMENT_KIND: Final = ImportKind(
    daily=True,
    code=_CODE,
    name="Company card statement",
    permission=cards.STATEMENT_RIGHT,
    money=True,
    one_record=True,
    fields=FieldSet(
        (
            _field(
                "date", "Date", "transaction date", value_type="date", required=True
            ),
            _field("description", "Description", "narration", "details"),
            _field("reference", "Reference", keeps_text=True),
            _field("other_party", "Merchant", "payee"),
            _amount("money_in", "Money back", "credit"),
            _amount("money_out", "Money out", "debit"),
            _amount("amount", "Amount (money out as minus)"),
            _amount("charged", "Charged (spending as plus)", "debit amount"),
            _amount("home_amount", "Charged in our currency", "billed amount"),
        )
    ),
    choices=(
        FileChoice("card", "Card", "reference", options=_cards, destination=True),
    ),
    check=_check,
    write=_write,
    identity=lambda record: f"statement:{_given(record.first, 'date')}",
    # never "already there, nothing to do": the check refuses it and says which
    exists=lambda context, record: False,
)

_EXAMPLES: Final = (
    LayoutExample(
        "expenses.card_charged",
        _CODE,
        "Card file, spending as plus",
        (
            ("date", "Date"),
            ("description", "Description"),
            ("charged", "Charged"),
        ),
    ),
    LayoutExample(
        "expenses.card_two_columns",
        _CODE,
        "Money out and money back",
        (
            ("date", "Date"),
            ("description", "Description"),
            ("money_out", "Money out"),
            ("money_in", "Money back"),
        ),
    ),
)


def with_card_statement_import(manifest: ModuleManifest) -> ModuleManifest:
    return replace(
        manifest,
        dependencies=(*manifest.dependencies, "imports"),
        contributions=(
            *manifest.contributions,
            Contribution(KINDS_POINT, STATEMENT_KIND),
            *(Contribution(LAYOUTS_POINT, example) for example in _EXAMPLES),
        ),
    )


__all__ = ["STATEMENT_KIND", "with_card_statement_import"]
