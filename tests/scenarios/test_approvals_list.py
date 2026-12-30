"""One list of what waits for an approver: an expense claim and a cash advance
of the same person stand in it together, and leave it as they are decided. The
secondary approver sees each only after the approver. The approver can put an
item aside until a later day and bring it back. The approvers hold the role
team_lead and stand above the claimant in the staff records. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_approvals import DecisionAction, processes, registry
from dotmac_approvals.grants import KernelPeople
from dotmac_approvals.lists import BRING_BACK, ITEM_LIST, PUT_ASIDE
from dotmac_expenses import (
    CreateClaim,
    PolicyContext,
    advance_approval,
    create_claim,
    money,
    submit_claim_for_approval,
)
from dotmac_expenses.contracts import ClaimLineDraft
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import open_account, open_books
from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import CLAIMANT, EXPENSE_SETUP, SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E75")
def test_one_list_of_approvals(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    line = reporting_line(
        cast,
        held,
        f"{key}:line",
        ("claimant", "staff"),
        ("manager", "team_lead"),
        ("second approver", "team_lead"),
    )
    me = line["claimant"]
    first, second = line["manager"], line["second approver"]

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        travel = open_account(ctx, held, "travel", "cost")
    with cast.staff("expense setup", EXPENSE_SETUP) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "expense_category",
            given={
                "code": f"T{held.run[:6]}",
                "name": "Travel",
                "expense_account_id": travel,
            },
        )

    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = create_claim(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateClaim(
                reference=None,
                claimant_party_id=me,
                purpose="Taxi to a customer",
                claim_date=today,
                currency_code="NGN",
                lines=(
                    ClaimLineDraft(
                        category_id=UUID(held.ids["category"]),
                        description="Taxi",
                        claimed_amount=Decimal("25.00"),
                        expense_date=today,
                    ),
                ),
            ),
            actor_reference=ctx.actor_id,
            recorded_at=ctx.now,
        ).id
        submit_claim_for_approval(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            claim_id=claim_id,
            context=PolicyContext(),
            actor_party_id=me,
            actor_reference=ctx.actor_id,
            submitted_at=ctx.now,
            people=KernelPeople(ctx.db, ctx.tenant_id),
        )
        advance_id = money.request_advance(
            ctx,
            person_party_id=me,
            purpose="A week at a customer site",
            amount=Decimal("100.00"),
            currency_code="NGN",
        ).id
        advance_approval.submit(
            ctx.db,
            tenant_id=ctx.tenant_id,
            advance_id=advance_id,
            actor=me,
            people=KernelPeople(ctx.db, ctx.tenant_id),
        )

    both = {str(claim_id), str(advance_id)}

    def waiting(ctx: ListContext, person: UUID) -> dict[str, processes.WaitingItem]:
        declarations = {
            code: process.declaration
            for code, process in registry.registered_processes().items()
        }
        found = processes.waiting_for(
            ctx.db,
            tenant_id=ctx.tenant_id,
            person_id=person,
            declarations=declarations,
            people=KernelPeople(ctx.db, ctx.tenant_id),
        )
        return {item.subject_id: item for item in found}

    # one item is put aside until a later day, and brought back
    with cast.acting("manager", "team_lead") as ctx:
        item = str(waiting(ctx, first)[str(claim_id)].run_id)
        with pytest.raises(
            ActionRefused, match=r"approvals\.refused\.aside_day"
        ) as refused:
            PUT_ASIDE.command(ctx, item, {"until": today.isoformat()}, None)
        assert "after today" in refused.value.word.default
        until = today + timedelta(days=3)
        PUT_ASIDE.command(ctx, item, {"until": until.isoformat()}, None)
    with cast.acting("manager", "team_lead") as ctx:
        row = ITEM_LIST.reader.records(ctx, [item])[item]
        assert row["aside_until"] == until, "not put aside"
        BRING_BACK.command(ctx, item, {}, None)
    with cast.acting("manager", "team_lead") as ctx:
        row = ITEM_LIST.reader.records(ctx, [item])[item]
        assert row["aside_until"] is None, "not brought back"

    for name, approver, later in (
        ("manager", first, second),
        ("second approver", second, None),
    ):
        with cast.acting(name, "team_lead") as ctx:
            mine = waiting(ctx, approver)
            assert set(mine) == both, f"not both in the {name}'s list"
            assert later is None or not waiting(ctx, later), "asked too early"
            for subject, item in mine.items():
                registry.decide(
                    ctx.db,
                    ballot=registry.Ballot(
                        tenant_id=ctx.tenant_id,
                        subject_id=subject,
                        shown=processes.get_run(
                            ctx.db, tenant_id=ctx.tenant_id, run_id=item.run_id
                        ).shown,
                        actor_id=approver,
                        vote=DecisionAction.APPROVE,
                        reason=None,
                        on_behalf_of=None,
                    ),
                    people=KernelPeople(ctx.db, ctx.tenant_id),
                    code=item.process_code,
                )
        with cast.acting(name, "team_lead") as ctx:
            assert not waiting(ctx, approver), f"still waiting for the {name}"
