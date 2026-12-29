"""A bank transfer: the statement line arrives, the clerk enters the customer's
slip for their open invoice from it and approves it against that line. The
invoice is paid and the line matched by the one act.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.models import BankStatement, BankStatementLine
from dotmac_billing.models import BillingDocument
from dotmac_kernel.lists import ListContext
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, act, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.queued import money_settles
from tests.scenarios.roles import FINANCE, RECONCILER, SLIP_DESK, of
from tests.scenarios.selling import money
from tests.scenarios.statement_file import statement_loaded


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def statement_line(cast: Cast, held: Held, key: str) -> UUID:
    """The company's bank account and one credit of the invoice's total on it."""
    today = datetime.now(UTC).date()
    held.ids["bank_reference"] = f"PAY-{held.run[:10]}"
    with cast.acting("treasury", "head_of_finance") as ctx:
        make(
            ctx,
            held,
            f"{key}:bank",
            "bank",
            "bank_account",
            given={
                "currency_code": "NGN",
                "cash_account_ref": held.ids["account:cash"],
            },
        )
    statement_loaded(
        cast,
        UUID(held.ids["bank"]),
        f"S-{held.run[:8]}",
        [
            (
                today,
                held.ids["bank_reference"],
                f"Transfer {held.ids['bank_reference']}",
                money(TOTAL).amount,
            )
        ],
        opening=money("0.00").amount,
        closing=money(TOTAL).amount,
    )
    with cast.acting("reconciler", "accountant") as ctx:
        return ctx.db.scalars(
            select(BankStatementLine.id)
            .join(BankStatement, BankStatement.id == BankStatementLine.statement_id)
            .where(BankStatement.account_id == UUID(held.ids["bank"]))
        ).one()


def invoice_of(ctx: ListContext, held: Held) -> UUID:
    return ctx.db.scalars(
        select(BillingDocument.id).where(
            BillingDocument.tenant_id == ctx.tenant_id,
            BillingDocument.billing_account_id == UUID(held.ids["account_of_customer"]),
        )
    ).one()


def pay_by_slip(cast: Cast, held: Held, key: str, line: UUID) -> None:
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        make(
            ctx,
            held,
            f"{key}:slip",
            "slip",
            "transfer_slip",
            given={
                "submitted_reference": held.ids["bank_reference"],
                "document_reference": "made-up-slip",
                "invoice": str(invoice_of(ctx, held)),
                "amount": TOTAL,
            },
        )
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        act(
            ctx,
            held,
            f"{key}:approve",
            "slip",
            "transfer_slip",
            "approve",
            values={"line": str(line)},
        )
    money_settles(cast)


@pytest.mark.journey("J36")
def test_a_transfer_pays_an_invoice(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    line = statement_line(cast, held, key)
    pay_by_slip(cast, held, key, line)
    with cast.staff("reconciler", RECONCILER) as ctx:
        assert ctx.db.get(BankStatementLine, line).is_matched, "the line is left open"
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "still owing"
        assert balance(ctx, held.ids["account:cash"]) == Decimal(TOTAL)
