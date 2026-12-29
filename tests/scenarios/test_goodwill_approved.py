"""Goodwill and a write-off with a second person: the company asks approval for
what is taken off an invoice. Whoever gives it asks, the administrator approves,
and only then is it done; a clerk may not give goodwill at all.

Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal

import pytest
from dotmac_approvals import DecisionAction, processes, registry
from dotmac_approvals.grants import KernelPeople
from dotmac_billing.invoice_page import _VAT
from dotmac_billing.models import BillingDocument
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.setting_domains import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World

from tests.scenarios.invoiced import TOTAL, invoiced
from tests.scenarios.journey import Held, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.test_transfer_proof import invoice_of

WRITE_OFF = frozenset(
    {
        "billing.invoice.read",
        "billing.invoice.credit",
        "billing.invoice.write_off",
        "accounting.account.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J40")
def test_goodwill_and_a_write_off_are_approved(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    approver = cast.hired("administrator", "admin")
    with cast.acting("administrator", "admin") as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("billing"),
            "credit_note_needs_approval",
            "true",
            tenant_id=ctx.tenant_id,
        )

    def approve() -> None:
        with cast.acting("administrator", "admin") as ctx:
            people = KernelPeople(ctx.db, ctx.tenant_id)
            (item,) = processes.waiting_for(
                ctx.db,
                tenant_id=ctx.tenant_id,
                person_id=approver,
                declarations={
                    code: process.declaration
                    for code, process in registry.registered_processes().items()
                },
                people=people,
            )
            run = processes.get_run(ctx.db, tenant_id=ctx.tenant_id, run_id=item.run_id)
            registry.decide(
                ctx.db,
                ballot=registry.Ballot(
                    tenant_id=ctx.tenant_id,
                    subject_id=item.subject_id,
                    shown=run.shown,
                    actor_id=approver,
                    vote=DecisionAction.APPROVE,
                    reason=None,
                    on_behalf_of=None,
                ),
                people=people,
                code=item.process_code,
            )

    goodwill = {"amount": "10.00", "ticket": "", "why": "A long outage"}

    def head(step: str, action: str, values: dict[str, str]) -> None:
        with cast.acting("finance head", "head_of_finance") as ctx:
            carry_out(
                ctx,
                BillingDocument,
                action,
                invoice_of(ctx, held),
                key=f"{key}:{step}",
                values=values,
            )

    # a clerk gives no goodwill
    with (
        pytest.raises(ActionForbidden, match=r"^goodwill$"),
        cast.acting("clerk", "receivables_clerk") as ctx,
    ):
        carry_out(
            ctx,
            BillingDocument,
            "goodwill",
            invoice_of(ctx, held),
            key=f"{key}:no",
            values=goodwill,
        )
    with pytest.raises(ActionRefused):
        head("unasked", "goodwill", goodwill)
    head(
        "ask",
        "credit_approval",
        {**goodwill, "act": "goodwill", "line": ""},
    )
    with pytest.raises(ActionRefused):
        head("waiting", "goodwill", goodwill)
    approve()
    head("goodwill", "goodwill", goodwill)
    left = Decimal(TOTAL) - Decimal("10.00")
    with cast.staff("finance", WRITE_OFF) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == left

    said = {"amount_open": str(left), "vat": next(iter(_VAT)), "why": "Gone"}

    def write_off(step: str, action: str, values: dict[str, str]) -> None:
        with cast.staff("finance", WRITE_OFF) as ctx:
            carry_out(
                ctx,
                BillingDocument,
                action,
                invoice_of(ctx, held),
                key=f"{key}:{step}",
                values=values,
            )

    with pytest.raises(ActionRefused):
        write_off("unasked off", "write_off", said)
    write_off(
        "ask off",
        "credit_approval",
        {"act": "write_off", "line": "", "amount": "", "ticket": "", "why": "Gone"},
    )
    approve()
    write_off("off", "write_off", said)
    with cast.staff("finance", WRITE_OFF) as ctx:
        assert balance(ctx, held.ids["account:receivable"]) == 0, "still owed"
