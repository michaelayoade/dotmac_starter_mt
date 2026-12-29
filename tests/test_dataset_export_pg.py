"""``export_dataset`` on PostgreSQL, as the application's login, with real times:
the kernel's runtime gives the snapshot and the file's moments are the tenant's."""

from __future__ import annotations

import csv
import io
import uuid
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta, timezone
from xml.etree import ElementTree

import pytest
from dotmac_durable_timers.datasets import READ, RUNS
from dotmac_durable_timers.manifest import module as timers
from dotmac_durable_timers.models import TaskRun
from dotmac_files.contracts import FileState
from dotmac_files.datasets import FILES
from dotmac_files.datasets import READ as FILES_READ
from dotmac_files.manifest import module as files
from dotmac_files.models import TenantStoredFile
from dotmac_kernel import audit_actions, setting_domains, source_applications
from dotmac_kernel.audit import AuditEvent
from dotmac_kernel.dataset_export import export_dataset
from dotmac_kernel.list_export import ExportRefused
from dotmac_kernel.lists import ListContext
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.settings_models import SettingDomain
from dotmac_kernel.settings_resolver import upsert_by_key
from dotmac_settings_admin.manifest import module as settings_admin
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from tests.test_durable_timers_isolation import _make_tenant
from tests.test_reporting_export_task_pg import urls

__all__ = ["urls"]

EXPORTABLE = replace(RUNS, export_permission=READ, order=("id",))
STORED = replace(FILES, export_permission=FILES_READ, order=("id",))


@pytest.fixture
def app(urls, monkeypatch) -> Iterator[tuple[DatabaseRuntime, uuid.UUID]]:
    admin_url, app_url = urls
    monkeypatch.setattr(source_applications, "_host_application", "test_host")
    monkeypatch.setattr(
        setting_domains,
        "_active_registry",
        setting_domains.SettingDomainRegistry.from_manifests(
            [files, timers, settings_admin]
        ),
    )
    monkeypatch.setattr(
        audit_actions,
        "_active_registry",
        audit_actions.AuditActionRegistry.from_manifests(
            [files, timers, settings_admin]
        ),
    )
    engine = create_engine(app_url)
    runtime = DatabaseRuntime(engine=engine)
    tenant = _make_tenant(admin_url)
    moment = datetime(2026, 1, 1, 12, 30, tzinfo=timezone(timedelta(hours=2)))
    with Session(engine) as db, runtime.tenant_scope(db, tenant):
        upsert_by_key(
            db, SettingDomain.display, "timezone", "Africa/Lagos", tenant_id=tenant
        )
        for status in ("succeeded", "queued"):
            db.add(
                TaskRun(
                    tenant_id=tenant,
                    module_code="orders",
                    task_code="send",
                    lane="default",
                    args={},
                    status=status,
                    queued_at=moment,
                    due_at=moment,
                    started_at=moment if status == "succeeded" else None,
                )
            )
        db.commit()
    yield runtime, tenant
    engine.dispose()


def _snapshot(runtime: DatabaseRuntime, tenant: uuid.UUID | None):
    @contextmanager
    def snapshot():
        with runtime.readonly_session() as db:
            if tenant is None:
                yield db
            else:
                with runtime.tenant_scope(db, tenant):
                    yield db

    return snapshot


def _take(
    runtime,
    tenant,
    file_type="csv",
    snapshot=None,
    dataset=EXPORTABLE,
    fields=("status", "queued_at", "started_at"),
    **kw,
):
    """The file, and the audit lines as the application reads them."""
    with Session(runtime.engine) as db, runtime.tenant_scope(db, tenant):
        ctx = ListContext(
            db=db,
            tenant_id=tenant,
            actor=None,
            actor_id=str(uuid.uuid4()),
            now=datetime.now(UTC),
            permissions=frozenset({READ, FILES_READ}),
            audience="staff",
        )
        try:
            result = export_dataset(
                ctx,
                dataset,
                file_type=file_type,
                person_id=uuid.uuid4(),
                audience="staff",
                snapshot=snapshot or _snapshot(runtime, tenant),
                fields=list(fields),
                **kw,
            )
        finally:
            db.commit()
            events = db.scalars(
                select(AuditEvent).where(AuditEvent.tenant_id == tenant)
            ).all()
            details = [(e.actor_party_id, dict(e.details)) for e in events]
    return result, details


