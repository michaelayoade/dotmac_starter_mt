"""A withdrawn invoice draft lets go of what it holds; a retired book term and
column layout are offered for nothing new and come back; who retires learning
activities. What a withdrawal lets go is billed once again. Written new, not run.
"""

from __future__ import annotations

import tomllib
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from dotmac_assets.billing_link import _Invoice
from dotmac_assets.books import term_of
from dotmac_assets.models import AssetBook
from dotmac_billing import invoice_draft
from dotmac_billing.invoice_draft import (
    InvoiceDraft,
    InvoiceDraftLine,
    LineFor,
    draft_with_line,
    lines_of,
    live_lines,
)
from dotmac_customers.models import CustomerAccount
from dotmac_imports.kinds import all_kinds
from dotmac_imports.layouts import layouts_of
from dotmac_kernel.list_action import ActionFailed, ActionRefused
from dotmac_kernel.lists import FieldErrors, ListContext
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_kernel.testing import samples
from dotmac_kernel.testing.kind_conformance import World
from dotmac_projects import time_billing as project_billing
from dotmac_projects.definitions import TimeEntry
from sqlalchemy import select

from app.example import time_billing
from tests.scenarios.books import open_account, open_books
from tests.scenarios.decisions import _everything
from tests.scenarios.invoiced import invoiced
from tests.scenarios.journey import Held, act, carry_out, kind, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import (
    ASSET_ACCOUNTANT,
    ASSET_APPROVER,
    ASSET_KEEPER,
    BY_HAND,
    SETUP,
)

_WRITER = frozenset({*BY_HAND, "billing.account.read", "billing.invoice_draft.read"})
_BOOKS = frozenset(
    {
        *ASSET_KEEPER,
        "assets.book_kind.read",
        "assets.book_kind.change",
        "assets.book_term.read",
        "assets.book_term.change",
    }
)
_PACK = (
    Path(__file__).resolve().parents[2]
    / "packages/dotmac-staff-workspace/src/dotmac_staff_workspace/packs/standard.toml"
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


def test_a_withdrawn_draft_lets_go_and_stays_withdrawn(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    invoiced(cast, held, key, "postpaid")
    with cast.staff("desk", _WRITER) as ctx:
        draft = draft_with_line(
            ctx,
            billing_account_id=UUID(held.ids["account_of_customer"]),
            what_for=LineFor.SERVICE,
            description="Made up",
            price=Decimal("100.00"),
            tax_category="std",
            key=key,
        )
        held.ids["draft"] = str(draft)
        lines = {line.id for line in lines_of(ctx.db, ctx.tenant_id, draft)}
        assert live_lines(ctx.db, ctx.tenant_id, lines) == lines
        assert time_billing._gone(ctx.db, ctx.tenant_id, lines) == set()

    with cast.staff("desk", _WRITER) as ctx:
        # the helper stops it, as the form would: the product isn't asked
        with pytest.raises(samples.NotOffered, match="needs why"):
            act(ctx, held, f"{key}:bare", "draft", "invoice_draft", "withdraw")
        # no reason given: said at the box
        with pytest.raises(FieldErrors) as bare:
            act(
                ctx,
                held,
                f"{key}:bare",
                "draft",
                "invoice_draft",
                "withdraw",
                values={"why": " "},
            )
        assert set(bare.value.errors) == {"why"}
    with cast.staff("desk", _WRITER) as ctx:
        act(
            ctx,
            held,
            f"{key}:withdraw",
            "draft",
            "invoice_draft",
            "withdraw",
            values={"why": "Not to be billed. Made up."},
        )
    with cast.staff("desk", _WRITER) as ctx:
        assert ctx.db.get(InvoiceDraft, draft).status == "withdrawn"
        # what was made into its line is billable again
        assert live_lines(ctx.db, ctx.tenant_id, lines) == set()
        assert time_billing._gone(ctx.db, ctx.tenant_id, lines) == lines
        # a sale's disposal may make another invoice
        assert not _Invoice().has_draft(ctx.db, ctx.tenant_id, draft)
    for step in ("issue", "copy", "withdraw"):
        with cast.staff("desk", _WRITER) as ctx:
            with pytest.raises(ActionRefused, match="not_applicable"):
                act(
                    ctx,
                    held,
                    f"{key}:after:{step}",
                    "draft",
                    "invoice_draft",
                    step,
                    values={"why": "Again"} if step == "withdraw" else None,
                )


def test_a_retired_book_term_opens_nothing_and_comes_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"walk:{held.run}:books")
        accounts = {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }
    with cast.staff("keeper", _BOOKS) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "asset_category",
            given={
                "code": f"C{held.run[:6]}",
                "name": "Vehicles",
                "months": "12",
                "residual_percent": "0",
                **accounts,
            },
        )
        make(
            ctx,
            held,
            f"{key}:kind",
            "book_kind",
            "book_kind",
            given={"code": f"T{held.run[:6]}", "name": "Tax"},
        )
        make(
            ctx,
            held,
            f"{key}:term",
            "term",
            "book_term",
            given={
                "book_kind_id": held.ids["book_kind"],
                "category_id": held.ids["category"],
                "months": "24",
                "residual_percent": "0",
            },
        )

    def found() -> bool:
        with cast.staff("keeper", _BOOKS) as ctx:
            term = term_of(
                ctx.db,
                ctx.tenant_id,
                UUID(held.ids["category"]),
                UUID(held.ids["book_kind"]),
            )
            return term is not None

    def press(action: str) -> None:
        with cast.staff("keeper", _BOOKS) as ctx:
            act(ctx, held, f"{key}:{action}", "term", "book_term", action)

    assert found()
    press("retire")
    assert not found()
    press("bring_back")
    assert found()


