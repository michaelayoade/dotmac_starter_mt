"""Data is taken out: the columns a person chose, then a file laid out as they
saved and published it, then the report saved under a name and announced to
them on its day.

The walk's people hold no account of their own, which is stood in for. Written
new, not run.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Any

import pytest
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.testing.kind_conformance import World
from dotmac_reporting import layouts
from dotmac_reporting.access import Viewer
from dotmac_reporting.errors import ReportingRefused
from dotmac_reporting.exports import (
    ExportArgs,
    ExportFormat,
    ExportState,
    request_export,
    run_export,
)
from dotmac_reporting.figures import reports_for, save_view, saved_views
from dotmac_reporting.models import ExportRecord
from dotmac_reporting.sending import schedule_view
from dotmac_template_studio.models import NoticeMessage
from sqlalchemy import func, select

from tests.scenarios.books import open_account, open_books
from tests.scenarios.journals import booked
from tests.scenarios.journey import Held
from tests.scenarios.people import Cast
from tests.scenarios.roles import SETUP

DATA = "accounting.trial_balance"
READS = frozenset({"accounting.account.read"})


@pytest.fixture
def cast(world: World, database: dict[str, str]) -> Iterator[Cast]:
    made = Cast(world, database)
    yield made
    made.close()


@pytest.mark.journey("J67")
def test_data_is_taken_out(cast: Cast) -> None:
    held = Held()
    key = f"walk:{held.run}"
    now = datetime.now(UTC)
    with cast.staff("setup", SETUP) as ctx:
        open_books(ctx, held, f"{key}:books")
        expense = open_account(ctx, held, "expense", "cost")
        owed = open_account(ctx, held, "accrued", "owed")
    booked(cast, held, key, "accrual", now.date(), ((expense, owed, "70.00"),))

    def taken(db: Any, scope: Any, viewer: Viewer, **said: Any) -> ExportRecord:
        asked = request_export(
            db,
            scope=scope,
            viewer=viewer,
            dataset_code=DATA,
            file_format=ExportFormat.CSV,
            now=now,
            **said,
        )
        if asked.state is ExportState.WAITING:  # written by the background task
            run_export(
                db,
                ExportArgs(export_id=asked.id),
                type("Run", (), {"started_at": now})(),
            )
        row = db.get(ExportRecord, asked.id, populate_existing=True)
        assert row.state == ExportState.READY, row.state
        assert row.row_count >= 2, "the file leaves accounts out"
        return row

    code = f"walk-{held.run[:8]}"
    with cast.acting("report reader", "head_of_finance") as ctx:
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        chosen = taken(ctx.db, scope, viewer, columns=("code", "debit"))
        assert list(chosen.columns) == ["code", "debit"], chosen.columns

    with cast.acting("layout maker", "admin") as ctx:
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        spec = {
            "data": DATA,
            "name": "Walk balance",
            "file_type": "csv",
            "columns": [
                {"heading": heading, "sources": [{"field": field}]}
                for heading, field in (("Account", "code"), ("Debit", "debit"))
            ],
        }
        layouts.save_draft(
            ctx.db,
            scope=scope,
            viewer=viewer,
            code=code,
            name="Walk balance",
            spec=spec,
        )
        with pytest.raises(ReportingRefused):
            # published only as it was previewed
            layouts.publish(
                ctx.db,
                scope=scope,
                viewer=viewer,
                code=code,
                previewed="",
                now=now,
            )
        _, seen = layouts.preview(ctx.db, scope=scope, viewer=viewer, code=code)
        layouts.publish(
            ctx.db,
            scope=scope,
            viewer=viewer,
            code=code,
            previewed=seen,
            now=now,
        )
    with cast.acting("report reader", "head_of_finance") as ctx:
        scope = TenantScope(ctx.tenant_id)
        viewer = Viewer(ctx.actor.id, ctx.can, "staff")
        taken(ctx.db, scope, viewer, layout=code, version=1)

    with cast.acting("report reader", "head_of_finance") as ctx:
        scope = TenantScope(ctx.tenant_id)
        me = ctx.actor.id
        viewer = Viewer(me, ctx.can, "staff")
        offered = {item.code: item for item in reports_for(viewer)}
        shape = replace(offered[DATA].shape, columns=("code", "debit"))
        saved = save_view(
            ctx.db,
            scope=scope,
            viewer=viewer,
            name=f"Month end {held.run[:8]}",
            shape=shape,
        )
        schedule_view(
            ctx.db,
            scope=scope,
            viewer=viewer,
            view_id=saved.id,
            cadence="daily",
            day=0,
            people=(me,),
            roles=(),
            today=date.today(),
        )
        names = {view.name for view in saved_views(ctx.db, scope=scope, viewer=viewer)}
        assert saved.name in names, "the saved report is not listed"

    cast.run_job("reporting", "report_notices")
    with cast.staff("auditor", READS) as ctx:
        told = ctx.db.scalar(
            select(func.count())
            .select_from(NoticeMessage)
            .where(
                NoticeMessage.tenant_id == ctx.tenant_id,
                NoticeMessage.notice_code == "reporting.view_due",
                NoticeMessage.dedupe_key.contains(str(saved.id)),
            )
        )
        assert told == 1, "the saved report is not announced"
