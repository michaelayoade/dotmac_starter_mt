"""Bank statements from a file, by the framework's import.

An application that composes imports uses ``module_with_imports`` in place of
``module``. One file is one statement: its account, period and balances are
said once at the import, the rows are its lines. Two shapes of file fit: money
in and money out in two columns, or one signed amount; how a bank's file is
laid out is a layout saved on the page, never code. The balances must fit, and
the same statement twice adds nothing.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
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
from dotmac_kernel.exceptions import BadRequestError
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party
from dotmac_kernel.money import Money, currency, exact_amount
from dotmac_kernel.web_surfaces import STAFF
from sqlalchemy import select

from dotmac_banking.contracts import (
    BankStatementInput,
    StatementLineDirection,
    StatementLineInput,
)
from dotmac_banking.manifest import module
from dotmac_banking.models import BankAccount, BankStatement, BankStatementLine

_CODE: Final = "banking.statement"


def _given(row: Any, name: str) -> str:
    return str(row.get(name, "") or "").strip()


def _signed(row: Any) -> Decimal | None:
    """In above nought, out below; None when the row does not say one thing."""
    said = {
        name: Decimal(_given(row, name))
        for name in ("money_in", "money_out", "amount", "charged")
        if _given(row, name) and Decimal(_given(row, name)) != 0
    }
    if len(said) != 1:
        return None
    ((name, value),) = said.items()
    if name == "amount":
        return value
    if name == "charged":
        # a card's file: what was spent shows as plus, what came back as minus
        return -value
    return abs(value) if name == "money_in" else -abs(value)


def _accounts(db: Any, tenant_id: UUID) -> list[tuple[str, str]]:
    return [
        (str(row.id), row.account_name)
        for row in db.scalars(
            select(BankAccount)
            .where(BankAccount.tenant_id == tenant_id, BankAccount.status == "active")
            .order_by(BankAccount.account_name)
        )
    ]


def _ours(context: KindContext) -> int:
    """Balances are typed as the statement shows them; the sign is ours. What a
    card statement shows as owed is below nought in our books."""
    chosen = context.choices.get("account")
    if not chosen:
        return 1
    account = context.db.get(BankAccount, UUID(chosen))
    return -1 if getattr(account, "holds", "") == "owed_on_a_card" else 1


def _totals(rows: Sequence[Any]) -> tuple[Decimal, Decimal]:
    amounts = [value for value in map(_signed, rows) if value is not None]
    return (
        sum((v for v in amounts if v > 0), Decimal(0)),
        sum((-v for v in amounts if v < 0), Decimal(0)),
    )


def _period(context: KindContext, record: ImportRecord) -> tuple[date, date]:
    """What was said for the file, else the first and last day of its lines."""
    days = [date.fromisoformat(_given(row, "date")) for row in record.rows]
    start = context.choices.get("period_from")
    end = context.choices.get("period_to")
    return (
        date.fromisoformat(start) if start else min(days),
        date.fromisoformat(end) if end else max(days),
    )


def _ref(context: KindContext, record: ImportRecord) -> str:
    """The bank's number for the statement, else its period."""
    said = str(context.choices.get("number") or "").strip()
    start, end = _period(context, record)
    return said or f"{start.isoformat()} to {end.isoformat()}"


def _held(context: KindContext, record: ImportRecord) -> Any:
    return context.db.scalar(
        select(BankStatement).where(
            BankStatement.tenant_id == context.tenant_id,
            BankStatement.account_id == UUID(context.choices["account"]),
            BankStatement.statement_ref == _ref(context, record),
            BankStatement.status != "cancelled",
        )
    )


def _under_another_number(context: KindContext, record: ImportRecord) -> bool:
    """The same statement is in already, and only its number is another: the same
    balances, and the same days, ways and amounts."""
    account_id = UUID(context.choices["account"])
    sign = _ours(context)
    here: Counter[tuple[date, Decimal]] = Counter()
    for row in record.rows:
        value = _signed(row)
        assert value is not None  # the check refused the others
        here[date.fromisoformat(_given(row, "date")), value] += 1
    alike = context.db.scalars(
        select(BankStatement.id).where(
            BankStatement.tenant_id == context.tenant_id,
            BankStatement.account_id == account_id,
            BankStatement.statement_ref != _ref(context, record),
            BankStatement.total_lines == len(record.rows),
            BankStatement.opening_balance
            == sign * Decimal(context.choices["opening_balance"]),
            BankStatement.closing_balance
            == sign * Decimal(context.choices["closing_balance"]),
        )
    ).all()
    for statement_id in alike:
        held = context.db.scalars(
            select(BankStatementLine).where(
                BankStatementLine.tenant_id == context.tenant_id,
                BankStatementLine.statement_id == statement_id,
            )
        )
        if here == Counter(
            (x.transaction_date, x.amount if x.direction == "credit" else -x.amount)
            for x in held
        ):
            return True
    return False


