"""A supplier's bill typed by hand and its payments, on the company of
`visit_bills`. Figures: a bill of 50,000 and 3,750 of VAT; 5% withheld where the
company answered yes (note starter-payables-alone, "BUILD", table A)."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_durable_timers.models import TaskRun
from dotmac_kernel.doctype_resource import write_secret
from dotmac_payables.bank_questions import HAND
from dotmac_payables.models import SupplierPayment
from dotmac_payables.records import SupplierPaymentSheet
from dotmac_tax import charged_standing
from dotmac_tax.models import TaxDeterminationSet
from sqlalchemy import select

from tests.database_cases.visit_bills import BILLER, BOOKER, Contractor
from tests.scenarios.books import open_account
from tests.scenarios.held_vat import back
from tests.scenarios.journey import act, kind, make
from tests.scenarios.roles import (
    APPROVE_PAYMENT,
    PAY_SUPPLIER,
    PREPARE_PAYMENT,
    SETUP,
    TAX_OFFICER,
    TREASURY,
    of,
)
from tests.scenarios.supplying import approve_payment, by_hand

NET, VAT = Decimal("50000.00"), Decimal("3750.00")
UNDOER = frozenset(
    {"payables.supplier_payment.read", "payables.supplier_payment.reverse"}
)
CANCELLER = frozenset(
    {"payables.supplier_payment.read", "payables.supplier_payment.cancel"}
)


def today() -> str:
    return datetime.now(UTC).date().isoformat()


def typed_bill(
    made: Contractor,
    name: str = "bill",
    *,
    net: Decimal = NET,
    line: Mapping[str, str] | None = None,
    book: bool = True,
) -> UUID:
    """A bill of one line, with the supplier's usual tax and accounts."""
    key = f"{made.key}:{name}"
    with made.cast.staff("biller", BILLER) as ctx:
        make(
            ctx,
            made.held,
            key,
            name,
            "supplier_bill",
            given={
                "supplier": str(made.person),
                "currency_code": "NGN",
                # said, for the kit's own day is before the tax rules begin
                "billed_on": today(),
                "received_on": today(),
                "due_on": "",
                "liability_account": "",
            },
            lines={
                "supplier_bill_line": [
                    {
                        "billed": "1",
                        "unit_price": str(net),
                        "tax": "",
                        "tax_code": "",
                        "tax_account": "",
                        "tax_not_deductible": "",
                        "expense_account": "",
                        **(line or {}),
                    }
                ]
            },
        )
    if book:
        with made.cast.staff("booker", BOOKER) as ctx:
            act(ctx, made.held, f"{key}:book", name, "supplier_bill", "book")
    return UUID(made.held.ids[name])


def prepared(
    made: Contractor, bill: UUID, amount: str, name: str, **given: str
) -> None:
    """A draft payment of ``amount`` of one bill, with a reference of its own."""
    with made.cast.staff("preparer", of(PREPARE_PAYMENT)) as ctx:
        make(
            ctx,
            made.held,
            f"{made.key}:{name}",
            name,
            "supplier_payment",
            given={
                "supplier": str(made.person),
                "currency_code": "NGN",
                "value_date": today(),
                "paid_from_account": made.account("bank"),
                "reference": f"REF-{name}",
                **given,
            },
            lines={"supplier_payment_line": [{"bill": str(bill), "pay": amount}]},
        )


def approved(made: Contractor, name: str, how: str = HAND) -> None:
    with made.cast.staff("payment approver", of(APPROVE_PAYMENT)) as ctx:
        approve_payment(ctx, made.held, f"{made.key}:{name}:approve", name, how)


def paid(made: Contractor, name: str, **values: str) -> None:
    with made.cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        act(
            ctx,
            made.held,
            f"{made.key}:{name}:pay",
            name,
            "supplier_payment",
            "pay",
            values=by_hand(ctx, made.held, name, **values),
        )


def cancelled(made: Contractor, name: str) -> None:
    with made.cast.staff("canceller", CANCELLER) as ctx:
        act(
            ctx,
            made.held,
            f"{made.key}:{name}:cancel",
            name,
            "supplier_payment",
            "cancel",
            values={"why": "Made-up: prepared wrongly"},
        )


