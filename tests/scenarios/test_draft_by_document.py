"""The sale invoice of an asset and the bill of a project's time: the draft is
made by the document's own right, issuing stays with Receivables (D-1346,
D-1347). Pressed by hired people with the standard pack's roles.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from dotmac_billing import invoice_draft
from dotmac_billing.invoice_draft import InvoiceDraft, new_draft
from dotmac_customers.models import CustomerAccount
from dotmac_kernel.lists import ActionRefused, ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects import time_billing as project_billing
from sqlalchemy import func, select

from app.example import time_billing
from tests.scenarios.books import open_account
from tests.scenarios.decisions import _everything
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import NO_RIGHT, Held, act, carry_out, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import ASSET_APPROVER, ASSET_KEEPER, SETUP
from tests.scenarios.test_three_endings import (
    _REFUSED,
    _asset_accounts,
    _asset_with_cost,
    _press,
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.fixture
def time_billed_here() -> Iterator[None]:
    bound = list(project_billing._BILLING)
    time_billing.install()
    yield
    project_billing._BILLING[:] = bound


def _drafts(ctx: ListContext) -> int:
    return ctx.db.scalar(
        select(func.count())
        .select_from(InvoiceDraft)
        .where(InvoiceDraft.tenant_id == ctx.tenant_id)
    )


def _may_not_issue(cast: Cast, who: str, role: str, draft: UUID) -> None:
    with cast.acting(who, role) as ctx:
        with pytest.raises(NO_RIGHT):
            carry_out(ctx, InvoiceDraft, "issue", draft, key=f"issue:{uuid4()}")


def test_the_head_of_finance_makes_the_sale_invoice_as_a_draft(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    invoiced(cast, held, key, "postpaid")
    accounts = _asset_accounts(cast, held)
    with cast.staff("setup", SETUP) as ctx:
        upsert_by_key(
            ctx.db,
            SettingDomain("assets"),
            "disposal.sale_account_id",
            open_account(ctx, held, "asset_sales", "asset"),
            tenant_id=ctx.tenant_id,
        )
    _asset_with_cost(cast, held, accounts)
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        make(
            ctx,
            held,
            f"{key}:disposal",
            "disposal",
            "asset_disposal",
            given={
                "asset_id": held.ids["asset"],
                "method": "sale",
                "requested_on": today.isoformat(),
                "disposal_reason": "Sold",
                "proceeds": "500.00",
                "into": "sale",
            },
        )
    _press(
        cast,
        "asset approver",
        ASSET_APPROVER,
        held,
        "disposal",
        "asset_disposal",
        "approve",
    )

    def invoice() -> None:
        with cast.acting("finance head", "head_of_finance") as ctx:
            act(
                ctx,
                held,
                f"{key}:{uuid4()}",
                "disposal",
                "asset_disposal",
                "make_invoice",
                values={
                    "buyer_account": held.ids["account_of_customer"],
                    "words": "Sale of a van",
                    "tax_category": "std",
                },
            )

    with cast.staff("setup", _everything()) as ctx:
        before = _drafts(ctx)
    invoice()
    with pytest.raises(_REFUSED):
        invoice()
    with cast.staff("setup", _everything()) as ctx:
        assert _drafts(ctx) == before + 1
        draft = ctx.db.scalars(
            select(InvoiceDraft)
            .where(InvoiceDraft.tenant_id == ctx.tenant_id)
            .order_by(InvoiceDraft.created_at.desc())
            .limit(1)
        ).one()
        assert draft.note.startswith("Sale of "), "the note names the document"
        made = draft.id
    _may_not_issue(cast, "finance head", "head_of_finance", made)


def test_a_team_lead_bills_a_projects_time_as_a_draft(
    cast: Cast, time_billed_here: None
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    invoiced(cast, held, key, "postpaid")
    with cast.staff("setup", _everything()) as ctx:
        account = ctx.db.get(
            invoice_draft.models.BillingAccount,
            UUID(held.ids["account_of_customer"]),
        )
        currency = account.currency
        party = ctx.db.scalar(
            select(CustomerAccount.party_id).where(
                CustomerAccount.id == account.customer_id
            )
        )
    lead, worker = cast.person("lead"), cast.person("worker")
    with cast.staff("worker", _everything()) as ctx:
        make(
            ctx,
            held,
            f"{key}:project",
            "project",
            "project",
            given={
                "code": f"P{held.run[:6]}",
                "name": "Made-up work",
                "owner_id": str(lead),
                "template_id": "",
                "project_type_id": "",
                "customer_id": str(party),
                "about_id": "",
            },
        )
        act(ctx, held, f"{key}:start", "project", "project", "start")
    with cast.staff("worker", _everything()) as ctx:
        make(
            ctx,
            held,
            f"{key}:task",
            "task",
            "task",
            given={
                "project_id": held.ids["project"],
                "assignee_id": str(worker),
                "parent_task_id": "",
                "title": "Made-up task",
            },
        )
        make(
            ctx,
            held,
            f"{key}:time",
            "time",
            "time_entry",
            given={
                "project_id": held.ids["project"],
                "task_id": held.ids["task"],
                "worked_on": today.isoformat(),
                "hours": "2",
            },
        )
    with cast.acting("lead", "team_lead") as ctx:
        act(ctx, held, f"{key}:approve", "time", "time_entry", "approve")
        act(
            ctx,
            held,
            f"{key}:rate",
            "project",
            "project",
            "billing_rate",
            values={
                "holds_from": (today - timedelta(days=1)).isoformat(),
                "rate_currency": currency,
                "hourly_rate": "50.00",
            },
        )

    def bill(tax_category: str = "std") -> None:
        with cast.acting("lead", "team_lead") as ctx:
            act(
                ctx,
                held,
                f"{key}:{uuid4()}",
                "project",
                "project",
                "bill_time",
                values={"tax_category": tax_category},
            )

    with cast.staff("setup", _everything()) as ctx:
        before = _drafts(ctx)
    with pytest.raises(_REFUSED):
        bill("no such category")
    with cast.staff("setup", _everything()) as ctx:
        assert _drafts(ctx) == before, "a refused line leaves no header"
    bill()
    with pytest.raises(_REFUSED):
        bill()
    with cast.staff("setup", _everything()) as ctx:
        assert _drafts(ctx) == before + 1
        draft = ctx.db.scalars(
            select(InvoiceDraft)
            .where(InvoiceDraft.tenant_id == ctx.tenant_id)
            .order_by(InvoiceDraft.created_at.desc())
            .limit(1)
        ).one()
        assert draft.note.startswith("Time on Made-up work")
        made = draft.id
    _may_not_issue(cast, "lead", "team_lead", made)

    # a document nobody contributed opens nothing
    with cast.acting("lead", "team_lead") as ctx:
        with pytest.raises(ActionRefused):
            new_draft(
                ctx,
                {"billing_account_id": UUID(held.ids["account_of_customer"])},
                (),
                line_ids=(),
                by="nobody.gave_this",
            )
