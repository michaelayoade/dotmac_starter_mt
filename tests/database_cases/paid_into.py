"""The company the "Paid into" cases stand on: books, two banks on their own
ledger accounts, a customer account. All by commands and pages' actions."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from dotmac_accounting.contracts import AccountKind, CreateAccount, SavePostingRules
from dotmac_accounting.models import JournalEntry, JournalLine
from dotmac_accounting.posting_catalogue import RoleCatalogue, RoleCatalogueRegistry
from dotmac_accounting.posting_config import save_posting_rules
from dotmac_accounting.posting_settings import rules_spec
from dotmac_accounting.service import create_account
from dotmac_banking import commands
from dotmac_banking.contracts import (
    BankStatementInput,
    StatementLineDirection,
    StatementLineInput,
)
from dotmac_banking.models import BankAccount, BankStatement, BankStatementLine
from dotmac_billing.models import (
    BillingAccount,
    ConfirmedSettlement,
    PaymentBankNaming,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.commands import Key
from dotmac_kernel.doctype_resource import save
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import SettingScope, resolve
from dotmac_money_flows.bank_money import BankReceipt
from dotmac_posting_contracts.billing import catalogue_data
from sqlalchemy import func, select

from tests.scenarios.books import _CLASSES, _NoTaxKeys, open_account, open_books
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import (
    OPEN_ACCOUNT,
    OPEN_CUSTOMER,
    RECEIVE,
    RECONCILER,
    SETUP,
    TERMS,
    TREASURY,
)
from tests.scenarios.selling import _account, _customer, _terms, money

FINANCE = frozenset({*RECEIVE, "billing.account.read", "billing.invoice.read"})
#: May also change or take back a booked bank: press it as `every_right`.
CORRECTOR = FINANCE | {"billing.payment.bounce"}
MATCHER = RECONCILER | {
    "money_flows.bank_receipt.read",
    "money_flows.bank_receipt.change",
    "money_flows.bank_receipt.match",
    "money_flows.bank_receipt.undo",
    "billing.payment.receive",
    "billing.account.read",
    "customers.read",
}
BOOKER = RECONCILER | {"banking.booking_rule.change"}


@dataclass
class Company:
    cast: Cast
    held: Held
    key: str

    def id(self, name: str) -> str:
        return self.held.ids[name]

    @property
    def account(self) -> UUID:
        return UUID(self.held.ids["account_of_customer"])

    @property
    def source(self) -> str:
        """Where money typed by hand stands while no bank is named."""
        return self.held.ids["account:cash"]

    def stands(self, *names: str) -> dict[str, Decimal]:
        """What stands on each ledger account; a bank by its name."""
        with self.cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
            return {
                name: balance(ctx, self.source if name == "source" else self.id(name))
                for name in names
            }

    def code(self, bank: str) -> str:
        with self.cast.staff("treasury", TREASURY) as ctx:
            found = ctx.db.get(BankAccount, UUID(self.id(bank)))
            return str(found.account_code)


def ledger_account(company: Company, ctx: ListContext, name: str) -> str:
    """A cash account of the ledger by its service: it has no create action."""
    held = company.held
    held.ids[name] = str(
        create_account(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateAccount(
                code=f"8{len(held.ids):03d}",
                name=name,
                category_id=UUID(held.ids["category:asset"]),
                kind=AccountKind.POSTING,
                normal_balance=_CLASSES["asset"][1],
                is_cash=True,
            ),
        ).id
    )
    return held.ids[name]


def add_bank(company: Company, name: str) -> None:
    """A bank account of the company on a ledger account of its own,
    ``ledger:<name>`` also held as ``<name>`` for balances."""
    with company.cast.staff("setup", SETUP) as ctx:
        cash = ledger_account(company, ctx, f"ledger:{name}")
    with company.cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            company.held,
            f"{company.key}:{name}",
            name,
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": cash},
        )


def company_with_banks(cast: Cast, *banks: str) -> Company:
    held = Held()
    company = Company(cast, held, f"case:{held.run}")
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{company.key}:books")
    for step, rights in (
        (_terms, TERMS),
        (_customer, OPEN_CUSTOMER),
        (_account, OPEN_ACCOUNT),
    ):
        with cast.staff("setup", frozenset(rights)) as ctx:
            step(ctx, held, f"{company.key}:{step.__name__}")
    for name in banks:
        add_bank(company, name)
    return company


def pay(
    company: Company,
    ctx: ListContext,
    amount: str,
    reference: str,
    *,
    into: str = "",
    on: str = "",
    **more: str,
) -> None:
    """ "Record a payment" on the account's page. ``into`` is the bank's code;
    without one the person says "not known" (D-1082)."""
    values = {
        "amount": amount,
        "paid_on": on or datetime.now(UTC).date().isoformat(),
        "reference": reference,
        "paid_into": into or "not known",
        **more,
    }
    carry_out(
        ctx,
        BillingAccount,
        "record_payment",
        company.account,
        key=f"{company.key}:paid:{reference}",
        values=values,
    )


def payment(company: Company, reference: str) -> UUID:
    with company.cast.staff("finance", FINANCE) as ctx:
        return ctx.db.scalars(
            select(ConfirmedSettlement.id).where(
                ConfirmedSettlement.tenant_id == ctx.tenant_id,
                ConfirmedSettlement.source_settlement_key == reference,
            )
        ).one()


def say_bank(
    company: Company, ctx: ListContext, payment_id: UUID, code: str, key: str
) -> None:
    """ "Say which bank" on the payment."""
    carry_out(
        ctx,
        ConfirmedSettlement,
        "name_bank",
        payment_id,
        key=f"{company.key}:{key}",
        values={"paid_into": code, "why": "Made-up reason"},
    )


def namings(company: Company) -> list[tuple[str, str, int]]:
    """(from, to, number of lines) of every naming of the company, in order."""
    with company.cast.staff("finance", FINANCE) as ctx:
        row = PaymentBankNaming
        return [
            (made.from_ref, made.to_ref, len(made.lines))
            for made in ctx.db.scalars(
                select(row)
                .where(row.tenant_id == ctx.tenant_id)
                .order_by(row.settlement_id, row.number)
            )
        ]


def statement_line(company: Company, bank: str, amount: str) -> UUID:
    """One credit of ``amount`` on a statement of that bank, imported."""
    today = datetime.now(UTC).date()
    ref = f"{bank}-{company.held.run[:8]}-{amount}"
    with company.cast.staff("reconciler", RECONCILER) as ctx:
        commands.import_bank_statement(
            ctx,
            BankStatementInput(
                account_id=UUID(company.id(bank)),
                statement_ref=ref,
                period_start=today,
                period_end=today,
                opening_balance=money("0.00"),
                closing_balance=money(amount),
                source_ref=f"case:{ref}",
                source_version="1",
                evidence_ref="case",
                lines=(
                    StatementLineInput(
                        1,
                        today,
                        StatementLineDirection.CREDIT,
                        money(amount),
                        ref,
                        f"Transfer {ref}",
                    ),
                ),
            ),
            key=Key("message", f"{company.key}:{ref}"),
        )
    with company.cast.staff("reconciler", RECONCILER) as ctx:
        return ctx.db.scalars(
            select(BankStatementLine.id)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(
                BankStatement.tenant_id == ctx.tenant_id,
                BankStatement.statement_ref == ref,
            )
        ).one()


def receipt(company: Company, line: UUID, *payments: tuple[UUID | None, str]) -> UUID:
    """A draft "Bank line given to a customer" with these parts (payment already
    recorded or none, amount), each made by the part's own New."""
    with company.cast.staff("matcher", MATCHER) as ctx:
        # a key of its own at each call: the same one would give back the
        # receipt made before, undone or not
        key = f"{company.key}:receipt:{uuid4()}"
        made = save(
            ctx,
            kind("bank_receipt"),
            None,
            {
                "statement_line_id": str(line),
                "billing_account_id": str(company.account),
            },
            {},
            None,
            key=key,
        )
        for number, (found, amount) in enumerate(payments):
            save(
                ctx,
                kind("bank_receipt_part"),
                None,
                {
                    "receipt_id": made,
                    "settlement_id": str(found or ""),
                    "amount": amount,
                },
                {},
                None,
                key=f"{key}:part:{number}",
            )
        return UUID(made)


