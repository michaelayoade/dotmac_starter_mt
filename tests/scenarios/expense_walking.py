"""What the expense walks share: who is above the claimant, the books they book
to and the category they claim under. The claimant has Staff, the two above
them are team leads, and HR writes who reports to whom. Written new, not run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

from dotmac_approvals import DecisionAction, get_run, registry
from dotmac_approvals.grants import KernelPeople
from dotmac_expenses import (
    CreateClaim,
    PolicyContext,
    create_claim,
    submit_claim_for_approval,
)
from dotmac_expenses.contracts import ClaimLineDraft
from dotmac_expenses.money_settings import SETTINGS_DOMAIN
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.lists import ListContext
from dotmac_kernel.settings_resolver import SettingSpec, upsert_by_key

from tests.scenarios.books import open_account, open_books
from tests.scenarios.company import reporting_line
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import EXPENSE_SETUP, SETUP
from tests.scenarios.test_expense_claim import receipted


@dataclass
class Company:
    held: Held
    key: str
    today: date
    me: UUID
    approvers: dict[str, UUID]
    accounts: dict[str, str]

    def submit(
        self, ctx: ListContext, amount: Decimal, *, payee: object = None
    ) -> UUID:
        """The claimant writes a claim of one line, adds the file and hands it
        in. ``payee`` gives where to pay, while the claim is still a draft."""
        claim_id = create_claim(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            command=CreateClaim(
                reference=None,
                claimant_party_id=self.me,
                purpose="Taxi to a customer",
                claim_date=self.today,
                currency_code="NGN",
                lines=(
                    ClaimLineDraft(
                        category_id=UUID(self.held.ids["category"]),
                        description="Taxi",
                        claimed_amount=amount,
                        expense_date=self.today,
                    ),
                ),
            ),
            actor_reference=ctx.actor_id,
            recorded_at=ctx.now,
        ).id
        receipted(ctx, claim_id, self.me)
        if payee is not None:
            payee(ctx, claim_id)  # type: ignore[operator]
        self.hand_in(ctx, claim_id)
        return claim_id

    def hand_in(self, ctx: ListContext, claim_id: UUID) -> None:
        submit_claim_for_approval(
            ctx.db,
            scope=TenantScope(ctx.tenant_id),
            claim_id=claim_id,
            context=PolicyContext(),
            actor_party_id=self.me,
            actor_reference=ctx.actor_id,
            submitted_at=ctx.now,
            people=KernelPeople(ctx.db, ctx.tenant_id),
        )

    def vote(
        self,
        ctx: ListContext,
        person: UUID,
        model: type,
        row_id: UUID,
        code: str,
        *,
        run_id: UUID | None = None,
    ) -> None:
        """One person approves what they are shown. ``run_id``: what they were
        shown before, where the record has moved on."""
        row = ctx.db.get(model, row_id)
        run = get_run(
            ctx.db, tenant_id=ctx.tenant_id, run_id=run_id or row.approval_run_id
        )
        registry.decide(
            ctx.db,
            ballot=registry.Ballot(
                tenant_id=ctx.tenant_id,
                subject_id=str(row_id),
                shown=run.shown,
                actor_id=person,
                vote=DecisionAction.APPROVE,
                reason=None,
                on_behalf_of=None,
            ),
            people=KernelPeople(ctx.db, ctx.tenant_id),
            code=code,
        )

    def approve(self, cast: Cast, model: type, row_id: UUID, code: str) -> None:
        for name, approver in self.approvers.items():
            with cast.staff(name, frozenset()) as ctx:
                self.vote(ctx, approver, model, row_id, code)


def company(
    cast: Cast,
    *,
    accounts: dict[str, str],
    settings: dict[str, SettingSpec[str]],
    claimant_role: str = "staff",
) -> Company:
    """Books with the accounts ``{name: group}``, each setting pointed at the
    account of its name, and a travel category."""
    held = Held()
    key = f"walk:{held.run}"
    line = reporting_line(
        cast,
        held,
        f"{key}:line",
        ("claimant", claimant_role),
        ("manager", "team_lead"),
        ("second approver", "team_lead"),
    )
    me = line.pop("claimant")
    approvers = {name: line[name] for name in ("manager", "second approver")}
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
    made = {}
    with cast.staff("setup", SETUP) as ctx:
        for name, group in {"travel": "cost", **accounts}.items():
            made[name] = open_account(ctx, held, name, group)
        for name, spec in settings.items():
            upsert_by_key(
                ctx.db,
                SETTINGS_DOMAIN,
                spec.key,
                made[name],
                tenant_id=ctx.tenant_id,
            )
        made["cash"] = held.ids["account:cash"]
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
                "expense_account_id": made["travel"],
                "requires_receipt": "true",
            },
        )
    return Company(
        held,
        key,
        datetime.now(UTC).date(),
        me,
        approvers,
        made,
    )
