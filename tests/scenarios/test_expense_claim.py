"""An expense claim from writing to repayment, by three people: one claims (and
pays), one approves, a secondary approver approves after them. With the
company's setting for a secondary approver off, two steps fewer are one; with
own approval switched on too, one person does it all and says why.

The category asks for a receipt; a claim without one is refused at hand-in.
Only the file's record is made, no bytes are stored.

The claim is written by the command its form sends; the votes go through
approvals. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import pytest
from dotmac_accounting.ledger_settings import EXCHANGE_DIFFERENCE
from dotmac_approvals import DecisionAction, ReasonRequired, get_run, registry
from dotmac_approvals.grants import KernelPeople
from dotmac_approvals.processes import get_settings, set_settings
from dotmac_expenses import (
    CreateClaim,
    PolicyContext,
    approval,
    attach_receipt,
    create_claim,
    submit_claim_for_approval,
    web,
)
from dotmac_expenses.choices import unchecked_receipts
from dotmac_expenses.contracts import (
    AttachReceipt,
    ClaimLineDraft,
    InvalidLifecycle,
    NotPermitted,
)
from dotmac_expenses.models import (
    ExpenseClaim,
    ExpenseClaimLine,
    ExpenseReceipt,
)
from dotmac_expenses.money import set_payee
from dotmac_expenses.money_settings import OWED_ACCOUNT, SETTINGS_DOMAIN
from dotmac_files import PreparedFile, stage_file
from dotmac_files import web as files_web
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.models import Party, Tenant
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select
from starlette.responses import Response

from tests.scenarios.books import open_account, open_books
from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held, carry_out, make
from tests.scenarios.people import Cast, balance, pressable, sees
from tests.scenarios.roles import (
    CLAIMANT,
    EXPENSE_PAYER,
    EXPENSE_SETUP,
    FX_RATES,
    SETUP,
)

AMOUNT = Decimal("25.00")
#: A foreign claim, by hand: 100.00 USD claimed at 1500 is 150000.00 of cost
#: and owed; paid the next day at 1600 it takes 160000.00, so 10000.00 is lost
#: on the currency and nothing stays owed.
FOREIGN = Decimal("100.00")
CLAIMED_AT, PAID_AT = "1500", "1600"
AT_CLAIM, AT_PAYING = Decimal("150000.00"), Decimal("160000.00")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E65", "E66")
@pytest.mark.journey("E23", part=True)
def test_a_claim_is_approved_twice_and_paid_back(cast: Cast) -> None:
    _walk(cast, secondary=True)


def receipted(ctx: ListContext, claim_id: UUID, me: UUID) -> None:
    """A file the claimant uploaded, as the receipt of each line."""
    lines = ctx.db.scalars(
        select(ExpenseClaimLine.id).where(ExpenseClaimLine.claim_id == claim_id)
    ).all()
    for line_id in lines:
        file_id = uuid4()
        described = {
            "original_filename": "receipt.pdf",
            "size_bytes": 10,
        }
        stage_file(
            ctx.db,
            prepared=PreparedFile(
                id=file_id,
                scope=TenantScope(ctx.tenant_id),
                provider_code="walk",
                storage_key=f"walk/{file_id}",
                declared_media_type="application/pdf",
                detected_media_type="application/pdf",
                checksum_sha256="sha256:" + "0" * 64,
                uploaded_by=me,
                **described,
            ),
        )
        attach_receipt(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=AttachReceipt(
                claim_line_id=line_id,
                file_id=file_id,
                media_type="application/pdf",
                sha256="0" * 64,
                **described,
            ),
            actor_party_id=me,
            actor_reference=ctx.actor_id,
            recorded_at=ctx.now,
        )


def _opens_the_receipt(
    cast: Cast, claim_id: UUID, name: str, approvers: Mapping[str, UUID]
) -> None:
    """From the claim page, the one it waits for opens the receipt that the
    command recorded. No bytes are stored, so only their handing over is stood
    in for; who may have them is asked as ever."""
    with (
        pytest.MonkeyPatch.context() as patched,
        cast.staff(name, frozenset()) as ctx,
    ):
        patched.setattr(files_web, "_hand_over", lambda *a, **k: Response())
        row = ctx.db.scalars(select(ExpenseReceipt)).one()
        answer = web.claim_receipt(
            claim_id,
            row.claim_line_id,
            row.file_id,
            None,  # type: ignore[arg-type]
            db=ctx.db,
            tenant=ctx.db.get(Tenant, ctx.tenant_id),
            party=ctx.db.get(Party, approvers[name]),
        )
        assert answer.status_code == 200


def _walk(
    cast: Cast,
    secondary: bool,
    *,
    alone: bool = False,
    foreign: bool = False,
    receipt: bool = True,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    spent = today - timedelta(days=1) if foreign else today
    amount = FOREIGN if foreign else AMOUNT
    cost = AT_CLAIM if foreign else AMOUNT
    paid = AT_PAYING if foreign else AMOUNT
    # a company of one person: who claims also holds the role that approves
    if alone:
        me = cast.hired("claimant", "team_lead")
        approvers = {"claimant": me}
    else:
        line = reporting_line(
            cast,
            held,
            f"{key}:line",
            ("claimant", "staff"),
            ("manager", "team_lead"),
            ("second approver", "team_lead"),
        )
        me = line["claimant"]
        approvers = {name: line[name] for name in ("manager", "second approver")}
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SETTINGS_DOMAIN,
            "secondary_approver",
            "true" if secondary else "false",
            tenant_id=ctx.tenant_id,
        )
    if not secondary and not alone:
        del approvers["second approver"]
    if alone:
        with cast.acting("administrator", "admin") as ctx:
            process = approval.CLAIM_PROCESS
            now = get_settings(ctx.db, tenant_id=ctx.tenant_id, declaration=process)
            set_settings(
                ctx.db,
                tenant_id=ctx.tenant_id,
                declaration=process,
                settings=replace(now, allow_own_approval=True),
                changed_by=UUID(ctx.actor_id),
                people=KernelPeople(ctx.db, ctx.tenant_id),
            )

    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    with cast.staff("setup", SETUP) as ctx:
        expense = open_account(ctx, held, "travel", "cost")
        owed = open_account(ctx, held, "staff_owed", "owed")
        upsert_by_key(
            ctx.db,
            SETTINGS_DOMAIN,
            OWED_ACCOUNT.key,
            owed,
            tenant_id=ctx.tenant_id,
        )
        cash = held.ids["account:cash"]
        if foreign:
            loss = open_account(ctx, held, "currency_loss", "cost")
            upsert_by_key(
                ctx.db,
                EXCHANGE_DIFFERENCE.domain,
                EXCHANGE_DIFFERENCE.key,
                loss,
                tenant_id=ctx.tenant_id,
            )
    if foreign:
        with cast.staff("rates", FX_RATES) as ctx:
            for name, day, rate in (
                ("claim rate", spent, CLAIMED_AT),
                ("pay rate", today, PAID_AT),
            ):
                make(
                    ctx,
                    held,
                    f"{key}:{name}",
                    name,
                    "exchange_rate",
                    given={
                        "base_currency": "USD",
                        "quote_currency": "NGN",
                        "rate": rate,
                        "rate_day": day.isoformat(),
                    },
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
                "expense_account_id": expense,
                "requires_receipt": "true",
            },
        )

    with cast.staff("claimant", CLAIMANT) as ctx:
        claim = create_claim(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateClaim(
                reference=None,
                claimant_party_id=me,
                purpose="Taxi to a customer",
                claim_date=spent,
                currency_code="USD" if foreign else "NGN",
                lines=(
                    ClaimLineDraft(
                        category_id=UUID(held.ids["category"]),
                        description="Taxi",
                        claimed_amount=amount,
                        expense_date=spent,
                    ),
                ),
            ),
            actor_reference=ctx.actor_id,
            recorded_at=ctx.now,
        )
        claim_id = claim.id
        if receipt:
            receipted(ctx, claim_id, me)
        handed_in = submit_claim_for_approval(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            claim_id=claim_id,
            context=PolicyContext(),
            actor_party_id=me,
            actor_reference=ctx.actor_id,
            submitted_at=ctx.now,
            people=KernelPeople(ctx.db, ctx.tenant_id),
            chosen_people={"approver": me} if alone else None,
        )
        assert handed_in.blocked is not receipt, handed_in.evaluations
        if not receipt:
            row = ctx.db.get(ExpenseClaim, claim_id)
            assert row.status == "draft", "a refused claim left the draft"
            assert row.approval_run_id is None, "somebody was asked to approve it"
            return

    # a receipt is checked by the accounts, never by who claimed
    if receipt:
        role = "team_lead" if alone else "staff"
        with cast.acting("checker", "payables_clerk") as ctx:
            (found,) = unchecked_receipts(ctx, claim_id)
        said = {
            "receipt": found.value,
            "outcome": "verified",
            "checked_by_means": "Seen against the original",
        }
        # no right to check
        with (
            pytest.raises(NotPermitted, match="you do not have the right to do this"),
            cast.acting("claimant", role) as ctx,
        ):
            carry_out(
                ctx,
                ExpenseClaim,
                "check_receipt",
                claim_id,
                key=f"{key}:own-check",
                values=said,
            )
        with cast.acting("checker", "payables_clerk") as ctx:
            carry_out(
                ctx,
                ExpenseClaim,
                "check_receipt",
                claim_id,
                key=f"{key}:check",
                values=said,
            )
            assert not unchecked_receipts(ctx, claim_id), "still to be checked"
        _opens_the_receipt(cast, claim_id, next(iter(approvers)), approvers)

    # each decides what they are shown, one after the other
    for name, approver in approvers.items():
        with cast.acting(name, "team_lead") as ctx:
            row = ctx.db.get(ExpenseClaim, claim_id)
            run = get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=row.approval_run_id)
            assert run.state.value not in (
                "completed",
                "rejected",
            ), f"the claim was decided before {name} was asked"
            ballot = registry.Ballot(
                tenant_id=ctx.tenant_id,
                subject_id=str(claim_id),
                shown=run.shown,
                actor_id=approver,
                vote=DecisionAction.APPROVE,
                reason=None,
                on_behalf_of=None,
            )
            code = approval.CLAIM_PROCESS.code
            if alone:
                with pytest.raises(ReasonRequired):
                    registry.decide(
                        ctx.db,
                        ballot=ballot,
                        people=KernelPeople(ctx.db, ctx.tenant_id),
                        code=code,
                    )
                ballot = replace(ballot, reason="My own claim: nobody else works here")
            registry.decide(
                ctx.db,
                ballot=ballot,
                people=KernelPeople(ctx.db, ctx.tenant_id),
                code=code,
            )

    # once approved, not even its own person changes where it is paid to
    with (
        pytest.raises(InvalidLifecycle, match="fixed once submitted"),
        cast.staff("claimant", CLAIMANT) as ctx,
    ):
        set_payee(
            ctx,
            document_id=claim_id,
            bank_code="044",
            account_name="Somebody Else",
            account_number="0000000000",
        )

    # paying asks the person's own grant
    cast.hired("cashier", "head_of_finance")
    with cast.staff("cashier", EXPENSE_PAYER) as ctx:
        sees(ctx, "expense_claim", claim_id)
        assert balance(ctx, expense) == cost, "approval booked nothing"
        assert balance(ctx, owed) == -cost
        carry_out(
            ctx,
            ExpenseClaim,
            "pay",
            claim_id,
            key=f"{key}:pay",
            values={
                "pay_from": cash,
                "payment_date": today.isoformat(),
                "payment_reference": "walk",
            },
        )

    with cast.staff("payer", EXPENSE_PAYER) as ctx:
        assert balance(ctx, owed) == 0, "they are still owed"
        assert balance(ctx, cash) == -paid
        assert balance(ctx, expense) == cost
        if foreign:
            assert balance(ctx, loss) == paid - cost, "the difference of the rates"
    with cast.staff("payer", EXPENSE_PAYER) as ctx:
        offered = pressable(ctx, "expense_claim", claim_id)
        assert "pay" not in offered, "a paid claim can be paid again"
