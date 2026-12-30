"""A posted journal shows in the trial balance and the ledger by account, and
the trial balance is taken out as a file.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.report_declarations import ReportShape
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.access import Viewer
from dotmac_reporting.exports import (
    ExportArgs,
    ExportFormat,
    ExportState,
    request_export,
    run_export,
)
from dotmac_reporting.figures import reports_for, run_report
from dotmac_reporting.models import ExportRecord

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E7", "J44")
def test_the_ledger_is_read_and_exported(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    today = datetime.now(UTC)
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        expense = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    booked(cast, held, key, "accrual", today.date(), ((expense, owed, "70.00"),))
    with cast.acting("report reader", "head_of_finance") as ctx:
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        offered = {item.code: item.shape for item in reports_for(viewer)}
        ledger = ReportShape(
            "accounting.account_ledger", columns=("code", "debit", "credit")
        )
        for code, shape in (
            ("trial_balance", offered["accounting.trial_balance"]),
            ("account_ledger", ledger),
        ):
            figures = run_report(
                ctx.db, scope=scope, viewer=viewer, shape=shape, now=today
            )
            assert "70" in str(figures), f"{code} does not show the journal"
        asked = request_export(
            ctx.db,
            scope=scope,
            viewer=viewer,
            dataset_code="accounting.trial_balance",
            file_format=ExportFormat.CSV,
            now=today,
        )
        if asked.state is ExportState.WAITING:  # written by the background task
            run_export(
                ctx.db,
                ExportArgs(export_id=asked.id),
                type("Run", (), {"started_at": today})(),
            )
        row = ctx.db.get(ExportRecord, asked.id, populate_existing=True)
        assert row.state == ExportState.READY, row.state
        assert row.row_count >= 2, "the file leaves accounts out"
