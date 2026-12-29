"""An approved claim is paid through the bank file: the claimant says where, the
claim enters the file, the bank's "paid" books it. Written new, not run.

| Step | Code |
|---|---|
| the claimant's payee account, while a draft | money.set_payee |
| handed in, two approvals, booked | approval.py, booking_claims |
| the claim is offered to the file | bank_pay._claims_waiting, _read_claim |
| file made and finished | banking record actions bank_file, finish |
| the bank paid | banking paid_all, bank_pay._claim_paid, money._settle |

Stand-in: the name check is switched off (no provider). The layout and the
download of the file are the supplier walk's and are not repeated.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_banking.models import BankFile
from dotmac_expenses import approval
from dotmac_expenses.models import ExpenseClaim
from dotmac_expenses.money import set_payee
from dotmac_expenses.money_settings import OWED_ACCOUNT, PROPOSED_BANK
from dotmac_expenses.money_settings import SETTINGS_DOMAIN as EXPENSE_SETTINGS
from dotmac_kernel.display import company_day
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios import roles
from tests.scenarios.expense_walking import company
from tests.scenarios.journey import carry_out, kind, make
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import CLAIMANT, EXPENSE_PAYER, of

AMOUNT = Decimal("25.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E23", part=True)
def test_a_claim_is_paid_through_the_bank_file(cast: Cast) -> None:
    at = company(
        cast,
        accounts={"owed": "owed", "bank": "asset"},
        settings={"owed": OWED_ACCOUNT},
    )
    officer = of(
        roles.BANK_FILE_MAKER,
        roles.BANK_CONFIRMER,
        roles.TREASURY,
        roles.EXPENSE_PAYER,
    )
    with cast.staff("officer", officer) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("banking"),
            "bank_file_needs_name_check",
            "false",
            tenant_id=ctx.tenant_id,
        )
        given = {"currency_code": "NGN", "cash_account_ref": at.accounts["bank"]}
        make(ctx, at.held, f"{at.key}:bank", "bank", "bank_account", given=given)
        upsert_by_key(
            ctx.db,
            EXPENSE_SETTINGS,
            PROPOSED_BANK.key,
            at.held.ids["bank"],
            tenant_id=ctx.tenant_id,
        )

    def payee(ctx: ListContext, claim_id: UUID) -> None:
        set_payee(
            ctx,
            document_id=claim_id,
            bank_code="044",
            account_name="Made-up",
            account_number="0000000001",
        )

    with cast.staff("claimant", CLAIMANT) as ctx:
        claim_id = at.submit(ctx, AMOUNT, payee=payee)
    at.approve(cast, ExpenseClaim, claim_id, approval.CLAIM_PROCESS.code)
    with cast.staff("officer", officer) as ctx:
        carry_out(
            ctx,
            kind("bank_account").model,
            "bank_file",
            UUID(at.held.ids["bank"]),
            key=f"{at.key}:file",
        )
    with cast.staff("officer", officer) as ctx:
        file = ctx.db.scalars(
            select(BankFile).where(BankFile.tenant_id == ctx.tenant_id)
        ).one()
        file_id = file.id
        if str(file.status) == "draft":
            carry_out(ctx, BankFile, "finish", file_id, key=f"{at.key}:finish")
    with cast.staff("officer", officer) as ctx:
        carry_out(
            ctx,
            BankFile,
            "paid_all",
            file_id,
            key=f"{at.key}:paid",
            values={
                "paid_on": company_day(ctx.db, ctx.tenant_id, ctx.now).isoformat(),
                "reference": "walk",
            },
        )
    with cast.staff("payer", EXPENSE_PAYER) as ctx:
        assert balance(ctx, at.accounts["owed"]) == 0, "the claim is still owed"
        assert balance(ctx, at.accounts["bank"]) == -AMOUNT
