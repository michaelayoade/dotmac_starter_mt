"""A claim nobody decides does not wait for ever, where the company says so. The
setting is off as it starts. With it set, the day job gives the claim back to its
maker as a draft, ends the approval and queues a message to them; nothing is
approved, booked or paid. The maker hands it in again and it is decided.

Stand-ins: the clock (the job is started 31 days on) and the notices queue, which
is not delivered. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_approvals.contracts import OlderVersion
from dotmac_expenses import approval, claim_expiry
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money_settings import (
    CLAIM_EXPIRY_DAYS,
    OWED_ACCOUNT,
    SETTINGS_DOMAIN,
)
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.expense_walking import company
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CLAIMANT, SETUP

AMOUNT = Decimal("25.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E23", part=True)
@pytest.mark.journey("E66")
def test_a_claim_that_waits_too_long_goes_back_to_its_maker(cast: Cast) -> None:
    at = company(cast, accounts={"owed": "owed"}, settings={"owed": OWED_ACCOUNT})
    code = approval.CLAIM_PROCESS.code

    def status(claim_id: UUID) -> str:
        with cast.staff("claimant", CLAIMANT) as ctx:
            row = ctx.db.get(ExpenseClaim, claim_id)
            return str(getattr(row.status, "value", row.status))

    def a_month_on() -> None:
        """The day job, started a month after the claim came in."""
        later = datetime.now(UTC) + timedelta(days=31)
        cast.run_job("expenses", claim_expiry.JOB, at=later)

    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = at.submit(ctx, AMOUNT)
        shown = ctx.db.get(ExpenseClaim, claim_id).approval_run_id

    a_month_on()  # off as it starts
    assert status(claim_id) == "submitted"

    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SETTINGS_DOMAIN,
            CLAIM_EXPIRY_DAYS.key,
            30,
            tenant_id=ctx.tenant_id,
        )
    a_month_on()
    assert status(claim_id) == "draft"
    with pytest.raises(OlderVersion), cast.staff("manager", frozenset()) as ctx:
        approver = at.approvers["manager"]
        at.vote(ctx, approver, ExpenseClaim, claim_id, code, run_id=shown)

    with cast.staff("claimant", CLAIMANT) as ctx:
        at.hand_in(ctx, claim_id)
    at.approve(cast, ExpenseClaim, claim_id, code)
    assert status(claim_id) == "approved"
    with cast.staff("finance", frozenset({"accounting.account.read"})) as ctx:
        assert balance(ctx, at.accounts["travel"]) == AMOUNT, "booked once"
