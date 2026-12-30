"""The files and task-run datasets, read as the online role."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta

from dotmac_durable_timers.datasets import RUNS
from dotmac_durable_timers.models import TaskRun
from dotmac_files.datasets import FILES
from dotmac_files.models import TenantStoredFile
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.datasets import DatasetQuery, Viewer
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import _make_tenant, _tenant_session
from tests.test_reporting_export_task_pg import urls  # noqa: F401  (fixture)


def _file(tenant_id, name, use):
    return TenantStoredFile(
        tenant_id=tenant_id,
        provider_code="local",
        storage_key=str(uuid.uuid4()),
        original_filename=name,
        size_bytes=3,
        declared_media_type="text/plain",
        detected_media_type="text/plain",
        checksum_sha256="sha256:" + "0" * 64,
        state="available",
        use_code=use,
    )


def _run(tenant_id, status):
    now = datetime.now(UTC)
    return TaskRun(
        tenant_id=tenant_id,
        module_code="things",
        task_code="sweep",
        lane="default",
        args={"private": "x"},
        status=status,
        queued_at=now,
        due_at=now,
    )


def _query(dataset, *holds, **more):
    fields = {"filters": {}, "after": None, "limit": 100} | more
    return DatasetQuery(
        Viewer(uuid.uuid4(), frozenset(holds).__contains__, "staff"),
        tuple(column.name for column in dataset.columns),
        **fields,
    )


def _all(dataset, db, scope, query):
    rows, after = [], None
    while True:
        page = dataset.reader.page(
            db,
            scope,
            DatasetQuery(
                query.viewer,
                query.columns,
                query.filters,
                after,
                1,
                query.period_start,
                query.period_end,
                query.ids,
            ),
        )
        rows += page.rows
        after = page.next
        if after is None:
            return rows


def test_each_reader_keeps_to_its_tenant_permission_and_filters(urls):  # noqa: F811
    admin_url, app_url = urls
    mine = _make_tenant(admin_url)
    other = _make_tenant(admin_url)
    engine = create_engine(admin_url)
    with Session(engine) as db:
        db.add_all(
            [
                _file(mine, "a.txt", "files.one"),
                _file(mine, "b.txt", "files.two"),
                _file(other, "c.txt", "files.one"),
                _run(mine, "queued"),
                _run(mine, "failed"),
                _run(other, "queued"),
            ]
        )
        db.commit()
    engine.dispose()

    scope = TenantScope(mine)
    today = datetime.now(UTC).date()
    with _tenant_session(app_url, mine) as db:
        for dataset, key, narrowed, value in (
            (FILES, "name", {"use": "files.one"}, ["a.txt"]),
            (RUNS, "status", {"status": "failed"}, ["failed"]),
        ):
            held = _query(dataset, dataset.permission)
            rows = _all(dataset, db, scope, held)
            assert len(rows) == dataset.reader.count(db, scope, held) == 2
            assert set(rows[0]) == set(held.columns)
            assert not {"args", "result", "storage_key"} & set(rows[0])
            nobody = _query(dataset)
            assert _all(dataset, db, scope, nobody) == []
            assert dataset.reader.count(db, scope, nobody) == 0
            filtered = _query(dataset, dataset.permission, filters=narrowed)
            assert [row[key] for row in _all(dataset, db, scope, filtered)] == value
            chosen = _query(
                dataset, dataset.permission, ids=(rows[1]["id"], "not-an-id")
            )
            assert [row["id"] for row in _all(dataset, db, scope, chosen)] == [
                rows[1]["id"]
            ]
            for start, expected in ((today, 2), (date(2000, 1, 1), 0)):
                period = _query(
                    dataset,
                    dataset.permission,
                    period_start=start,
                    period_end=start + timedelta(days=0),
                )
                assert dataset.reader.count(db, scope, period) == expected
