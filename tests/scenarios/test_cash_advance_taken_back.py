"""An advance paid out and partly used on a claim, then both taken back: the use
first, the payment after. Written new, not run.

| Step | Code |
|---|---|
| asked and handed in | money.request_advance, advance_approval.submit |
| two approvals | approvals registry.decide, advance_approval.ADVANCE_PROCESS |
| paid out | record action pay_out, money._pay_out |
| claim settled out of it | record action use_advance, money.use_advance |
| payment taken back while a use stands, refused | money.undo_advance_payment |
| use, then payment, taken back | record actions take_back_use, take_back_payment |
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest
from dotmac_approvals.grants import KernelPeople
from dotmac_expenses import advance_approval, approval, money
from dotmac_expenses.models import AdvanceUse, CashAdvance, ExpenseClaim
from dotmac_expenses.money_settings import ADVANCE_ACCOUNT, OWED_ACCOUNT
from dotmac_kernel.exceptions import ConflictError
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.expense_walking import company
from tests.scenarios.journey import carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CLAIMANT, EXPENSE_PAYER

ADVANCE, SPENT = Decimal("100.00"), Decimal("25.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E67")
def test_a_use_and_then_the_payment_are_taken_back(cast: Cast) -> None:
    at = company(
        cast,
        accounts={"owed": "owed", "advances": "asset"},
        settings={"owed": OWED_ACCOUNT, "advances": ADVANCE_ACCOUNT},
    )
    with cast.staff("claimant", CLAIMANT) as ctx:
        advance_id = money.request_advance(
            ctx,
            person_party_id=at.me,
            purpose="A week at a customer site",
            amount=ADVANCE,
            currency_code="NGN",
        ).id
        advance_approval.submit(
            ctx.db,
            tenant_id=ctx.tenant_id,
            advance_id=advance_id,
            actor=at.me,
            people=KernelPeople(ctx.db, ctx.tenant_id),
        )
    at.approve(cast, CashAdvance, advance_id, advance_approval.ADVANCE_PROCESS.code)

    # paying out, using and taking back ask the person's own grant
    cast.hired("cashier", "head_of_finance")

    def press(model: type, action: str, record: object, step: str, **more: object):
        with cast.staff("cashier", EXPENSE_PAYER) as ctx:
            carry_out(ctx, model, action, record, key=f"{at.key}:{step}", **more)

    paid = {"payment_date": at.today.isoformat(), "payment_reference": "walk"}
    press(
        CashAdvance,
        "pay_out",
        advance_id,
        "out",
        values={"pay_from": at.accounts["cash"], **paid},
    )
    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = at.submit(ctx, SPENT)
    at.approve(cast, ExpenseClaim, claim_id, approval.CLAIM_PROCESS.code)
    press(
        ExpenseClaim,
        "use_advance",
        claim_id,
        "use",
        values={"advance": str(advance_id)},
    )
    with pytest.raises(ConflictError):
        press(
            CashAdvance,
            "take_back_payment",
            advance_id,
            "too-soon",
            reason="Sent back",
        )
    with cast.staff("cashier", EXPENSE_PAYER) as ctx:
        use = ctx.db.scalar(
            select(AdvanceUse.id).where(AdvanceUse.advance_id == advance_id)
        )
    press(
        CashAdvance,
        "take_back_use",
        advance_id,
        "unuse",
        reason="Wrong claim",
        values={"use": str(use)},
    )
    press(CashAdvance, "take_back_payment", advance_id, "unpay", reason="Sent back")
    with cast.staff("cashier", EXPENSE_PAYER) as ctx:
        assert balance(ctx, at.accounts["advances"]) == 0
        assert balance(ctx, at.accounts["cash"]) == 0
        assert balance(ctx, at.accounts["owed"]) == -SPENT, "the claim is owed again"
        assert ctx.db.get(CashAdvance, advance_id).status == "approved"
