"""D-1015's class on an expense claim: it leaves its approval while somebody
approves it. Written, never run.

Rules: a claim is either approved or back with its maker, never both, whoever
was first; and a yes pressed on a page read before the claim went back counts
for nothing on the round asked since.

Modules: expenses, approvals.
Stand-ins: the pages (the vote goes to the approvals registry, as the inbox
sends it; the withdrawal to the expenses service). The procurement order that
D-1015 itself names is not written here.
"""

from __future__ import annotations

from uuid import UUID

import pytest
from dotmac_approvals import DecisionAction, get_run, registry
from dotmac_approvals.contracts import OlderVersion
from dotmac_approvals.grants import KernelPeople
from dotmac_expenses import approval
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money_settings import OWED_ACCOUNT, SETTINGS_DOMAIN
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import upsert_by_key

from tests.database_cases.shared import Press, at_once, needs
from tests.scenarios.expense_walking import Company, company
from tests.scenarios.people import Cast
from tests.scenarios.roles import CLAIMANT
from tests.scenarios.test_expense_claim import AMOUNT

CLAIM = approval.CLAIM_PROCESS.code


@pytest.fixture(autouse=True)
def composed() -> None:
    needs("expenses", "approvals")


def _waiting(cast: Cast, *, second: bool) -> tuple[Company, UUID]:
    """A claim handed in; ``second``: a secondary approver after the manager."""
    made = company(
        cast, accounts={"staff_owed": "owed"}, settings={"staff_owed": OWED_ACCOUNT}
    )
    with cast.staff("setup", frozenset()) as ctx:
        upsert_by_key(
            ctx.db,
            SETTINGS_DOMAIN,
            "secondary_approver",
            "true" if second else "false",
            tenant_id=ctx.tenant_id,
        )
    with cast.staff("claimant", CLAIMANT) as ctx:
        claim = made.submit(ctx, AMOUNT)
    return made, claim


def _withdraw(made: Company, claim: UUID):  # type: ignore[no-untyped-def]
    def work(ctx: ListContext) -> None:
        approval.cancel_claim_approval(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            claim_id=claim,
            actor_party_id=made.me,
            actor_reference=ctx.actor_id,
            cancelled_at=ctx.now,
            reason="A line is wrong",
        )

    return work


def _state(cast: Cast, claim: UUID) -> tuple[str, str]:
    """(the claim's status, its latest round's state)."""
    with cast.staff("setup", frozenset()) as ctx:
        row = ctx.db.get(ExpenseClaim, claim)
        assert row is not None and row.approval_run_id is not None
        run = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=row.approval_run_id)
        return str(row.status), str(run.state)


@pytest.mark.parametrize("first_is", ["approve", "withdraw"])
def test_withdrawn_while_it_is_approved(cast: Cast, first_is: str) -> None:
    made, claim = _waiting(cast, second=False)
    manager = made.approvers["manager"]

    def approving(ctx: ListContext) -> None:
        made.vote(ctx, manager, ExpenseClaim, claim, CLAIM)

    yes = Press("manager", frozenset(), approving)
    back = Press("claimant", CLAIMANT, _withdraw(made, claim))
    order = [yes, back] if first_is == "approve" else [back, yes]
    first, second, waited = at_once(cast, *order)
    assert waited, "the two never met: nothing is proven"
    assert first.error is None, first
    assert second.error is not None, "both went through"
    status, run = _state(cast, claim)
    if first_is == "approve":
        assert (status, run) == ("approved", "completed")
    else:
        assert status == "draft" and run != "completed", (status, run)


def test_a_yes_on_the_page_read_before_it_was_sent_back(cast: Cast) -> None:
    made, claim = _waiting(cast, second=True)
    manager = made.approvers["manager"]
    above = made.approvers["second approver"]
    with cast.staff("manager", frozenset()) as ctx:
        row = ctx.db.get(ExpenseClaim, claim)
        assert row is not None
        old = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=row.approval_run_id)
        made.vote(ctx, manager, ExpenseClaim, claim, CLAIM)

    def vote(ctx: ListContext, person: UUID, shown, said, why=None):  # type: ignore[no-untyped-def]
        registry.decide(
            ctx.db,
            ballot=registry.Ballot(
                tenant_id=ctx.tenant_id,
                subject_id=str(claim),
                shown=shown,
                actor_id=person,
                vote=said,
                reason=why,
                on_behalf_of=None,
            ),
            people=KernelPeople(ctx.db, ctx.tenant_id),
            code=CLAIM,
        )

    with cast.staff("second approver", frozenset()) as ctx:
        row = ctx.db.get(ExpenseClaim, claim)
        assert row is not None
        now = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=row.approval_run_id)
        vote(ctx, above, now.shown, DecisionAction.SEND_BACK, "Say which customer")
    assert _state(cast, claim) == ("draft", "sent_back")
    with cast.staff("claimant", CLAIMANT) as ctx:
        made.hand_in(ctx, claim)

    def late(ctx: ListContext) -> None:
        vote(ctx, manager, old.shown, DecisionAction.APPROVE)

    with (
        pytest.raises(OlderVersion),
        cast.staff("manager", frozenset()) as ctx,
    ):
        late(ctx)
    status, run = _state(cast, claim)
    assert (status, run) == ("submitted", "open"), "the old yes counted"
