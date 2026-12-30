"""An asset line on a typed invoice: its account, what takes it back, and the
command another module makes a draft with. A stand-in names the account (the
asset module does in an application that has it). Made-up figures: a sale of
500.00 before VAT. Written new, not run."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_billing import invoice_draft, invoice_draft_issue, posting_store
from dotmac_billing.invoice_draft import (
    InvoiceDraft,
    InvoiceDraftLine,
    LineFor,
    draft_with_line,
)
from dotmac_billing.models import BillingDocument
from dotmac_kernel.list_action import ActionForbidden
from dotmac_kernel.lists import ActionRefused
from dotmac_kernel.testing.commands import planted
from dotmac_kernel.testing.kind_conformance import World
from sqlalchemy import func, select

from tests.scenarios.books import open_account
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out
from tests.scenarios.people import Cast, balance
from tests.scenarios.roles import BY_HAND, CREDIT, FINANCE, SETUP, of

_DESK = frozenset({*BY_HAND, "billing.account.read"})
_VOID = frozenset({"billing.invoice.read", "billing.invoice.void"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@contextmanager
def _sold_by(named: dict[str, str | None]) -> Iterator[None]:
    """A module that sells assets; its account is ``named["account"]``."""

    def account(db: object, tenant_id: object) -> UUID | None:
        said = named["account"]
        return None if said is None else UUID(said)

    with (
        planted(invoice_draft, "sells_assets", lambda: True),
        planted(invoice_draft_issue, "sells_assets", lambda: True),
        planted(posting_store, "sale_account_now", account),
        planted(invoice_draft_issue, "sale_account_shown", account),
    ):
        yield


def _make(cast: Cast, held: Held, key: str, **more: object) -> UUID:
    asked: dict[str, object] = {
        "billing_account_id": UUID(held.ids["account_of_customer"]),
        "what_for": LineFor.ASSET_SALE,
        "description": "Sale of a van",
        "price": Decimal("500.00"),
        "tax_category": "std",
        **more,
    }
    with cast.staff("desk", _DESK) as ctx:
        return draft_with_line(ctx, key=key, **asked)  # type: ignore[arg-type]


def _count(cast: Cast, model: type) -> int:
    with cast.staff("desk", _DESK) as ctx:
        return ctx.db.scalar(
            select(func.count())
            .select_from(model)
            .where(model.tenant_id == ctx.tenant_id)  # type: ignore[attr-defined]
        )


def _issue(cast: Cast, held: Held, key: str, draft: UUID) -> UUID:
    held.ids[key] = str(draft)
    with cast.staff("desk", BY_HAND) as ctx:
        act(ctx, held, f"{key}:issue", key, "invoice_draft", "issue")
    with cast.staff("desk", _DESK) as ctx:
        return ctx.db.get(InvoiceDraft, draft).invoice_id


def _balances(cast: Cast, *accounts: str) -> list[Decimal]:
    with cast.staff("finance", FINANCE) as ctx:
        return [balance(ctx, one) for one in accounts]


def _two_accounts(cast: Cast, held: Held) -> tuple[str, str]:
    with cast.staff("setup", SETUP) as ctx:
        return (
            open_account(ctx, held, "asset_sales", "asset"),
            open_account(ctx, held, "asset_sales_later", "asset"),
        )


def test_a_credit_and_a_void_take_the_sale_off_the_account_it_went_to(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    first, later = _two_accounts(cast, held)
    named: dict[str, str | None] = {"account": first}
    with _sold_by(named):
        credited = _issue(cast, held, "one", _make(cast, held, f"{key}:one"))
        voided = _issue(cast, held, "two", _make(cast, held, f"{key}:two"))
        assert _balances(cast, first, later) == [Decimal("-1000.00"), 0]
        named["account"] = later  # the setting changes
        with cast.staff("finance", of(CREDIT)) as ctx:
            total = ctx.db.get(BillingDocument, credited).grand_total
            carry_out(
                ctx,
                BillingDocument,
                "credit",
                credited,
                key=f"{key}:credit",
                values={
                    "line": "",
                    "amount": str(total),
                    "ticket": "",
                    "why": "Not taken",
                },
            )
        assert _balances(cast, first, later) == [Decimal("-500.00"), 0]
        with cast.staff("finance", _VOID) as ctx:
            carry_out(
                ctx,
                BillingDocument,
                "void",
                voided,
                key=f"{key}:void",
                values={"why": "Raised in error", "again": ""},
            )
        assert _balances(cast, first, later) == [0, 0]


def test_with_books_and_no_account_the_issue_is_refused(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    owed = _balances(cast, held.ids["account:receivable"])
    with _sold_by({"account": None}):
        draft = _make(cast, held, f"{key}:none")
        with pytest.raises(ActionRefused):
            _issue(cast, held, "none", draft)
    assert _balances(cast, held.ids["account:receivable"]) == owed, "something booked"
    with cast.staff("desk", _DESK) as ctx:
        row = ctx.db.get(InvoiceDraft, draft)
        assert row.status == "draft" and row.invoice_id is None


def test_the_draft_with_its_line_is_all_or_nothing_and_made_once(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    before = _count(cast, InvoiceDraft), _count(cast, InvoiceDraftLine)

    # nothing names an account: the line is not taken, and no header stays
    with pytest.raises(ActionRefused):
        _make(cast, held, f"{key}:nobody")
    with _sold_by({"account": None}):
        # billing's right is billing's to give
        with cast.staff("asker", frozenset({"billing.account.read"})) as ctx:
            with pytest.raises(ActionForbidden):
                draft_with_line(
                    ctx,
                    billing_account_id=UUID(held.ids["account_of_customer"]),
                    what_for=LineFor.ASSET_SALE,
                    description="Sale of a van",
                    price=Decimal("500.00"),
                    tax_category="std",
                    key=f"{key}:asker",
                )
        # the second create is refused: the first is taken back with it
        with pytest.raises(ActionRefused):
            _make(cast, held, f"{key}:below", price=Decimal("-1.00"))
        assert (_count(cast, InvoiceDraft), _count(cast, InvoiceDraftLine)) == before

        once = _make(cast, held, f"{key}:once")
        assert _make(cast, held, f"{key}:once") == once
        assert _count(cast, InvoiceDraft) == before[0] + 1
        assert _count(cast, InvoiceDraftLine) == before[1] + 1

        # a copy leaves the asset's line out
        held.ids["sold"] = str(once)
        with cast.staff("desk", BY_HAND) as ctx:
            act(ctx, held, f"{key}:copy", "sold", "invoice_draft", "copy")
        assert _count(cast, InvoiceDraft) == before[0] + 2
        assert _count(cast, InvoiceDraftLine) == before[1] + 1