def match(company: Company, ctx: ListContext, receipt_id: UUID) -> None:
    carry_out(
        ctx, BankReceipt, "match", receipt_id, key=f"{company.key}:m:{receipt_id}"
    )


def undo(company: Company, ctx: ListContext, receipt_id: UUID) -> None:
    carry_out(
        ctx,
        BankReceipt,
        "undo",
        receipt_id,
        key=f"{company.key}:u:{receipt_id}",
        reason="Made-up reason",
    )


def book_line(
    company: Company, ctx: ListContext, line: UUID, other: str, why: str = ""
) -> None:
    """ "Book to an account" on the statement line."""
    carry_out(
        ctx,
        BankStatementLine,
        "book_to_account",
        line,
        key=f"{company.key}:book:{line}",
        values={"ledger_account": other, **({"else_why": why} if why else {})},
    )


def other_account(company: Company, name: str = "unplaced") -> str:
    """A ledger account that is no bank's."""
    with company.cast.staff("setup", SETUP) as ctx:
        return open_account(ctx, company.held, name, "asset")


def move_source(company: Company, to: str) -> None:
    """The company sends money typed by hand to another account from now on."""
    with company.cast.staff("setup", SETUP) as ctx:
        rules = deepcopy(
            dict(
                resolve(
                    ctx.db,
                    rules_spec("billing"),
                    scope=SettingScope.tenant(ctx.tenant_id),
                )
            )
        )
        rules["cash"]["source"]["by_hand"] = to
        catalogues = RoleCatalogueRegistry()
        catalogues.register(RoleCatalogue.from_data(catalogue_data()))
        save_posting_rules(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=SavePostingRules("billing", rules, "case", ctx.actor_id),
            catalogues=catalogues,
            tax_keys=_NoTaxKeys(),
            idempotency_key=f"{company.key}:source",
            idempotency_expires_at=None,
        )


def entry_days(company: Company, name: str) -> list:
    """The posting days of the entries with a line on that account."""
    with company.cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
        return list(
            ctx.db.scalars(
                select(JournalEntry.posting_date)
                .join(JournalLine, JournalLine.journal_id == JournalEntry.id)
                .where(
                    JournalEntry.tenant_id == ctx.tenant_id,
                    JournalLine.account_id == UUID(company.id(name)),
                )
                .order_by(JournalEntry.posting_date)
            )
        )


def journal_lines(company: Company) -> int:
    with company.cast.staff("accounts", frozenset({"accounting.account.read"})) as ctx:
        return ctx.db.scalar(
            select(func.count())
            .select_from(JournalLine)
            .where(JournalLine.tenant_id == ctx.tenant_id)
        )
