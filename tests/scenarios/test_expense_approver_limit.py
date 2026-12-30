"""An approver whose limit is below a claim's amount can't approve it; raised,
they can. Written new, not run.

| Step | Code |
|---|---|
| handed in | approval.submit_claim_for_approval |
| the manager's limit for one item | approvals limits.set_authority_limit |
| refused at the vote | limits.authority_refusal, asked by registry.decide |
| limit raised, approved by two, booked | booking_claims.book_approved_claim |
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_approvals.authority import LimitPeriod
from dotmac_approvals.contracts import ApprovalError
from dotmac_approvals.grants import KernelPeople
from dotmac_approvals.limits import set_authority_limit
from dotmac_approvals.process_contracts import Who, WhoKind
from dotmac_expenses import approval
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money_settings import OWED_ACCOUNT
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.expense_walking import company
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CLAIMANT, EXPENSE_PAYER

AMOUNT = Decimal("25.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E66")
@pytest.mark.journey("E23", part=True)
def test_a_claim_over_the_managers_limit_waits(cast: Cast) -> None:
    at = company(cast, accounts={"owed": "owed"}, settings={"owed": OWED_ACCOUNT})
    code = approval.CLAIM_PROCESS.code
    manager = at.approvers["manager"]
    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = at.submit(ctx, AMOUNT)

    def limit(amount: str) -> None:
        with cast.acting("administrator", "admin") as ctx:
            set_authority_limit(
                ctx.db,
                tenant_id=ctx.tenant_id,
                declaration=approval.CLAIM_PROCESS,
                holder=Who(WhoKind.PERSON, str(manager)),
                period=LimitPeriod.ITEM,
                amount=Money.of(Decimal(amount), currency("NGN")),
                set_by=UUID(ctx.actor_id),
                people=KernelPeople(ctx.db, ctx.tenant_id),
            )

    limit("10.00")
    with pytest.raises(ApprovalError), cast.staff("manager", frozenset()) as ctx:
        at.vote(ctx, manager, ExpenseClaim, claim_id, code)
    limit("100.00")
    at.approve(cast, ExpenseClaim, claim_id, code)
    with cast.staff("payer", EXPENSE_PAYER) as ctx:
        assert balance(ctx, at.accounts["travel"]) == AMOUNT