def test_real_times_are_written_in_the_tenants_zone(app) -> None:
    runtime, tenant = app
    result, details = _take(runtime, tenant)
    lines = list(csv.reader(io.StringIO(result.body.decode(), newline="")))
    assert lines[0] == ["Status", "Queued", "Started"]
    # 12:30 at +02:00 is 11:30 in Lagos.
    assert sorted(line[0] for line in lines[1:]) == ["Queued", "Succeeded"]
    assert all(line[1].startswith("01 Jan 2026 11:30") for line in lines[1:])
    ((party, line),) = details
    assert party is None
    assert line["row_count"] == 2
    assert line["file_sha256"] == result.file_sha256


def test_real_times_in_a_workbook(app) -> None:
    runtime, tenant = app
    result, _ = _take(runtime, tenant, "xlsx")
    main = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with zipfile.ZipFile(io.BytesIO(result.body)) as book:
        root = ElementTree.fromstring(book.read("xl/worksheets/sheet1.xml"))  # noqa: S314
    rows = list(root.iter(f"{main}row"))
    assert len(rows) == 3
    # 2026-01-01 11:30 as Excel counts days.
    assert "".join(rows[1][1].itertext()).startswith("46023.479")


@pytest.mark.parametrize("other", [None, "another"])
def test_a_snapshot_of_no_or_another_tenant_is_refused(app, other) -> None:
    runtime, tenant = app
    scoped = None if other is None else uuid.uuid4()
    with pytest.raises(ExportRefused, match="tenant"):
        _take(runtime, tenant, snapshot=_snapshot(runtime, scoped))


# Half past midnight in Lagos: in UTC each still belongs to the day before.
_EDGES = tuple(
    datetime(2026, month, 1, 0, 30, tzinfo=timezone(timedelta(hours=1)))
    for month in (1, 2)
)
_PERIODS = [
    ((date(2026, 1, 1), date(2026, 1, 31)), ["01 Jan 2026"]),
    ((date(2026, 2, 1), None), ["01 Feb 2026"]),
    ((None, date(2026, 1, 31)), ["01 Jan 2026"]),
]


def _run(tenant: uuid.UUID, moment: datetime) -> TaskRun:
    return TaskRun(
        tenant_id=tenant,
        module_code="orders",
        task_code="send",
        lane="edge",
        args={},
        status="queued",
        queued_at=moment,
        due_at=moment,
    )


def _stored(tenant: uuid.UUID, moment: datetime) -> TenantStoredFile:
    return TenantStoredFile(
        tenant_id=tenant,
        provider_code="local",
        storage_key=str(uuid.uuid4()),
        original_filename="edge.txt",
        size_bytes=1,
        declared_media_type="text/plain",
        detected_media_type="text/plain",
        checksum_sha256="sha256:" + "0" * 64,
        state=str(next(iter(FileState))),
        use_code="edge.file",
        created_at=moment,
    )


@pytest.mark.parametrize(("period", "days"), _PERIODS)
@pytest.mark.parametrize(
    ("dataset", "make", "field", "filters"),
    [
        (EXPORTABLE, _run, "queued_at", {"lane": "edge"}),
        (STORED, _stored, "uploaded_at", {"use": "edge.file"}),
    ],
    ids=["runs", "files"],
)
def test_a_period_is_days_of_the_apps_zone(
    app, dataset, make, field, filters, period, days
) -> None:
    runtime, tenant = app
    with Session(runtime.engine) as db, runtime.tenant_scope(db, tenant):
        db.add_all([make(tenant, moment) for moment in _EDGES])
        db.commit()
    result, _ = _take(
        runtime,
        tenant,
        dataset=dataset,
        fields=[field],
        filters=filters,
        period_start=period[0],
        period_end=period[1],
    )
    lines = list(csv.reader(io.StringIO(result.body.decode(), newline="")))
    assert [line[0][:11] for line in lines[1:]] == days
