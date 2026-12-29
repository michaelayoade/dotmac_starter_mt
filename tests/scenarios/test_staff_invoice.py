"""Staff raise an invoice: typed, submitted, approved by another, issued, made
into its paper and sent; credited by a credit note that goes the same way; and
another invoice voided.

By hand: the run's invoice is 100.00 and VAT 7.50; the typed one 290.00 and
21.75, so 311.75. Credited and voided, nothing is owed. The mail itself is for
phase 13.
The people are hired from the standard pack and approvals are answered on the
approvals page. Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from decimal import Decimal
from itertools import count
from uuid import UUID

import pytest
from dotmac_billing.approval import ApprovalAsk
from dotmac_billing.models import BillingDocument
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import select

from tests.scenarios.approvals_page import approve
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, kind
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import BY_HAND, FINANCE
from tests.scenarios.test_invoice_by_hand import _draft
from tests.scenarios.test_transfer_proof import invoice_of

PAPERS = frozenset(
    {
        "billing.invoice.read",
        "billing.invoice.issue",
        "billing.invoice.credit",
        "billing.invoice.void",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E12")
def test_a_typed_invoice_is_approved_sent_credited_and_another_voided(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    with cast.staff("finance", FINANCE) as ctx:
        run_invoice = invoice_of(ctx, held)
    with cast.staff("finance", FINANCE) as ctx:
        for setting in ("typed_invoice_needs_approval", "credit_note_needs_approval"):
            upsert_by_key(
                ctx.db,
                SettingDomain("billing"),
                setting,
                "true",
                tenant_id=ctx.tenant_id,
            )
    _draft(cast, held, key)

    presses = count()

    roles = {"desk": "receivables_clerk", "second approver": "accountant"}

    def press(who: str, action: str) -> None:
        with cast.acting(who, roles[who]) as ctx:
            once = f"{key}:{next(presses)}"
            act(ctx, held, once, "draft", "invoice_draft", action)

    def approved(invoice: UUID) -> None:
        """The second head of finance answers what was asked about this
        invoice, on their approvals page."""
        with cast.acting("second head", "head_of_finance") as ctx:
            ask = ctx.db.scalars(
                select(ApprovalAsk)
                .where(
                    ApprovalAsk.tenant_id == ctx.tenant_id,
                    ApprovalAsk.subject_id == str(invoice),
                )
                .order_by(ApprovalAsk.asked_at.desc())
                .limit(1)
            ).one()
            approve(ctx, ask.run_id, key=f"{key}:answer:{ask.run_id}")

    press("desk", "submit")
    press("second approver", "approve")
    press("desk", "issue")
    with cast.staff("desk", BY_HAND) as ctx:
        typed = ctx.db.get(
            kind("invoice_draft").model, UUID(held.ids["draft"])
        ).invoice_id

    def paper(document: UUID, suffix: str) -> None:
        for step in ("pdf", "send"):
            with cast.acting("desk", "receivables_clerk") as ctx:
                carry_out(
                    ctx,
                    BillingDocument,
                    step,
                    document,
                    key=f"{key}:{suffix}:{step}",
                )

    paper(typed, "invoice")

    def ask(invoice: UUID, act_: str, suffix: str, **values: str) -> None:
        with cast.acting("head", "head_of_finance") as ctx:
            carry_out(
                ctx,
                BillingDocument,
                "credit_approval",
                invoice,
                key=f"{key}:{suffix}:ask",
                values={"act": act_, "line": "", "why": "Not delivered", **values},
            )

    credit = {"line": "", "amount": "311.75", "ticket": "", "why": "Not delivered"}
    ask(typed, "credit", "credit", amount="311.75", ticket="")
    approved(typed)
    with cast.acting("head", "head_of_finance") as ctx:
        carry_out(
            ctx,
            BillingDocument,
            "credit",
            typed,
            key=f"{key}:credit",
            values=credit,
        )
    with cast.staff("finance", PAPERS) as ctx:
        note = ctx.db.scalars(
            select(BillingDocument.id).where(
                BillingDocument.tenant_id == ctx.tenant_id,
                BillingDocument.id.notin_((typed, run_invoice)),
            )
        ).one()
    paper(note, "note")

    ask(run_invoice, "void", "void", why="Raised in error")
    approved(run_invoice)
    with cast.acting("head", "head_of_finance") as ctx:
        carry_out(
            ctx,
            BillingDocument,
            "void",
            run_invoice,
            key=f"{key}:void",
            values={"why": "Raised in error", "again": ""},
        )
    with cast.staff("finance", FINANCE) as ctx:
        owed = balance(ctx, held.ids["account:receivable"])
        assert owed == Decimal("0"), owed
