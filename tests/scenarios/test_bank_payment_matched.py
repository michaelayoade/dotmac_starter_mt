"""A customer's payment recorded on their account, then the bank's statement line
for it: the line must be matchable without booking the money twice.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from uuid import UUID

import pytest
from dotmac_banking.models import BankStatement, BankStatementLine, Reconciliation
from dotmac_billing.models import BillingAccount
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast
from tests.scenarios.test_transfer_proof import statement_line


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E27")
def test_a_recorded_payment_is_matched(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    line_id = statement_line(cast, held, key)
    with cast.acting("receivables", "receivables_clerk") as ctx:
        carry_out(
            ctx,
            BillingAccount,
            "record_payment",
            UUID(held.ids["account_of_customer"]),
            key=f"{key}:paid",
            values={
                "amount": TOTAL,
                "paid_on": datetime.now(UTC).date().isoformat(),
                "reference": held.ids["bank_reference"],
                "paid_into": "not known",
            },
        )
    with cast.acting("reconciler", "accountant") as ctx:
        carry_out(ctx, BankStatementLine, "match", line_id, key=f"{key}:match")
        line = ctx.db.get(BankStatementLine, line_id)
        ctx.db.refresh(line)
        assert line.is_matched, (
            "[billing/banking] a payment recorded on a customer's account leaves "
            "nothing its bank line can be matched with"
        )

    # the statement is reconciled: the books and the bank say the same
    with cast.acting("reconciler", "accountant") as ctx:
        statement_id = ctx.db.get(BankStatementLine, line_id).statement_id
        carry_out(ctx, BankStatement, "prepare", statement_id, key=f"{key}:prepare")
    with cast.acting("approver", "head_of_finance") as ctx:
        found = ctx.db.scalars(
            select(Reconciliation).where(Reconciliation.statement_id == statement_id)
        ).one()
        carry_out(ctx, Reconciliation, "approve", found.id, key=f"{key}:approve")
    with cast.acting("reconciler", "accountant") as ctx:
        found = ctx.db.scalars(
            select(Reconciliation).where(Reconciliation.statement_id == statement_id)
        ).one()
        assert str(found.status) == "approved"
