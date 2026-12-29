"""A claim needs two people: one approval books nothing, nobody gives both, and
the claimant gives neither. Written new, not run.

| Step | Code |
|---|---|
| written and handed in | service.create_claim, approval.submit_claim_for_approval |
| claimant, then the first approver twice, refused | approvals registry.decide |
| first approver | registry.decide with approval.CLAIM_PROCESS |
| secondary approver (setting on at start) | approval.py, second.py |
| booked at the second approval | booking_claims.book_approved_claim |
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest
from dotmac_approvals.contracts import ApprovalError
from dotmac_expenses import approval
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money_settings import OWED_ACCOUNT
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
def test_one_approval_is_not_enough_and_nobody_gives_both(cast: Cast) -> None:
    at = company(cast, accounts={"owed": "owed"}, settings={"owed": OWED_ACCOUNT})
    code = approval.CLAIM_PROCESS.code
    manager, second = at.approvers.values()
    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = at.submit(ctx, AMOUNT)

    def refused(name: str, person: object) -> None:
        with (
            pytest.raises(ApprovalError),
            cast.staff(name, frozenset()) as ctx,
        ):
            at.vote(ctx, person, ExpenseClaim, claim_id, code)

    refused("claimant", at.me)
    with cast.staff("manager", frozenset()) as ctx:
        at.vote(ctx, manager, ExpenseClaim, claim_id, code)
    refused("manager", manager)
    with cast.staff("payer", EXPENSE_PAYER) as ctx:
        assert ctx.db.get(ExpenseClaim, claim_id).status == "submitted"
        assert balance(ctx, at.accounts["travel"]) == 0, "one approval booked it"
    with cast.staff("second approver", frozenset()) as ctx:
        at.vote(ctx, second, ExpenseClaim, claim_id, code)
    with cast.staff("payer", EXPENSE_PAYER) as ctx:
        assert ctx.db.get(ExpenseClaim, claim_id).status == "approved"
        assert balance(ctx, at.accounts["travel"]) == AMOUNT
        assert balance(ctx, at.accounts["owed"]) == -AMOUNT
