"""A claim a manager approved in the other application arrives, is made a claim
here, takes one more approval, is booked, and its standing is written back.
Written new, not run.

| Step | Code |
|---|---|
| their list read over plain HTTP | claim_files.CLAIMS, claim_received.take |
| "Which category is this?" by the payables clerk | claim_received.which_category |
| the job makes the claim and hands it in | claim_received.job |
| the second approval, on the approvals page | approvals ITEM_LIST "approve" |
| the answer row the other application reads | claim_received.answer_one |

Stand-in: the other application's list, served on this computer to the real feed
connector; the key the connection's secret is sealed with is made up.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from dotmac_expenses.claim_records import (
    ClaimAnswerShare,
    ClaimCategoryMatch,
    ClaimReceived,
)
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money_settings import OWED_ACCOUNT
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.approvals_page import approve
from tests.scenarios.expense_walking import company
from tests.scenarios.journey import carry_out, make
from tests.scenarios.other_app import keeping, sealing
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import EXPENSE_PAYER, EXPENSE_SETUP

AMOUNT = Decimal("25.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    with sealing(made):
        yield made
    made.close()


@pytest.mark.journey("E66")
def test_a_claim_approved_in_the_other_application_is_taken_up(cast: Cast) -> None:
    at = company(cast, accounts={"owed": "owed"}, settings={"owed": OWED_ACCOUNT})
    key = at.key
    # a category that asks no receipt: their receipts are files of their own,
    # and the list served here holds none
    with cast.staff("expense setup", EXPENSE_SETUP) as ctx:
        make(
            ctx,
            at.held,
            f"{key}:tolls",
            "tolls",
            "expense_category",
            given={
                "code": f"L{at.held.run[:6]}",
                "name": "Tolls",
                "expense_account_id": at.accounts["travel"],
                "requires_receipt": "false",
            },
        )
    theirs_id = f"claim-{at.held.run[:8]}"
    record = {
        "number": f"SUB-{at.held.run[:6]}",
        "claimant": at.held.ids["line:claimant:employee"],
        "approver": at.held.ids["line:manager:employee"],
        "approved_at": datetime.now(UTC).isoformat(),
        "purpose": "Taxi to a customer",
        "day": at.today.isoformat(),
        "currency": "NGN",
        "lines": [
            {
                "day": at.today.isoformat(),
                "words": "Tolls on the way",
                "category": "their-tolls",
                "category_name": "Tolls",
                "amount": str(AMOUNT),
                "tax": "0.00",
                "why_lower": None,
                "reason": None,
                "project": None,
                "visit": None,
                "files": [],
            }
        ],
        "answered": None,
        "said_here": False,
    }
    with keeping(cast, at.held, "claims_to_pay", "claims_to_pay") as (theirs, read):
        theirs.publish((theirs_id, 1, record))
        read()

    def arrived() -> ClaimReceived:
        with cast.staff("setup", frozenset()) as ctx:
            row = ctx.db.scalars(
                select(ClaimReceived).where(
                    ClaimReceived.tenant_id == ctx.tenant_id,
                    ClaimReceived.other_id == theirs_id,
                )
            ).one()
            ctx.db.expunge(row)
            return row

    assert arrived().claim_id is None, "made before its category was named"
    with cast.acting("payables", "payables_clerk") as ctx:
        match = ctx.db.scalars(
            select(ClaimCategoryMatch.id).where(
                ClaimCategoryMatch.tenant_id == ctx.tenant_id,
                ClaimCategoryMatch.other_id == "their-tolls",
            )
        ).one()
        carry_out(
            ctx,
            ClaimCategoryMatch,
            "which_category",
            match,
            key=f"{key}:which",
            values={"category": at.held.ids["tolls"]},
        )
    cast.run_job("expenses", "expenses.claims_received")
    claim_id = arrived().claim_id
    assert claim_id, f"no claim was made: {arrived().waits}"

    # their manager's approval is the first of two; one here is needed
    with cast.acting("second approver", "team_lead") as ctx:
        claim = ctx.db.get(ExpenseClaim, claim_id)
        approve(ctx, claim.approval_run_id, key=f"{key}:approve")
    with cast.staff("payer", EXPENSE_PAYER) as ctx:
        assert balance(ctx, at.accounts["travel"]) == AMOUNT
    cast.run_job("expenses", "expenses.claims_received")
    received = arrived()
    with cast.staff("setup", frozenset()) as ctx:
        answer = ctx.db.get(ClaimAnswerShare, received.id)
        assert answer is not None and answer.state == "booked", "not told booked"
        assert answer.owed == AMOUNT