_HERE_ALREADY: Final = ImportIssue(
    "in_already", "This statement is in already, under another number or period"
)


def _inexact(
    context: KindContext, record: ImportRecord, code: str
) -> list[ImportIssue]:
    """Every amount with more decimals than the account's currency has: none is
    rounded (D-2482)."""
    unit = currency(code)
    issues = []
    for row, number in zip(record.rows, record.row_numbers, strict=True):
        try:
            exact_amount(_signed(row) or Decimal(0), unit)
        except BadRequestError as no:
            issues.append(ImportIssue("amount", str(no), row=number))
    for name, label in (
        ("opening_balance", "Opening balance"),
        ("closing_balance", "Closing balance"),
    ):
        try:
            exact_amount(context.choices[name], unit)
        except BadRequestError as no:
            issues.append(ImportIssue("balances", f"{label}: {no}"))
    return issues


def _check(context: KindContext, record: ImportRecord) -> list[ImportIssue]:
    issues = [
        ImportIssue(
            "one_amount",
            "Say money in, money out or a signed amount, one of them",
            row=number,
        )
        for row, number in zip(record.rows, record.row_numbers, strict=True)
        if _signed(row) is None
    ]
    start, end = _period(context, record)
    issues += [
        ImportIssue("outside_period", "Outside the statement's period", row=number)
        for row, number in zip(record.rows, record.row_numbers, strict=True)
        if not start <= date.fromisoformat(_given(row, "date")) <= end
    ]
    if issues:
        return issues
    account = context.db.get(BankAccount, UUID(context.choices["account"]))
    if account is None or account.tenant_id != context.tenant_id:
        return [ImportIssue("not_available", "Not available")]
    if issues := _inexact(context, record, account.currency_code):
        return issues
    credits, debits = _totals(record.rows)
    sign = _ours(context)
    opening = sign * Decimal(context.choices["opening_balance"])
    closing = sign * Decimal(context.choices["closing_balance"])
    difference = opening + credits - debits - closing
    if difference:
        return [
            ImportIssue(
                "balances",
                "Opening balance and lines differ from the closing balance "
                f"by {difference}",
            )
        ]
    held = _held(context, record)
    if held is not None and (held.total_credits, held.total_debits) != (
        credits,
        debits,
    ):
        return [
            ImportIssue("number_used", "This statement number has other lines already")
        ]
    if held is None and _under_another_number(context, record):
        return [_HERE_ALREADY]
    return []


def _exists(context: KindContext, record: ImportRecord) -> bool:
    return _held(context, record) is not None


