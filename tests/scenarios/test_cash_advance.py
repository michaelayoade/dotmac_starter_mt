"""A cash advance from asking to the last naira back: asked, approved by two
people, paid out, a claim settled out of it, the rest paid back. By hand: 100.00
out, 25.00 of it spent on travel, 75.00 returned; nothing stays with the person
and nothing is owed to them. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_approvals import DecisionAction, get_run, registry
from dotmac_approvals.grants import KernelPeople
from dotmac_expenses import (
    CreateClaim,
    PolicyContext,
    advance_approval,
    approval,
    create_claim,
    money,
    submit_claim_for_approval,
)
from dotmac_expenses.contracts import ClaimLineDraft
from dotmac_expenses.models import CashAdvance, ExpenseClaim
from dotmac_expenses.money_settings import (
    ADVANCE_ACCOUNT,
    OWED_ACCOUNT,
    SETTINGS_DOMAIN,
)
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.books import open_account, open_books
from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, balance, pressable
from tests.scenarios.roles import CLAIMANT, EXPENSE_PAYER, EXPENSE_SETUP, SETUP
from tests.scenarios.test_expense_claim import receipted

ADVANCE, SPENT = Decimal("100.00"), Decimal("25.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E67")
def test_an_advance_is_spent_and_the_rest_comes_back(cast: Cast) -> None:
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
    me = line.pop("claimant")
    approvers = {name: line[name] for name in ("manager", "second approver")}
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        travel = open_account(ctx, held, "travel", "cost")
        owed = open_account(ctx, held, "staff_owed", "owed")
        with_staff = open_account(ctx, held, "advances", "asset")
        for spec, account in ((OWED_ACCOUNT, owed), (ADVANCE_ACCOUNT, with_staff)):
            upsert_by_key(
                ctx.db, SETTINGS_DOMAIN, spec.key, account, tenant_id=ctx.tenant_id
            )
        cash = held.ids["account:cash"]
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
                "requires_receipt": "true",
            },
        )

    def approve(model: type, row_id: UUID, code: str) -> None:
        for name, approver in approvers.items():
            with cast.acting(name, "team_lead") as ctx:
                row = ctx.db.get(model, row_id)
                run = get_run(
                    ctx.db, tenant_id=ctx.tenant_id, run_id=row.approval_run_id
                )
                registry.decide(
                    ctx.db,
                    ballot=registry.Ballot(
                        tenant_id=ctx.tenant_id,
                        subject_id=str(row_id),
                        shown=run.shown,
                        actor_id=approver,
                        vote=DecisionAction.APPROVE,
                        reason=None,
                        on_behalf_of=None,
                    ),
                    people=KernelPeople(ctx.db, ctx.tenant_id),
                    code=code,
                )

    with cast.staff("claimant", CLAIMANT) as ctx:
        advance_id = money.request_advance(
            ctx,
            person_party_id=me,
            purpose="A week at a customer site",
            amount=ADVANCE,
            currency_code="NGN",
        ).id
        advance_approval.submit(
            ctx.db,
            tenant_id=ctx.tenant_id,
            advance_id=advance_id,
            actor=me,
            people=KernelPeople(ctx.db, ctx.tenant_id),
        )
    approve(CashAdvance, advance_id, advance_approval.ADVANCE_PROCESS.code)

    # paying out, using and taking back ask the person's own grant
    cast.hired("cashier", "head_of_finance")
    paying = {"payment_date": today.isoformat(), "payment_reference": "walk"}
    with cast.staff("cashier", EXPENSE_PAYER) as ctx:
        assert balance(ctx, with_staff) == 0, "approval paid nothing"
        carry_out(
            ctx,
            CashAdvance,
            "pay_out",
            advance_id,
            key=f"{key}:out",
            values={"pay_from": cash, **paying},
        )
    with cast.staff("cashier", EXPENSE_PAYER) as ctx:
        assert balance(ctx, with_staff) == ADVANCE
        assert balance(ctx, cash) == -ADVANCE

    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = create_claim(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateClaim(
                reference=None,
                claimant_party_id=me,
                purpose="Taxi on the site",
                claim_date=today,
                currency_code="NGN",
                lines=(
                    ClaimLineDraft(
                        category_id=UUID(held.ids["category"]),
                        description="Taxi",
                        claimed_amount=SPENT,
                        expense_date=today,
                    ),
                ),
            ),
            actor_reference=ctx.actor_id,
            recorded_at=ctx.now,
        ).id
        receipted(ctx, claim_id, me)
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
    approve(ExpenseClaim, claim_id, approval.CLAIM_PROCESS.code)

    with cast.staff("cashier", EXPENSE_PAYER) as ctx:
        carry_out(
            ctx,
            ExpenseClaim,
            "use_advance",
            claim_id,
            key=f"{key}:use",
            values={"advance": str(advance_id)},
        )
    with cast.staff("cashier", EXPENSE_PAYER) as ctx:
        assert balance(ctx, owed) == 0, "the advance did not settle the claim"
        assert balance(ctx, with_staff) == ADVANCE - SPENT
        assert balance(ctx, cash) == -ADVANCE, "settling moved money"
        carry_out(
            ctx,
            CashAdvance,
            "repaid",
            advance_id,
            key=f"{key}:back",
            values={
                "repaid_amount": str(ADVANCE - SPENT),
                "pay_into": cash,
                **paying,
            },
        )
    with cast.staff("cashier", EXPENSE_PAYER) as ctx:
        assert balance(ctx, with_staff) == 0, "money still with the person"
        assert balance(ctx, cash) == -SPENT
        assert balance(ctx, travel) == SPENT
        assert ctx.db.get(CashAdvance, advance_id).status == "settled"
        offered = pressable(ctx, "cash_advance", advance_id)
        assert "repaid" not in offered, "a settled advance takes money back"
