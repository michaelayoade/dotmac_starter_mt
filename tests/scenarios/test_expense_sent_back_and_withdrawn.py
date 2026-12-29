"""A claim that does not go straight through. The approver is reminded of it,
refuses it with a reason, and the claimant corrects it and hands it in again.
Another is taken back by its maker while it waits. The manager's limit for a
week stops the second claim of the week until it is raised. An approval is
taken back before the money is paid, and its cost leaves the books.

Stand-in: the calendar (the reminder job is asked as of two weeks on). The
reminder is read in the queue and not delivered. Written new, not run.

| Step | Code |
|---|---|
| reminded | approvals reminders.remind, the day job's function |
| sent back | the approver's "Refuse", then the claim's "Correct and hand in again" |
| withdrawn while waiting | the claim's "Cancel" |
| the week's limit | approvals limits.set_authority_limit, asked at the vote |
| approval taken back | the claim's "Take back the approval" |
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_approvals import DecisionAction, get_run, registry, reminders
from dotmac_approvals.authority import LimitPeriod
from dotmac_approvals.contracts import ApprovalError, OlderVersion
from dotmac_approvals.grants import KernelPeople
from dotmac_approvals.limits import set_authority_limit
from dotmac_approvals.process_contracts import Who, WhoKind
from dotmac_expenses import approval
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money_settings import OWED_ACCOUNT
from dotmac_kernel.list_action import ActionNotFound
from dotmac_kernel.money import Money, currency
from dotmac_kernel.testing.kind_conformance import World
from dotmac_template_studio.models import NoticeMessage
from dotmac_template_studio.notice_service import QUEUED
from sqlalchemy import select

from tests.scenarios.approvals_page import approve, shown
from tests.scenarios.expense_walking import Company, company
from tests.scenarios.hired_staff import at_own_address
from tests.scenarios.journey import carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CLAIMANT

AMOUNT = Decimal("25.00")
TAKES_BACK = frozenset(
    {"expenses.claims.read", "expenses.claims.cancel", "accounting.account.read"}
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E66")
@pytest.mark.journey("E23", part=True)
def test_a_claim_is_sent_back_withdrawn_and_held_by_the_week(cast: Cast) -> None:
    at = company(cast, accounts={"owed": "owed"}, settings={"owed": OWED_ACCOUNT})
    code = approval.CLAIM_PROCESS.code
    manager = at.approvers["manager"]

    def submit() -> UUID:
        with cast.staff("claimant", CLAIMANT) as ctx:
            return at.submit(ctx, AMOUNT)

    def status(claim_id: UUID) -> str:
        with cast.staff("claimant", CLAIMANT) as ctx:
            row = ctx.db.get(ExpenseClaim, claim_id)
            return str(getattr(row.status, "value", row.status))

    def press(claim_id: UUID, action: str, key: str, **more: object) -> None:
        with cast.staff("claimant", CLAIMANT) as ctx:
            carry_out(
                ctx, ExpenseClaim, action, claim_id, key=f"{at.key}:{key}", **more
            )

    # reminded: it has waited, and the approver is told
    claim_id = submit()
    _reminded(cast, manager, claim_id)

    # sent back with a reason, corrected and handed in again
    _refuse(cast, at, manager, claim_id, code)
    assert status(claim_id) == "rejected"
    press(claim_id, "reopen", "reopen")
    assert status(claim_id) == "draft"
    press(claim_id, "rename", "rename", values={"new_purpose": "Taxi, both ways"})
    with cast.staff("claimant", CLAIMANT) as ctx:
        at.hand_in(ctx, claim_id)
    assert status(claim_id) == "submitted"

    # withdrawn by its maker while it waits: nobody can approve it after
    gone = submit()
    with cast.acting("manager", "team_lead") as ctx:
        run = ctx.db.get(ExpenseClaim, gone).approval_run_id
        seen = shown(ctx, run)
    press(gone, "cancel", "withdraw", reason="Claimed twice")
    assert status(gone) == "cancelled"
    # on the page, Approve pressed on what was open before the withdrawal answers
    # "not available": the withdrawn request is no longer this person's
    with (
        pytest.raises(ActionNotFound),
        cast.acting("manager", "team_lead") as ctx,
    ):
        approve(ctx, run, key=f"{at.key}:late", seen=seen)
    assert status(gone) == "cancelled"
    with (
        pytest.raises(OlderVersion),
        cast.staff("manager", frozenset()) as ctx,
    ):
        at.vote(ctx, manager, ExpenseClaim, gone, code)

    # the manager's week: 30.00 holds one claim of 25.00 and not a second
    def week(amount: str) -> None:
        with cast.acting("administrator", "admin") as ctx:
            set_authority_limit(
                ctx.db,
                tenant_id=ctx.tenant_id,
                declaration=approval.CLAIM_PROCESS,
                holder=Who(WhoKind.PERSON, str(manager)),
                period=LimitPeriod.WEEK,
                amount=Money.of(Decimal(amount), currency("NGN")),
                set_by=UUID(ctx.actor_id),
                people=KernelPeople(ctx.db, ctx.tenant_id),
            )

    week("30.00")
    at.approve(cast, ExpenseClaim, claim_id, code)
    assert status(claim_id) == "approved"
    second = submit()
    with pytest.raises(ApprovalError), cast.staff("manager", frozenset()) as ctx:
        at.vote(ctx, manager, ExpenseClaim, second, code)
    week("100.00")
    at.approve(cast, ExpenseClaim, second, code)
    assert status(second) == "approved"

    # an approval taken back before payment: the cost leaves the books
    with cast.staff("finance", TAKES_BACK) as ctx:
        assert balance(ctx, at.accounts["travel"]) == AMOUNT * 2
        carry_out(
            ctx,
            ExpenseClaim,
            "withdraw_approval",
            second,
            key=f"{at.key}:taken-back",
            reason="Not a business journey",
        )
    assert status(second) == "approval_withdrawn"
    with cast.staff("finance", TAKES_BACK) as ctx:
        assert balance(ctx, at.accounts["travel"]) == AMOUNT


def _reminded(cast: Cast, manager: UUID, claim_id: UUID) -> None:
    # the reminder carries a link: without the installation's address it waits
    with at_own_address(), cast.staff("claimant", CLAIMANT) as ctx:
        later = ctx.now + timedelta(days=14)
        while later.weekday() > 4:
            later += timedelta(days=1)
        reminders.remind(ctx.db, ctx.tenant_id, later)
    with cast.staff("claimant", CLAIMANT) as ctx:
        run = ctx.db.get(ExpenseClaim, claim_id).approval_run_id
        told = ctx.db.scalars(
            select(NoticeMessage.status).where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == reminders.WAITING.code,
                NoticeMessage.party_id == manager,
                NoticeMessage.dedupe_key.startswith(f"approvals.waiting:{run}:"),
            )
        ).all()
    assert told == [QUEUED], f"the approver was not reminded of this claim: {told}"


def _refuse(cast: Cast, at: Company, manager: UUID, claim_id: UUID, code: str) -> None:
    with cast.staff("manager", frozenset()) as ctx:
        row = ctx.db.get(ExpenseClaim, claim_id)
        run = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=row.approval_run_id)
        registry.decide(
            ctx.db,
            ballot=registry.Ballot(
                tenant_id=ctx.tenant_id,
                subject_id=str(claim_id),
                shown=run.shown,
                actor_id=manager,
                vote=DecisionAction.REJECT,
                reason="The purpose does not say which customer",
                on_behalf_of=None,
            ),
            people=KernelPeople(ctx.db, ctx.tenant_id),
            code=code,
        )