def test_a_retired_layout_reads_no_new_file_and_comes_back(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    wanted = all_kinds()[0]
    rights = frozenset(
        {
            "imports.layout.read",
            "imports.layout.change",
            wanted.permission,
            *wanted.also,
        }
    )
    with cast.staff("importer", rights) as ctx:
        make(
            ctx,
            held,
            f"{key}:layout",
            "layout",
            "import_layout",
            given={"of_kind": wanted.code, "name": f"L {held.run[:6]}"},
        )

    def offered() -> bool:
        with cast.staff("importer", rights) as ctx:
            keys = {one.key for one in layouts_of(ctx.db, ctx.tenant_id, wanted.code)}
            return held.ids["layout"] in keys

    def press(action: str) -> None:
        with cast.staff("importer", rights) as ctx:
            act(ctx, held, f"{key}:{action}", "layout", "import_layout", action)

    assert offered()
    press("retire")
    assert not offered()
    press("bring_back")
    assert offered()


def test_the_hr_manager_retires_activities_and_the_officer_does_not() -> None:
    pack = tomllib.loads(_PACK.read_text())
    roles = {role["slug"]: role.get("rights", ()) for role in pack["role"]}
    assert "learning.activity.change" in roles["hr_manager"]
    assert "learning.activity.change" not in roles["hr_officer"]
    assert "activity.change" not in pack["levels"]["learning"]["do"].split()


# -- billed once after a withdrawal ----------------------------------------------

_REFUSED = (ActionRefused, ActionFailed)


def _press(
    cast: Cast,
    who: str,
    rights: frozenset[str],
    held: Held,
    name: str,
    code: str,
    action: str,
    **values: str,
) -> None:
    """One new press, on the record as it is now."""
    with cast.staff(who, rights) as ctx:
        act(
            ctx,
            held,
            f"walk:{held.run}:{uuid4()}",
            name,
            code,
            action,
            values=values or None,
        )


def _withdraw(ctx: ListContext, held: Held) -> None:
    act(
        ctx,
        held,
        f"walk:{held.run}:{uuid4()}",
        "draft",
        "invoice_draft",
        "withdraw",
        values={"why": "Not to be billed. Made up."},
    )


@pytest.fixture
def time_billed_here() -> Iterator[None]:
    """The example app's own binding of projects to billing, then as before."""
    bound = list(project_billing._BILLING)
    time_billing.install()
    yield
    project_billing._BILLING[:] = bound


@pytest.mark.journey("E70")
def test_recorded_time_is_billed_once_after_a_withdrawal(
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
    entry_id = UUID(held.ids["time"])
    with cast.acting("lead", "team_lead") as ctx:
        carry_out(ctx, TimeEntry, "approve", entry_id, key=f"{key}:approve")
    rights = _everything()
    _press(
        cast,
        "biller",
        rights,
        held,
        "project",
        "project",
        "billing_rate",
        holds_from=(today - timedelta(days=1)).isoformat(),
        rate_currency=currency,
        hourly_rate="50.00",
    )

    def bill() -> None:
        _press(
            cast,
            "biller",
            rights,
            held,
            "project",
            "project",
            "bill_time",
            tax_category="std",
        )

    def billed() -> tuple[UUID, list[Decimal]]:
        """The draft the hours are on, and the hours on every live draft line."""
        with cast.staff("biller", rights) as ctx:
            entry = ctx.db.get(TimeEntry, entry_id, populate_existing=True)
            every = ctx.db.scalars(
                select(InvoiceDraftLine).where(
                    InvoiceDraftLine.tenant_id == ctx.tenant_id
                )
            ).all()
            live = live_lines(ctx.db, ctx.tenant_id, {line.id for line in every})
            on = [line for line in every if line.id in live]
            assert entry.billed_line_id in live
            draft = next(x.draft_id for x in on if x.id == entry.billed_line_id)
            return draft, [line.quantity for line in on]

    bill()
    first, hours = billed()
    assert hours == [Decimal(2)]
    with pytest.raises(_REFUSED):
        bill()
    held.ids["draft"] = str(first)

    cast.person("withdrawer")
    with cast.staff("withdrawer", _WRITER) as ctx:
        _withdraw(ctx, held)
        # pressed at the same moment: the withdrawal is not saved yet, so the hours
        # are still on the draft and the new bill takes nothing
        with pytest.raises(_REFUSED):
            bill()

    bill()
    second, hours = billed()
    assert second != first
    assert hours == [Decimal(2)], "billed twice, or not at all"
    with pytest.raises(_REFUSED):
        bill()


def test_a_disposal_invoices_again_after_a_withdrawal_and_never_twice(
    cast: Cast,
) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    invoiced(cast, held, key, "postpaid")
    accounts = _asset_accounts(cast, held)
    with cast.staff("setup", SETUP) as ctx:
        sale = open_account(ctx, held, "asset_sales", "asset")
        upsert_by_key(
            ctx.db,
            SettingDomain("assets"),
            "disposal.sale_account_id",
            sale,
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
    seller = frozenset({*ASSET_ACCOUNTANT, *BY_HAND, "billing.account.read"})

    def invoice() -> None:
        said = {
            "buyer_account": held.ids["account_of_customer"],
            "words": "Sale of a van",
            "tax_category": "std",
        }
        with cast.acting("head of finance", "head_of_finance") as ctx:
            key = f"walk:{held.run}:{uuid4()}"
            name, code = "disposal", "asset_disposal"
            act(ctx, held, key, name, code, "make_invoice", values=said)

    def drafted() -> str:
        with cast.staff("seller", seller) as ctx:
            model = kind("asset_disposal").model
            row = ctx.db.get(model, UUID(held.ids["disposal"]), populate_existing=True)
            return str(row.invoice_draft_id)

    invoice()
    held.ids["draft"] = drafted()
    with pytest.raises(_REFUSED):
        invoice()

    cast.person("withdrawer")
    with cast.staff("withdrawer", _WRITER) as ctx:
        _withdraw(ctx, held)
        with pytest.raises(_REFUSED):  # not saved yet: the draft still stands
            invoice()

    invoice()
    assert drafted() != held.ids["draft"]
    with pytest.raises(_REFUSED):
        invoice()


def _asset_accounts(cast: Cast, held: Held) -> dict[str, str]:
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"walk:{held.run}:books")
        return {
            field: open_account(ctx, held, field, group)
            for field, group in (
                ("asset_account_id", "asset"),
                ("written_off_account_id", "asset"),
                ("expense_account_id", "cost"),
                ("gain_loss_account_id", "cost"),
            )
        }


def _asset_with_cost(cast: Cast, held: Held, accounts: dict[str, str]) -> None:
    key = f"walk:{held.run}"
    with cast.staff("asset keeper", ASSET_KEEPER) as ctx:
        if "category" not in held.ids:
            make(
                ctx,
                held,
                f"{key}:category",
                "category",
                "asset_category",
                given={
                    "code": f"C{held.run[:6]}",
                    "name": "Vehicles",
                    "months": "12",
                    "residual_percent": "0",
                    **accounts,
                },
            )
        make(
            ctx,
            held,
            f"{key}:asset",
            "asset",
            "asset",
            given={"name": "Van", "acquired_on": ctx.now.date().isoformat()},
        )
    _cost(cast, held, "1200.00")


def _cost(cast: Cast, held: Held, amount: str) -> None:
    _press(
        cast,
        "asset keeper",
        ASSET_KEEPER,
        held,
        "asset",
        "asset",
        "record_cost",
        category=held.ids["category"],
        cost=amount,
        currency="NGN",
    )


def test_a_retired_term_leaves_an_opened_book_as_it_is(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    accounts = _asset_accounts(cast, held)
    with cast.staff("keeper", _BOOKS) as ctx:
        make(
            ctx,
            held,
            f"{key}:category",
            "category",
            "asset_category",
            given={
                "code": f"C{held.run[:6]}",
                "name": "Vehicles",
                "months": "12",
                "residual_percent": "0",
                **accounts,
            },
        )
        make(
            ctx,
            held,
            f"{key}:kind",
            "book_kind",
            "book_kind",
            given={"code": f"T{held.run[:6]}", "name": "Tax"},
        )
        make(
            ctx,
            held,
            f"{key}:term",
            "term",
            "book_term",
            given={
                "book_kind_id": held.ids["book_kind"],
                "category_id": held.ids["category"],
                "months": "24",
                "residual_percent": "0",
            },
        )
    _asset_with_cost(cast, held, accounts)

    def further() -> list[tuple[str, int, Decimal]]:
        with cast.staff("keeper", _BOOKS) as ctx:
            rows = ctx.db.scalars(
                select(AssetBook).where(
                    AssetBook.tenant_id == ctx.tenant_id,
                    AssetBook.asset_id == UUID(held.ids["asset"]),
                    AssetBook.book_kind_id == UUID(held.ids["book_kind"]),
                )
            )
            return [(row.status, row.months, row.cost) for row in rows]

    opened = [("active", 24, Decimal("1200.00"))]
    assert further() == opened
    _press(cast, "keeper", _BOOKS, held, "term", "book_term", "retire")
    assert further() == opened
    # the ledger's cost is corrected: the opened book follows it, under its terms
    _cost(cast, held, "1500.00")
    assert further() == [("active", 24, Decimal("1500.00"))]


def test_a_move_takes_nothing_from_a_retired_term(cast: Cast) -> None:
    """D-1085: the held book keeps its months and rest value; its cost follows."""
    held = Held()
    key = f"walk:{held.run}"
    accounts = _asset_accounts(cast, held)
    with cast.staff("keeper", _BOOKS) as ctx:
        make(
            ctx,
            held,
            f"{key}:kind",
            "book_kind",
            "book_kind",
            given={"code": f"T{held.run[:6]}", "name": "Tax"},
        )
        for name, months, rest in (("category", "24", "10"), ("other", "36", "20")):
            make(
                ctx,
                held,
                f"{key}:{name}",
                name,
                "asset_category",
                given={
                    "code": f"{name[0].upper()}{held.run[:6]}",
                    "name": f"Made-up {name}",
                    "months": "12",
                    "residual_percent": "0",
                    **accounts,
                },
            )
            make(
                ctx,
                held,
                f"{key}:term:{name}",
                f"term_{name}",
                "book_term",
                given={
                    "book_kind_id": held.ids["book_kind"],
                    "category_id": held.ids[name],
                    "months": months,
                    "residual_percent": rest,
                },
            )
    _asset_with_cost(cast, held, accounts)
    _press(cast, "keeper", _BOOKS, held, "term_other", "book_term", "retire")
    _press(
        cast,
        "asset keeper",
        ASSET_KEEPER,
        held,
        "asset",
        "asset",
        "record_cost",
        category=held.ids["other"],
        cost="1500.00",
        currency="NGN",
    )
    with cast.staff("keeper", _BOOKS) as ctx:
        row = ctx.db.scalars(
            select(AssetBook).where(
                AssetBook.tenant_id == ctx.tenant_id,
                AssetBook.asset_id == UUID(held.ids["asset"]),
                AssetBook.book_kind_id == UUID(held.ids["book_kind"]),
            )
        ).one()
        assert (row.status, row.months, row.cost, row.residual_value) == (
            "active",
            24,
            Decimal("1500.00"),
            Decimal("150.00"),
        )
