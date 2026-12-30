"""A supplier is paid: procurement, payables, banking, accounting.

The supplier is made on New supplier, the bill is typed and booked, the payment
prepared, approved and paid by hand. Rights are typed: the same road by hired
people is test_buying.
The bank-file road and the order and receipt behind the bill are not played
here.
"""

from __future__ import annotations

from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from dotmac_party.directory import NewCompany, make_company

from tests.scenarios import roles
from tests.scenarios.books import BOOKS, open_account
from tests.scenarios.journey import Held, Step, act, kind, make, play
from tests.scenarios.people import balance
from tests.scenarios.supplying import approve_payment, by_hand, withholds_nothing

_NEW_SUPPLIER = ("payables.supplier.read", "payables.supplier.change")


def _supplier(ctx: ListContext, held: Held) -> str:
    """The supplier, by the directory's own command."""
    if "supplier" not in held.ids:
        company = NewCompany(f"Made-up Supplies {held.run[:8]}", confirmed_new=True)
        held.ids["supplier"] = str(
            make_company(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                can=ctx.can,
                actor=UUID(ctx.actor_id),
                company=company,
            )
        )
    return held.ids["supplier"]


def _new_supplier(ctx: ListContext, held: Held, key: str) -> None:
    """New supplier, with a new company's name."""
    make(
        ctx,
        held,
        key,
        "supplier_terms",
        "supplier",
        given={"name": f"Made-up Supplies {held.run[:8]}", "payment_days": "30"},
    )
    terms = ctx.db.get(kind("supplier").model, UUID(held.ids["supplier_terms"]))
    held.ids["supplier"] = str(terms.supplier)


def _bill(ctx: ListContext, held: Held, key: str) -> None:
    given = {
        "supplier": _supplier(ctx, held),
        "liability_account": open_account(ctx, held, "owed", "owed"),
    }
    line = {
        "billed": "1",
        "unit_price": "100.00",
        "tax": "",
        "expense_account": open_account(ctx, held, "expense", "cost"),
    }
    make(
        ctx,
        held,
        key,
        "bill",
        "supplier_bill",
        given=given,
        lines={"supplier_bill_line": [line]},
    )


def _book(ctx: ListContext, held: Held, key: str) -> None:
    act(ctx, held, key, "bill", "supplier_bill", "book")


def _prepare(ctx: ListContext, held: Held, key: str) -> None:
    values, _ = held.sent["bill"]
    given = {
        "supplier": values["supplier"],
        "currency_code": values["currency_code"],
        "paid_from_account": open_account(ctx, held, "bank", "asset"),
    }
    line = {"bill": held.ids["bill"], "pay": "100.00"}
    make(
        ctx,
        held,
        key,
        "payment",
        "supplier_payment",
        given=given,
        lines={"supplier_payment_line": [line]},
    )


def _approve(ctx: ListContext, held: Held, key: str) -> None:
    withholds_nothing(ctx)
    approve_payment(ctx, held, key)


def _pay(ctx: ListContext, held: Held, key: str) -> None:
    said = by_hand(ctx, held)
    act(ctx, held, key, "payment", "supplier_payment", "pay", values=said)


def _accounts(ctx: ListContext, held: Held, key: str) -> None:
    for name, group in (("owed", "owed"), ("expense", "cost"), ("bank", "asset")):
        open_account(ctx, held, name, group)


def _settled(ctx: ListContext, held: Held, key: str) -> None:
    owed = open_account(ctx, held, "owed", "owed")
    bank = open_account(ctx, held, "bank", "asset")
    assert balance(ctx, owed) == 0, "the supplier is still owed"
    assert balance(ctx, bank) == Decimal("-100.00"), "not paid once"


@pytest.mark.journey("E18")
@pytest.mark.journey("E17")
def test_a_supplier_is_paid(world: World) -> None:
    bill = ("supplier_bill", "account")
    payment = ("supplier_payment", "account")
    play(
        world,
        [
            BOOKS,
            # who types a bill or prepares a payment makes no accounts
            Step("accounts", ("account",), _accounts, rights=roles.BOOKKEEPING),
            Step("supplier", ("supplier",), _new_supplier, rights=_NEW_SUPPLIER),
            Step("bill", bill, _bill, rights=roles.TYPE_BILL),
            Step("book", bill, _book, money=True, rights=roles.BOOK_BILL),
            Step("prepare", payment, _prepare, rights=roles.PREPARE_PAYMENT),
            Step("approve", payment, _approve, rights=roles.APPROVE_PAYMENT),
            Step("pay", payment, _pay, money=True, rights=roles.PAY_SUPPLIER),
            Step("settled", ("account",), _settled, rights=roles.BOOKKEEPING),
        ],
        answered={1, 2, 3, 6, 9},
    )
