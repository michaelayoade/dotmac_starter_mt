"""An expense on a visit: the field technician does the visit, claims the taxi
on their own pages against it, two approve, and the line still names the visit.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_expenses import approval
from dotmac_expenses.models import ExpenseClaim, ExpenseClaimLine
from dotmac_expenses.money_settings import OWED_ACCOUNT
from dotmac_kernel.datasets import OWN
from dotmac_kernel.doctype_resource import save, save_parts
from dotmac_kernel.testing.kind_conformance import World
from dotmac_work_orders.models import WorkOrder
from sqlalchemy import select

from tests.scenarios.expense_walking import company
from tests.scenarios.journey import carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.teams import PLANNER, technician_in_a_team
from tests.scenarios.test_expense_own_pages import _add_file

AMOUNT = Decimal("25.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J2", part=True)
def test_a_technician_claims_an_expense_on_a_visit(cast: Cast) -> None:
    at = company(
        cast,
        accounts={"owed": "owed"},
        settings={"owed": OWED_ACCOUNT},
        claimant_role="field_technician",
    )
    held, key = at.held, at.key
    technician_in_a_team(cast, held, key, name="claimant")
    with cast.acting(*PLANNER) as ctx:
        make(
            ctx,
            held,
            f"{key}:visit",
            "visit",
            "visit",
            given={"title": "Made-up repair", "warehouse_id": ""},
        )
    visit = UUID(held.ids["visit"])
    with cast.acting(*PLANNER) as ctx:
        carry_out(
            ctx,
            WorkOrder,
            "plan",
            visit,
            key=f"{key}:plan",
            values={
                "installer": str(at.me),
                "scheduled_start": datetime.now(UTC).isoformat(),
            },
        )
    for step in ("start", "complete"):
        with cast.acting("claimant", "field_technician") as ctx:
            carry_out(ctx, WorkOrder, step, visit, key=f"{key}:{step}")

    claim_kind = kind("expense_claim")
    with cast.outside(OWN, at.me) as ctx:
        claim_id = save(
            ctx,
            claim_kind,
            None,
            {"purpose": "Taxi to the visit", "currency_code": "NGN"},
            {},
            None,
            key=f"{key}:claim",
        )
    with cast.outside(OWN, at.me) as ctx:
        line = {
            "category_id": held.ids["category"],
            "description": "Taxi",
            "expense_date": at.today.isoformat(),
            "claimed_amount": str(AMOUNT),
            "visit_id": str(visit),
        }
        save_parts(
            ctx,
            claim_kind,
            claim_id,
            lambda: claim_id,
            {"expense_claim_line": [line]},
            {},
            key=f"{key}:line",
        )
    claim = UUID(claim_id)
    with cast.outside(OWN, at.me) as ctx:
        line_id = ctx.db.scalars(
            select(ExpenseClaimLine.id).where(ExpenseClaimLine.claim_id == claim)
        ).one()
        _add_file(ctx, line_id, "receipt")
    with cast.outside(OWN, at.me) as ctx:
        carry_out(ctx, ExpenseClaim, "submit", claim, key=f"{key}:in")
    at.approve(cast, ExpenseClaim, claim, approval.CLAIM_PROCESS.code)

    with cast.outside(OWN, at.me) as ctx:
        assert ctx.db.get(ExpenseClaim, claim).status == "approved"
        row = ctx.db.get(ExpenseClaimLine, line_id)
        assert row.visit_id == visit, "the expense is on no visit"
        assert row.visit_name, "the claim does not name the visit"
    with cast.staff("payer", frozenset({"accounting.account.read"})) as ctx:
        assert balance(ctx, at.accounts["owed"]) == -AMOUNT
