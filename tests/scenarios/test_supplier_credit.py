"""After a supplier is paid: their credit note, the money paid back, and a bill
booked by mistake taken back. Ageing shows it while it stands.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_payables.supplier_reports import ageing

from tests.scenarios import dollars, roles
from tests.scenarios.books import open_account, open_books
from tests.scenarios.journey import Held, carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import SETUP, TREASURY
from tests.scenarios.supplying import (
    by_hand,
    how_paid,
    new_supplier,
    withholds_nothing,
)

CREDITS = frozenset(
    {
        "accounting.account.read",
        "payables.supplier_bill.read",
        "payables.supplier_credit.read",
        "payables.supplier_credit.change",
        "payables.supplier_credit_line.change",
        "payables.supplier_credit.book",
        "party.party.read",
        "payables.supplier.read",
    }
)
REFUNDS = frozenset(
    {
        "payables.supplier_credit.read",
        "payables.supplier_refund.read",
        "payables.supplier_payment.pay",
        "party.party.read",
        "banking.account.read",
        "payables.supplier.read",
    }
)
UNDOER = frozenset({"payables.supplier_bill.read", "payables.supplier_bill.reverse"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E18")
def test_a_credit_is_refunded_and_a_wrong_bill_taken_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        withholds_nothing(ctx)
    with cast.staff("setup", SETUP) as ctx:
        bank_account = open_account(ctx, held, "bank", "asset")
        owed = open_account(ctx, held, "owed", "owed")
        expense = open_account(ctx, held, "expense", "cost")
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up Supplies")
    with cast.staff("treasury", TREASURY) as ctx:
        given = {"currency_code": "NGN", "cash_account_ref": bank_account}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)

    def press(who, rights, name: str, code: str, action: str, reason="") -> None:  # type: ignore[no-untyped-def]
        with cast.staff(who, frozenset(rights)) as ctx:
            values = how_paid() if action == "approve" else None
            if action == "pay":
                values = by_hand(ctx, held, name)
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[name]),
                key=f"{key}:{name}:{action}",
                reason=reason,
                values=values,
            )

    def bill(name: str, price: str) -> None:
        with cast.staff("bill clerk", frozenset(roles.TYPE_BILL)) as ctx:
            line = {
                "description": name,
                "billed": "1",
                "unit_price": price,
                "tax": "",
                "expense_account": expense,
            }
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "supplier_bill",
                given={"supplier": supplier, "liability_account": owed},
                lines={"supplier_bill_line": [line]},
            )
        press("bill booker", roles.BOOK_BILL, name, "supplier_bill", "book")

    bill("first", "100.00")
    with cast.staff("pay preparer", frozenset(roles.PREPARE_PAYMENT)) as ctx:
        make(
            ctx,
            held,
            f"{key}:payment",
            "payment",
            "supplier_payment",
            given={
                "supplier": supplier,
                "currency_code": "NGN",
                "paid_from_account": bank_account,
            },
            lines={
                "supplier_payment_line": [{"bill": held.ids["first"], "pay": "100.00"}]
            },
        )
    for who, rights, action in (
        ("pay approver", roles.APPROVE_PAYMENT, "approve"),
        ("payer", roles.PAY_SUPPLIER, "pay"),
    ):
        press(who, rights, "payment", "supplier_payment", action)

    # the supplier gives thirty back on the bill already paid
    with cast.staff("credit clerk", CREDITS) as ctx:
        line = {
            "description": "Short delivery",
            "credited": "1",
            "bill_line": "",
            "unit_price": "30.00",
            "tax": "",
            "expense_account": expense,
        }
        make(
            ctx,
            held,
            f"{key}:credit",
            "credit",
            "supplier_credit",
            given={
                "supplier": supplier,
                "supplier_number": f"CN-{held.run[:6]}",
                "credited_on": today.isoformat(),
                "bill": held.ids["first"],
                "currency_code": "NGN",
                "liability_account": owed,
                "explanation": "Short delivery",
            },
            lines={"supplier_credit_line": [line]},
        )
    press("credit clerk", CREDITS, "credit", "supplier_credit", "book")
    with cast.staff("payer", REFUNDS) as ctx:
        make(
            ctx,
            held,
            f"{key}:refund",
            "refund",
            "supplier_refund",
            given={
                "supplier": supplier,
                "credit": held.ids["credit"],
                "advance": "",
                "refunded_on": today.isoformat(),
                "currency_code": "NGN",
                "refunded": "30.00",
                "received_into": held.ids["bank"],
            },
        )
    press("payer", REFUNDS, "refund", "supplier_refund", "record")
    with cast.staff("credit clerk", CREDITS) as ctx:
        assert balance(ctx, bank_account) == Decimal("-70.00")
        assert balance(ctx, expense) == Decimal("70.00")
        assert balance(ctx, owed) == 0

    # a bill booked by mistake stands in the ageing until it is taken back
    bill("second", "50.00")

    def aged() -> Decimal:
        with cast.staff("credit clerk", CREDITS) as ctx:
            found = ageing(ctx.db, ctx.tenant_id, today, supplier)
            return sum((row["net"] for row in found.values()), Decimal(0))

    assert aged() == Decimal("50.00")
    press("bill undoer", UNDOER, "second", "supplier_bill", "reverse", "Typed twice")
    assert aged() == 0
    with cast.staff("credit clerk", CREDITS) as ctx:
        assert balance(ctx, owed) == 0
        assert balance(ctx, expense) == Decimal("70.00")


@pytest.mark.journey("E18")
def test_a_dollar_credit_is_refunded_at_another_rate(cast: Cast) -> None:
    """100.00 USD booked and paid at 1500, 30.00 credited at the bill's rate and
    paid back when the dollar is at 1600: 3000.00 is gained."""
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        withholds_nothing(ctx)
        bank_account = open_account(ctx, held, "bank", "asset")
        owed = open_account(ctx, held, "owed", "owed")
        expense = open_account(ctx, held, "expense", "cost")
        difference = open_account(ctx, held, "currency_difference", "cost")
        upsert_by_key(
            ctx.db,
            EXCHANGE_DIFFERENCE.domain,
            EXCHANGE_DIFFERENCE.key,
            difference,
            tenant_id=ctx.tenant_id,
        )
    dollars.rate(cast, held, f"{key}:paid-at", "paid_at", today, "1500")
    supplier = new_supplier(cast, held, f"{key}:supplier", "Made-up Supplies")
    with cast.staff("treasury", TREASURY) as ctx:
        given = {"currency_code": "USD", "cash_account_ref": bank_account}
        make(ctx, held, f"{key}:bank", "bank", "bank_account", given=given)

    def press(who, rights, name: str, code: str, action: str) -> None:  # type: ignore[no-untyped-def]
        with cast.staff(who, frozenset(rights)) as ctx:
            values = how_paid() if action == "approve" else None
            if action == "pay":
                values = by_hand(ctx, held, name)
            carry_out(
                ctx,
                kind(code).model,
                action,
                UUID(held.ids[name]),
                key=f"{key}:{name}:{action}",
                reason="",
                values=values,
            )

    with cast.staff("bill clerk", frozenset(roles.TYPE_BILL)) as ctx:
        line = {
            "description": "bill",
            "billed": "1",
            "unit_price": "100.00",
            "tax": "",
            "expense_account": expense,
        }
        make(
            ctx,
            held,
            f"{key}:bill",
            "bill",
            "supplier_bill",
            given={
                "supplier": supplier,
                "liability_account": owed,
                "currency_code": "USD",
            },
            lines={"supplier_bill_line": [line]},
        )
    press("bill booker", roles.BOOK_BILL, "bill", "supplier_bill", "book")
    with cast.staff("pay preparer", frozenset(roles.PREPARE_PAYMENT)) as ctx:
        make(
            ctx,
            held,
            f"{key}:payment",
            "payment",
            "supplier_payment",
            given={
                "supplier": supplier,
                "currency_code": "USD",
                "paid_from_account": bank_account,
            },
            lines={
                "supplier_payment_line": [{"bill": held.ids["bill"], "pay": "100.00"}]
            },
        )
    press(
        "pay approver", roles.APPROVE_PAYMENT, "payment", "supplier_payment", "approve"
    )
    press("payer", roles.PAY_SUPPLIER, "payment", "supplier_payment", "pay")
    with cast.staff("credit clerk", CREDITS) as ctx:
        line = {
            "description": "Short delivery",
            "credited": "1",
            "bill_line": "",
            "unit_price": "30.00",
            "tax": "",
            "expense_account": expense,
        }
        make(
            ctx,
            held,
            f"{key}:credit",
            "credit",
            "supplier_credit",
            given={
                "supplier": supplier,
                "supplier_number": f"CN-{held.run[:6]}",
                "credited_on": today.isoformat(),
                "bill": held.ids["bill"],
                "currency_code": "USD",
                "liability_account": owed,
                "explanation": "Short delivery",
            },
            lines={"supplier_credit_line": [line]},
        )
    press("credit clerk", CREDITS, "credit", "supplier_credit", "book")
    dollars.rate(cast, held, f"{key}:back-at", "back_at", today, "1600")
    with cast.staff("payer", REFUNDS) as ctx:
        make(
            ctx,
            held,
            f"{key}:refund",
            "refund",
            "supplier_refund",
            given={
                "supplier": supplier,
                "credit": held.ids["credit"],
                "advance": "",
                "refunded_on": today.isoformat(),
                "currency_code": "USD",
                "refunded": "30.00",
                "received_into": held.ids["bank"],
            },
        )
    press("payer", REFUNDS, "refund", "supplier_refund", "record")
    with cast.staff("credit clerk", CREDITS) as ctx:
        assert balance(ctx, difference) == Decimal("-3000.00")
        assert balance(ctx, owed) == 0
        assert balance(ctx, expense) == Decimal("105000.00")
        assert balance(ctx, bank_account) == Decimal("-102000.00")
