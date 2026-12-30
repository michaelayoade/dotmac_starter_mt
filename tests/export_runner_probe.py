"""An assembly whose background runner signs in as a limited login: files, the
timers, reporting and one data object of its own. Imported by the test, by the
runner and by each child process."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from functools import cache
from pathlib import Path
from uuid import UUID

from dotmac_durable_timers.health import LoggingHealthSink
from dotmac_durable_timers.manifest import module as timers_module
from dotmac_durable_timers.runner_rights import held_work, timers_part
from dotmac_files import LocalDiskStorageProvider
from dotmac_files.cleanup import install_storage
from dotmac_files.manifest import module as files_module
from dotmac_files.runner_rights import files_part
from dotmac_kernel.api_documentation import api_documentation_policy
from dotmac_kernel.assembly import ProductAssemblySpec
from dotmac_kernel.cache import TenantScope
from dotmac_kernel.messaging.outbox import enqueue_event
from dotmac_kernel.modules import ModuleManifest
from dotmac_kernel.permissions import PermissionSpec
from dotmac_kernel.planes import ModulePlane, ModulePlaneSelection
from dotmac_kernel.runner_rights import (
    RightsPart,
    RunnerRights,
    TableRight,
    kernel_part,
)
from dotmac_kernel.session_runtime import DatabaseRuntime
from dotmac_kernel.surface_selection import SELECT_ALL
from dotmac_reporting import Dataset, DatasetPage
from dotmac_reporting.contracts import (
    EVENT_EXPORT_FAILED,
    EVENT_EXPORT_READY,
    SourceColumn,
)
from dotmac_reporting.exports import ExportPorts, install_export_ports
from dotmac_reporting.manifest import module as reporting_module
from dotmac_reporting.runner_rights import reporting_part
from dotmac_settings_admin import specs as _display_specs  # noqa: F401  (registers)
from sqlalchemy import Column, MetaData, String, Table, func, select
from sqlalchemy.orm import Session

#: Where the files are written; the test names it for every process.
STORAGE = "DOTMAC_PROBE_STORAGE"
#: The DSN of the session that reads the rows.
SNAPSHOT_DSN = "DOTMAC_PROBE_SNAPSHOT_DSN"
#: Without it a person sees their own orders only.
SEE_ALL = "orders.see_all"

orders = Table(
    "orders",
    MetaData(),
    Column("id", String, primary_key=True),
    Column("tenant_id", String),
    Column("name", String),
    Column("note", String),
    Column("owner_id", String),
    schema="app_probe",
)


def _own(statement, query):
    if query.viewer.holds(SEE_ALL):
        return statement
    return statement.where(orders.c.owner_id == query.viewer.person_id)


class Orders:
    def count(self, db: Session, scope: TenantScope, query) -> int:
        return db.scalar(_own(select(func.count(orders.c.id)), query)) or 0

    def page(self, db: Session, scope: TenantScope, query) -> DatasetPage:
        statement = _own(select(orders.c.id, orders.c.name), query)
        statement = statement.order_by(orders.c.id)
        if query.after is not None:
            statement = statement.where(orders.c.id > query.after)
        rows = db.execute(statement.limit(query.limit + 1)).mappings().all()
        more = len(rows) > query.limit
        rows = rows[: query.limit]
        return DatasetPage(
            [{k: row[k] for k in query.columns} for row in rows],
            rows[-1]["id"] if more else None,
        )


class Events:
    def emit(self, db: Session, scope: TenantScope, event) -> None:
        enqueue_event(
            db,
            tenant_id=scope.tenant_id,
            event_type=event.event_type,
            payload=dict(event.payload),
        )


orders_module = ModuleManifest(
    code="orders",
    version="1.0.0",
    dependencies=("reporting",),
    permissions=(
        PermissionSpec("orders.read", "Read orders", default_roles=("admin",)),
        PermissionSpec("orders.export", "Export orders", default_roles=("admin",)),
        PermissionSpec(SEE_ALL, "See everybody's orders", default_roles=("manager",)),
    ),
    outbox_event_types=(EVENT_EXPORT_READY, EVENT_EXPORT_FAILED),
    datasets=(
        Dataset(
            "orders.all",
            "Orders",
            (
                SourceColumn("name", label="Name", example="order 1"),
                SourceColumn("id", private=True),
            ),
            "orders.read",
            Orders(),
            export_permission="orders.export",
            sees_all=SEE_ALL,
            key="id",
            order=("id",),
        ),
    ),
)

MODULES = (files_module, timers_module, reporting_module, orders_module)


@cache
def _snapshot_runtime(dsn: str) -> DatabaseRuntime:
    return DatabaseRuntime.from_urls(database_url=dsn, pooled=False)


@contextmanager
def snapshot(tenant_id: UUID) -> Iterator[Session]:
    runtime = _snapshot_runtime(os.environ[SNAPSHOT_DSN])
    with runtime.readonly_session() as db, runtime.tenant_scope(db, tenant_id):
        yield db


@cache
def _disk(path: str) -> LocalDiskStorageProvider:
    """One per folder: the storage is bound once per process."""
    return LocalDiskStorageProvider(Path(path))


def install_ports(**changes: object) -> None:
    storage = _disk(os.environ[STORAGE])
    install_storage(storage)
    given: dict[str, object] = {
        "events": Events(),
        "snapshot": snapshot,
        "background": True,
    }
    given.update(changes)
    install_export_ports(ExportPorts(storage, **given))  # type: ignore[arg-type]


LOGIN = "DOTMAC_PROBE_LOGIN"
FILE_EXPORTS = "reporting.export"
APP_PART = RightsPart(
    owner="orders",
    tables=(
        TableRight(
            "app_probe.orders", ("SELECT",), "orders.all", ("id", "name", "owner_id")
        ),
    ),
)


def rights() -> RunnerRights:
    """The list of the runner's login, as the app's migration writes it."""
    held = held_work(_spec())
    return RunnerRights(
        os.environ[LOGIN],
        (
            kernel_part(
                event_types=(
                    *held.event_types,
                    EVENT_EXPORT_READY,
                    EVENT_EXPORT_FAILED,
                )
            ),
            timers_part(held),
            files_part(use_codes=(FILE_EXPORTS,)),
            reporting_part(jobs=held.jobs),
            APP_PART,
        ),
    )


def assembly() -> ProductAssemblySpec:
    if STORAGE in os.environ:
        install_ports()
    return _spec()


def _spec() -> ProductAssemblySpec:
    return ProductAssemblySpec(
        name="export-probe",
        api_documentation=api_documentation_policy("development"),
        web_enabled=False,
        surface_selection=SELECT_ALL,
        modules=MODULES,
        module_planes=tuple(
            ModulePlaneSelection(module=code, planes=(ModulePlane.TENANT,))
            for code in ("durable_timers", "files")
        ),
        providers={
            "durable_timers.health_sink": LoggingHealthSink(),
            "durable_timers.runner_rights": rights,
        },
    )
