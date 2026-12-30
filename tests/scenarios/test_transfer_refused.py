"""A transfer slip that doesn't hold is refused: the invoice stays owed and the
bank line stays open.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest
from dotmac_banking.models import BankStatementLine
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, act, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import FINANCE, SLIP_DESK, of
from tests.scenarios.test_transfer_proof import invoice_of, statement_line


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J36")
def test_a_slip_is_refused(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    line = statement_line(cast, held, key)
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        make(
            ctx,
            held,
            f"{key}:slip",
            "slip",
            "transfer_slip",
            given={
                "submitted_reference": "not-on-the-statement",
                "document_reference": "made-up-slip",
                "invoice": str(invoice_of(ctx, held)),
                "amount": TOTAL,
            },
        )
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        act(
            ctx,
            held,
            f"{key}:reject",
            "slip",
            "transfer_slip",
            "reject",
            values={"why": "No such payment"},
        )
    with cast.staff("cashier", of(SLIP_DESK)) as ctx:
        slip = ctx.db.get(kind("transfer_slip").model, held.ids["slip"])
        assert str(slip.status).lower() == "rejected", slip.status
        assert not ctx.db.get(BankStatementLine, line).is_matched
    with cast.staff("finance", FINANCE) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == Decimal(TOTAL)
