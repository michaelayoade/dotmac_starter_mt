"""A sale and a cost are booked by journal; the result, the balance sheet, the
cash flow, a layout of the company's own and every ready statement say them.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from dotmac_accounting.models import Account
from dotmac_accounting.reports import balance_sheet, income_statement
from dotmac_accounting.statements import cash_flow_rows, statement_rows
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.report_declarations import ReportShape
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.access import Viewer
from dotmac_reporting.figures import reports_for, run_report

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held, make
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP

LAYOUTS = frozenset(
    {
        "accounting.statement_layout.read",
        "accounting.statement_layout.change",
        "accounting.statement_line.read",
        "accounting.account.read",
    }
)


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E71")
def test_the_statements_say_what_was_booked(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC).date()
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        bank = open_account(ctx, held, "bank", "asset")
        sales = open_account(ctx, held, "sales", "income")
        rent = open_account(ctx, held, "rent", "cost")
    booked(cast, held, f"{key}:sale", "sale", today, ((bank, sales, "300.00"),))
    booked(cast, held, f"{key}:rent", "paid_rent", today, ((rent, bank, "100.00"),))
    with cast.staff("setup", SETUP) as ctx:
        scope = TenantScope(ctx.tenant_id)
        result = income_statement(
            ctx.db, scope, since=today.replace(day=1), until=today
        )
        assert (result.revenue, result.expense) == (Decimal("300"), Decimal("100"))
        sheet = balance_sheet(ctx.db, scope, as_of=today)
        assert sheet.assets == Decimal("200"), sheet
        assert (
            sheet.assets == sheet.liabilities + sheet.equity + sheet.result_not_closed
        )
    with cast.staff("setup", SETUP) as ctx:
        scope = TenantScope(ctx.tenant_id)
        first = today.replace(day=1)
        flow = list(cash_flow_rows(ctx.db, scope, since=first, until=today))
        assert flow[0]["line"] == "Opening cash" and flow[0]["amount"] == 0
        assert flow[-1]["line"] == "Closing cash" and flow[-1]["amount"] == 200

    # a layout of the company's own, by its forms: one line over the sales
    with cast.staff("setup", SETUP) as ctx:
        code = ctx.db.get(Account, UUID(sales)).code
    with cast.staff("accounts", LAYOUTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:layout",
            "layout",
            "statement_layout",
            given={
                "code": f"own-{held.run[:6]}",
                "name": "Our result",
                "basis": "movement",
                "pack": "",
                "by_month": "false",
            },
        )
    with cast.staff("accounts", LAYOUTS) as ctx:
        make(
            ctx,
            held,
            f"{key}:line",
            "line",
            "statement_line",
            given={
                "layout_id": held.ids["layout"],
                "position": "1",
                "label": "Sales",
                "from_code": code,
                "to_code": "",
                "reverse_sign": "false",
                "ratio_of": "",
                "ratio_over": "",
                "is_active": "true",
            },
        )
    with cast.staff("setup", SETUP) as ctx:
        (row,) = statement_rows(
            ctx.db, TenantScope(ctx.tenant_id), since=today.replace(day=1), until=today
        )
        assert (row["line"], abs(row["amount"])) == ("Sales", 300)

    # each statement as its page reads it, the ledger and the day book too
    with cast.acting("report reader", "head_of_finance") as ctx:
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        offered = {item.code: item.shape for item in reports_for(viewer)}
        shapes = [
            offered[f"accounting.{name}"]
            for name in (
                "balance_sheet",
                "profit_and_loss",
                "trial_balance",
                "cash_flow",
                "cash_book",
                "changes_in_equity",
                "management_accounts",
                "journal_day_book",
            )
        ]
        shapes.append(
            ReportShape(
                "accounting.account_ledger", columns=("code", "debit", "credit")
            )
        )
        for shape in shapes:
            figures = run_report(
                ctx.db,
                scope=TenantScope(ctx.tenant_id),
                viewer=viewer,
                shape=shape,
                now=datetime.now(UTC),
                period=(today.replace(day=1), today),
            )
            assert figures.rows, shape.dataset
