"""A company card from handing it out to its statement: two lines, one claimed
and approved by two people, one said to be private. By hand: 80.00 and 20.00
spent on the card; 80.00 becomes travel, 20.00 is owed back by the holder; the
card account owes 100.00 and nothing waits. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_approvals import DecisionAction, get_run, registry
from dotmac_approvals.grants import KernelPeople
from dotmac_expenses import PolicyContext, approval, cards, submit_claim_for_approval
from dotmac_expenses.card_settings import CARD_WAITING_ACCOUNT
from dotmac_expenses.models import CardLine, CashAdvance, ExpenseClaim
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
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CARD_KEEPER, CLAIMANT, EXPENSE_SETUP, SETUP
from tests.scenarios.test_expense_claim import receipted

TRAVEL, PRIVATE = Decimal("80.00"), Decimal("20.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E67")
def test_a_card_statement_is_claimed_and_the_private_part_owed(cast: Cast) -> None:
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
        advances = open_account(ctx, held, "advances", "asset")
        waiting = open_account(ctx, held, "card_waiting", "asset")
        card_owed = open_account(ctx, held, "card_owed", "owed")
        for spec, account in (
            (OWED_ACCOUNT, owed),
            (ADVANCE_ACCOUNT, advances),
            (CARD_WAITING_ACCOUNT, waiting),
        ):
            upsert_by_key(
                ctx.db, SETTINGS_DOMAIN, spec.key, account, tenant_id=ctx.tenant_id
            )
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

    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        card_id = cards.add_card(
            ctx.db,
            ctx.tenant_id,
            cards.NewCard(
                name=f"Card {held.run[:6]}",
                card_kind="pay_later",
                issuer="Bank",
                last_four="4821",
                currency_code="NGN",
                starts_on=today,
                account_id=UUID(card_owed),
            ),
            people=KernelPeople(ctx.db, ctx.tenant_id),
        ).id
        cards.hand_out(ctx, card_id, me, today)
    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        statement = "\n".join(
            f"{today.isoformat()},{amount},out,{key}:{n},Shop"
            for n, amount in enumerate((TRAVEL, PRIVATE))
        )
        first, second = (
            line.id for line in cards.import_statement(ctx, card_id, statement)
        )
    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        assert balance(ctx, waiting) == TRAVEL + PRIVATE
        assert balance(ctx, card_owed) == -(TRAVEL + PRIVATE)

    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = cards.claim_line(
            ctx,
            first,
            category_id=UUID(held.ids["category"]),
            description="Taxi",
        ).claim_id
        cards.make_private(ctx, second)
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

    for name, approver in approvers.items():
        with cast.staff(name, frozenset()) as ctx:
            row = ctx.db.get(ExpenseClaim, claim_id)
            run = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=row.approval_run_id)
            registry.decide(
                ctx.db,
                ballot=registry.Ballot(
                    tenant_id=ctx.tenant_id,
                    subject_id=str(claim_id),
                    shown=run.shown,
                    actor_id=approver,
                    vote=DecisionAction.APPROVE,
                    reason=None,
                    on_behalf_of=None,
                ),
                people=KernelPeople(ctx.db, ctx.tenant_id),
                code=approval.CLAIM_PROCESS.code,
            )

    with cast.staff("card keeper", CARD_KEEPER) as ctx:
        assert balance(ctx, waiting) == 0, "something of the statement still waits"
        assert balance(ctx, travel) == TRAVEL
        assert balance(ctx, advances) == PRIVATE
        assert balance(ctx, owed) == 0, "card money is owed to staff"
        assert balance(ctx, card_owed) == -(TRAVEL + PRIVATE)
        debt = ctx.db.get(CashAdvance, ctx.db.get(CardLine, second).advance_id)
        assert (debt.kind, debt.status) == ("private_card", "paid_out")
