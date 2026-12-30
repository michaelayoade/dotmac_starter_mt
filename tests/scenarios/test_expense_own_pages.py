"""The claimant on their own pages: they write a claim and its line, add the
receipt, take one away and hand it in; somebody checks the receipt; an approver
with no right to read claim lines opens it from where they decide; two approve;
and they ask for an advance. Written new, not run.

| Step | Code |
|---|---|
| claim written on own page | forms.new_own_claim, through the kernel's save |
| its line | forms.new_own_line |
| receipt added and taken away | the portal road: own_files_open, tell_own_file |
| handed in from own page | record action submit, record_buttons._submit_claim |
| receipt checked by somebody else | record action check_receipt, _check_receipt |
| receipt opened where one decides | web.claim_receipt |
| two approvals, booked | approval.py, booking_claims.book_approved_claim |
| advance asked and handed in | forms.new_own_advance, money.submit_advance |
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_expenses import approval, web
from dotmac_expenses.contracts import ReceiptVerificationStatus
from dotmac_expenses.models import (
    CashAdvance,
    ExpenseClaim,
    ExpenseClaimLine,
    ExpenseReceipt,
)
from dotmac_expenses.money_settings import OWED_ACCOUNT
from dotmac_kernel.datasets import OWN
from dotmac_kernel.doctype_resource import (
    Resource,
    own_files_open,
    resource_of,
    save,
    save_parts,
    tell_own_file,
)
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.record_files import record_files_road
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.expense_walking import company
from tests.scenarios.journey import carry_out, kind
from tests.scenarios.people import Cast, balance, sees

AMOUNT = Decimal("25.00")
CHECKER = frozenset({"expenses.claims.read", "expenses.receipts.check"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def _lines() -> Resource:
    found = resource_of("expenses.claim_line")
    assert found is not None
    return found


def _add_file(ctx: ListContext, line_id: UUID, words: str) -> UUID:
    """What the portal's attach does."""
    road, item = record_files_road(), _lines()
    assert road is not None and road.add is not None

    def theirs(lock: bool) -> None:
        own_files_open(ctx, item, line_id, lock=lock)

    theirs(False)
    # the files check asks for a PDF's start and its end
    content = f"%PDF-1.4\n% {words}\nstartxref\n0\n%%EOF\n".encode()
    made = road.add(ctx, item.code, line_id, [content], theirs)
    tell_own_file(ctx, item, line_id, made, added=True)
    return made


def _take_away(ctx: ListContext, line_id: UUID, file_id: UUID) -> None:
    """What the portal's detach does."""
    road, item = record_files_road(), _lines()
    assert road is not None and road.remove is not None

    def theirs(lock: bool) -> None:
        own_files_open(ctx, item, line_id, lock=lock)

    theirs(True)
    road.remove(ctx, item.code, line_id, file_id, theirs)
    tell_own_file(ctx, item, line_id, file_id, added=False)


@pytest.mark.journey("E65", "E67")
@pytest.mark.journey("E66")
@pytest.mark.journey("E23", part=True)
def test_a_claim_and_an_advance_from_ones_own_pages(cast: Cast) -> None:
    at = company(cast, accounts={"owed": "owed"}, settings={"owed": OWED_ACCOUNT})
    claim_kind = kind("expense_claim")

    with cast.outside(OWN, at.me) as ctx:
        claim_id = save(
            ctx,
            claim_kind,
            None,
            {"purpose": "Taxi to a customer", "currency_code": "NGN"},
            {},
            None,
            key=f"{at.key}:claim",
        )
    with cast.outside(OWN, at.me) as ctx:
        line = {
            "category_id": at.held.ids["category"],
            "description": "Taxi",
            "expense_date": at.today.isoformat(),
            "claimed_amount": str(AMOUNT),
        }
        save_parts(
            ctx,
            claim_kind,
            claim_id,
            lambda: claim_id,
            {"expense_claim_line": [line]},
            {},
            key=f"{at.key}:line",
        )
    with cast.outside(OWN, at.me) as ctx:
        line_id = ctx.db.scalars(
            select(ExpenseClaimLine.id).where(
                ExpenseClaimLine.claim_id == UUID(claim_id)
            )
        ).one()
        _add_file(ctx, line_id, "receipt")
        _take_away(ctx, line_id, _add_file(ctx, line_id, "wrong one"))
        assert ctx.db.scalars(select(ExpenseReceipt)).one().claim_line_id == line_id
    with cast.outside(OWN, at.me) as ctx:
        sees(ctx, "expense_claim", claim_id)
        carry_out(ctx, ExpenseClaim, "submit", UUID(claim_id), key=f"{at.key}:in")
    # handed in: the file stays as it is
    with pytest.raises(ActionRefused), cast.outside(OWN, at.me) as ctx:
        own_files_open(ctx, _lines(), line_id, lock=False)

    with cast.staff("checker", CHECKER) as ctx:
        receipt = ctx.db.scalars(select(ExpenseReceipt)).one()
        receipt_id = receipt.id
        carry_out(
            ctx,
            ExpenseClaim,
            "check_receipt",
            UUID(claim_id),
            key=f"{at.key}:check",
            values={
                "receipt": str(receipt_id),
                "outcome": "verified",
                "checked_by_means": "seen with the paper",
            },
        )
    with cast.staff("checker", CHECKER) as ctx:
        receipt = ctx.db.get(ExpenseReceipt, receipt_id)
        assert receipt.verification_status == ReceiptVerificationStatus.VERIFIED
    manager = at.approvers["manager"]
    with cast.staff("manager", frozenset()) as ctx:
        row = ctx.db.scalars(select(ExpenseReceipt)).one()
        answer = web.claim_receipt(
            UUID(claim_id),
            line_id,
            row.file_id,
            None,  # type: ignore[arg-type]
            db=ctx.db,
            tenant=ctx.db.get(Tenant, ctx.tenant_id),
            party=ctx.db.get(Party, manager),
        )
        assert answer.status_code < 400
    at.approve(cast, ExpenseClaim, UUID(claim_id), approval.CLAIM_PROCESS.code)
    with cast.outside(OWN, at.me) as ctx:
        assert ctx.db.get(ExpenseClaim, UUID(claim_id)).status == "approved"
    with cast.staff("payer", CHECKER | {"accounting.account.read"}) as ctx:
        assert balance(ctx, at.accounts["owed"]) == -AMOUNT

    with cast.outside(OWN, at.me) as ctx:
        advance_id = save(
            ctx,
            kind("cash_advance"),
            None,
            {
                "purpose": "A week at a customer site",
                "currency_code": "NGN",
                "amount": "100.00",
            },
            {},
            None,
            key=f"{at.key}:advance",
        )
    with cast.outside(OWN, at.me) as ctx:
        carry_out(ctx, CashAdvance, "submit", UUID(advance_id), key=f"{at.key}:asked")
    with cast.outside(OWN, at.me) as ctx:
        row = ctx.db.get(CashAdvance, UUID(advance_id))
        assert row.status == "submitted", "handed in from their own page"