def _write(context: KindContext, record: ImportRecord) -> dict[str, object]:
    from dotmac_banking.commands import import_bank_statement

    db = context.db
    party = db.get(Party, context.actor_id)
    # held first, as the command holds it: another file of this account waits
    account = db.get(
        BankAccount,
        UUID(context.choices["account"]),
        with_for_update={"key_share": True},
    )
    if party is None or account is None or account.tenant_id != context.tenant_id:
        raise RowRejected("not_available", "Not available")
    if issues := _inexact(context, record, account.currency_code):
        raise RowRejected(issues[0].code, issues[0].message, row=issues[0].row)
    if _under_another_number(context, record):
        raise RowRejected(_HERE_ALREADY.code, _HERE_ALREADY.message)
    ref = _ref(context, record)
    start, end = _period(context, record)
    days = [date.fromisoformat(_given(row, "date")) for row in record.rows]
    held_in = currency(account.currency_code)
    lines = []
    for number, (row, day) in enumerate(zip(record.rows, days, strict=True), 1):
        value = _signed(row)
        assert value is not None  # the check refused the others
        description = (
            _given(row, "description")
            or _given(row, "reference")
            or _given(row, "other_party")
            or f"Line {number}"
        )
        lines.append(
            StatementLineInput(
                line_number=number,
                transaction_date=day,
                direction=StatementLineDirection("credit" if value > 0 else "debit"),
                amount=Money(abs(value), held_in),
                external_ref=_given(row, "bank_id") or f"{ref}:{number}",
                description=description[:500],
                value_date=date.fromisoformat(_given(row, "value_date"))
                if _given(row, "value_date")
                else None,
                reference=_given(row, "reference") or None,
                counterparty=_given(row, "other_party") or None,
            )
        )
    ctx = ListContext(
        db,
        context.tenant_id,
        party,
        str(party.id),
        datetime.now(UTC),
        audience=STAFF,
    )
    import_bank_statement(
        ctx,
        BankStatementInput(
            account_id=account.id,
            statement_ref=ref,
            period_start=start,
            period_end=end,
            opening_balance=Money(
                _ours(context) * Decimal(context.choices["opening_balance"]), held_in
            ),
            closing_balance=Money(
                _ours(context) * Decimal(context.choices["closing_balance"]), held_in
            ),
            # one source, one statement: the account's own number for it
            source_ref=f"imports:{account.id}:{ref}",
            source_version="1",
            evidence_ref=f"import:{context.run_id}",
            lines=tuple(lines),
        ),
        key=Key("form", f"import:{context.run_id}:{ref}"),
    )
    return {"statement": ref}


def _field(name: str, label: str, *aliases: str, **more: Any) -> FieldSpec:
    return FieldSpec(name, label=label, aliases=frozenset(aliases), **more)


def _amount(name: str, label: str, *aliases: str) -> FieldSpec:
    return _field(name, label, *aliases, value_type="decimal", decimals=3)


STATEMENT_KIND: Final = ImportKind(
    daily=True,
    code=_CODE,
    name="Bank statement",
    permission="banking.statement.import",
    money=True,
    one_record=True,
    fields=FieldSet(
        (
            _field(
                "date", "Date", "transaction date", value_type="date", required=True
            ),
            _field("value_date", "Value date", value_type="date"),
            _field("description", "Description", "narration", "details"),
            _field("reference", "Reference", keeps_text=True),
            _field("other_party", "Other party", "payee", "payer"),
            _field("bank_id", "Id at the bank", "transaction id", keeps_text=True),
            _amount("money_in", "Money in", "credit", "deposit"),
            _amount("money_out", "Money out", "debit", "withdrawal"),
            _amount("amount", "Amount"),
            _amount("charged", "Charged (spending as plus)", "debit amount"),
        )
    ),
    choices=(
        FileChoice(
            "account",
            "Bank account",
            "reference",
            options=_accounts,
            destination=True,
        ),
        FileChoice("period_from", "Period from", "date", required=False),
        FileChoice("period_to", "Period to", "date", required=False),
        FileChoice("number", "Statement number", required=False),
        FileChoice("opening_balance", "Opening balance", "decimal"),
        FileChoice("closing_balance", "Closing balance", "decimal"),
    ),
    check=_check,
    write=_write,
    # one statement to a file: nothing in it can be there twice
    identity=lambda record: f"statement:{_given(record.first, 'date')}",
    exists=_exists,
)

#: Made-up headings that show the two shapes; a bank's own are saved on a page.
_EXAMPLES: Final = (
    LayoutExample(
        "banking.two_columns",
        _CODE,
        "Money in and money out",
        (
            ("date", "Date"),
            ("description", "Description"),
            ("money_in", "Money in"),
            ("money_out", "Money out"),
        ),
    ),
    LayoutExample(
        "banking.one_amount",
        _CODE,
        "One signed amount",
        (("date", "Date"), ("description", "Description"), ("amount", "Amount")),
    ),
    LayoutExample(
        "banking.card_charged",
        _CODE,
        "Card file, spending as plus",
        (("date", "Date"), ("description", "Description"), ("charged", "Charged")),
    ),
)

module_with_imports = replace(
    module,
    dependencies=(*module.dependencies, "imports"),
    contributions=(
        *module.contributions,
        Contribution(KINDS_POINT, STATEMENT_KIND),
        *(Contribution(LAYOUTS_POINT, example) for example in _EXAMPLES),
    ),
)


__all__ = ["STATEMENT_KIND", "module_with_imports"]