def taken_back(
    made: Contractor, name: str, day: date | None = None, *, left: str = ""
) -> None:
    """``left``: "yes" or "no", did the money leave the bank; asked, and needed,
    where it was paid from a bank account of ours."""
    values = back("Made-up: sent back", day)
    if left:
        values["money_left"] = left
    with made.cast.staff("undoer", UNDOER) as ctx:
        act(
            ctx,
            made.held,
            f"{made.key}:{name}:reverse",
            name,
            "supplier_payment",
            "reverse",
            values=values,
        )


def payment_of(made: Contractor, name: str) -> UUID:
    with made.cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        sheet = ctx.db.get(SupplierPaymentSheet, UUID(made.held.ids[name]))
        assert sheet is not None and sheet.payment
        return UUID(sheet.payment)


def kept_on(made: Contractor, name: str) -> SupplierPayment:
    """The payment as it is saved."""
    payment = payment_of(made, name)
    with made.cast.staff("payer", of(PAY_SUPPLIER)) as ctx:
        found = ctx.db.get(SupplierPayment, payment)
        assert found is not None
        ctx.db.expunge(found)
        return found


def books(made: Contractor) -> tuple[Decimal, Decimal, Decimal]:
    """What stands for suppliers, at the bank and as tax withheld."""
    return made.stands("owed"), made.stands("bank"), made.stands("wht")


def our_bank(made: Contractor, name: str, **given: str) -> str:
    """A bank account of ours on a ledger account of its own, whose id it gives:
    what a payment is paid from. ``given``: what the account says instead."""
    with made.cast.staff("setup", SETUP) as ctx:
        ledger = open_account(ctx, made.held, f"ledger:{name}", "asset")
    with made.cast.staff("treasury", TREASURY) as ctx:
        make(
            ctx,
            made.held,
            f"{made.key}:{name}",
            name,
            "bank_account",
            given={"currency_code": "NGN", "cash_account_ref": ledger, **given},
        )
    return ledger


def supplier_account(made: Contractor) -> None:
    """The supplier's own bank account, with its number."""
    item, name = kind("supplier_bank_account"), "paid to"
    keeper = frozenset(
        f"payables.{record}.{right}"
        for record in ("supplier", "supplier_bank_account")
        for right in ("read", "change")
    )
    with made.cast.staff("keeper", keeper | SETUP) as ctx:
        make(
            ctx,
            made.held,
            f"{made.key}:{name}",
            name,
            "supplier_bank_account",
            given={
                "supplier": str(made.person),
                "account_name": "Made-up",
                "bank_code": "044",
            },
        )
    with made.cast.staff("keeper", keeper) as ctx:
        record = made.held.ids[name]
        write_secret(
            ctx,
            item,
            record,
            "number_secret_sealed",
            "0000000001",
            item.kind.declared.spec.version.read(ctx, record),
        )


def told(made: Contractor, task: str) -> list[dict[str, object]]:
    """What Banking was asked to note, as it stands in the queue."""
    with made.cast.staff("reader", frozenset()) as ctx:
        return list(
            ctx.db.scalars(
                select(TaskRun.args).where(
                    TaskRun.tenant_id == ctx.tenant_id,
                    TaskRun.module_code == "banking",
                    TaskRun.task_code == task,
                )
            )
        )


def by_day(made: Contractor, name: str) -> dict[date, tuple[Decimal, Decimal]]:
    """(base, tax) of the payment ``name`` in the REAL register, for each day a
    return would take it on."""
    number = kept_on(made, name).number
    out: dict[date, tuple[Decimal, Decimal]] = {}
    with made.cast.staff("officer", TAX_OFFICER) as ctx:
        for row in ctx.db.scalars(
            select(TaxDeterminationSet).where(
                TaxDeterminationSet.tenant_id == ctx.tenant_id,
                TaxDeterminationSet.source_ref == f"payables.supplier_payment:{number}",
            )
        ):
            sign = -1 if row.takes_back_id else 1
            base, tax = out.get(row.occurred_on, (Decimal(0), Decimal(0)))
            out[row.occurred_on] = (
                base + sign * row.net_amount,
                tax + sign * row.tax_amount,
            )
    return out


def in_register(made: Contractor, source: str) -> tuple[Decimal, Decimal] | None:
    """(what the tax is charged on, what may be deducted) of one line or payment
    that still counts in the REAL register; None where it was never there. Tax
    withheld is never deducted: there the first figure says it."""
    with made.cast.staff("officer", TAX_OFFICER) as ctx:
        found = charged_standing(
            ctx.db, tenant_id=ctx.tenant_id, source_ref=f"payables.{source}"
        )
        return None if found is None else (found.base.amount, found.tax.amount)
