"""The ledger, the journals, the invoices and the receipts are taken out as
files, whole or only the records chosen, by the background task where one is
asked for. A hired head of finance takes them out.
Written new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime

import pytest
from dotmac_billing.models import BillingDocument
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting.access import Viewer
from dotmac_reporting.exports import (
    ExportArgs,
    ExportFormat,
    ExportState,
    request_export,
    run_export,
)
from dotmac_reporting.models import ExportRecord
from sqlalchemy import select

from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.running import paying_customer

#: Whose work the books are.
TAKER = ("report reader", "head_of_finance")


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("E82", "J44")
def test_the_books_are_taken_out_as_files(cast: Cast) -> None:
    held = Held()
    paying_customer(cast, held, f"walk:{held.run}")
    today = datetime.now(UTC)

    def taken(dataset: str, file_format: ExportFormat, *ids: str) -> int:
        with cast.acting(*TAKER) as ctx:
            scope = TenantScope(ctx.tenant_id)
            viewer = Viewer(ctx.actor.id, ctx.can, "staff")
            asked = request_export(
                ctx.db,
                scope=scope,
                viewer=viewer,
                dataset_code=dataset,
                file_format=file_format,
                now=today,
                ids=ids,
            )
            if asked.state is ExportState.WAITING:  # written by the background task
                run_export(
                    ctx.db,
                    ExportArgs(export_id=asked.id),
                    type("Run", (), {"started_at": today})(),
                )
            row = ctx.db.get(ExportRecord, asked.id, populate_existing=True)
            assert row.state == ExportState.READY, (dataset, row.state, row.note)
            return row.row_count

    for dataset in (
        "accounting.posted_line",
        "accounting.journal",
        "billing.invoice",
        "billing.payment",
    ):
        assert taken(dataset, ExportFormat.CSV), f"{dataset} came out empty"
    # only the invoice chosen
    with cast.acting(*TAKER) as ctx:
        invoice = ctx.db.scalars(
            select(BillingDocument.id).where(BillingDocument.tenant_id == ctx.tenant_id)
        ).first()
    assert taken("billing.invoice", ExportFormat.XLSX, str(invoice)) == 1
